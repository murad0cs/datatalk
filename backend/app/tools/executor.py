import json
import time
import logging
import statistics
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from app.database import db

logger = logging.getLogger(__name__)

MAX_RESULT_ROWS = 30      # cap kept in ToolContext for viz/anomaly fallback
LLM_VISIBLE_ROWS = 10     # rows actually sent back to the LLM per query
MAX_QUERY_COST = 50000

_executor_pool = ThreadPoolExecutor(max_workers=4)
_NUMERIC_TYPES = (int, float)


@dataclass
class ToolContext:
    """Per-run scratch state shared between tools.

    Previously a module-level ContextVar — but FastAPI's sync-generator SSE path
    hops threads between iterations, so ContextVar.set() in one iteration was
    invisible to the next. Passing a plain object through the call chain is
    correct regardless of threading model.

    `last_query_rows` holds just the most recent query (chart/anomaly fallback).
    `all_query_rows` accumulates every query's rows across the run, used by the
    hallucination verifier to check that numbers in the composed response
    actually trace back to real data.
    `query_row_counts` holds the `row_count` of each query so count-style
    claims ("we have 91 customers") can be verified too.
    """
    last_query_rows: list[dict] = field(default_factory=list)
    all_query_rows: list[dict] = field(default_factory=list)
    query_row_counts: list[int] = field(default_factory=list)


def execute(tool_name: str, args: dict, ctx: ToolContext) -> str:
    start = time.perf_counter()
    handlers = {
        "query_database": _query,
        "inspect_schema": _inspect,
        "suggest_visualization": _visualize,
        "detect_anomalies": _anomalies,
    }
    handler = handlers.get(tool_name)
    if not handler:
        return json.dumps({"error": f"Unknown tool: {tool_name}"})

    result = handler(args, ctx)
    elapsed = round((time.perf_counter() - start) * 1000)
    logger.info("Tool %s completed in %dms", tool_name, elapsed)
    return result


def execute_parallel(tool_calls: list[dict], ctx: ToolContext) -> list[str]:
    """Execute tool calls with dependency-aware ordering.

    query_database produces data that suggest_visualization / detect_anomalies
    read from ctx.last_query_rows. Run producers first on the main thread, then
    consumers in parallel — they share the same ctx, so the writes are visible.
    """
    if len(tool_calls) == 1:
        return [execute(tool_calls[0]["name"], tool_calls[0]["args"], ctx)]

    results: list[str | None] = [None] * len(tool_calls)
    consumer_indices: list[int] = []

    for i, tc in enumerate(tool_calls):
        if tc["name"] == "query_database":
            results[i] = execute(tc["name"], tc["args"], ctx)
        else:
            consumer_indices.append(i)

    if not consumer_indices:
        return [r or "" for r in results]

    if len(consumer_indices) == 1:
        i = consumer_indices[0]
        results[i] = execute(tool_calls[i]["name"], tool_calls[i]["args"], ctx)
        return [r or "" for r in results]

    futures = {}
    for i in consumer_indices:
        tc = tool_calls[i]
        future = _executor_pool.submit(execute, tc["name"], tc["args"], ctx)
        futures[future] = i

    for future in as_completed(futures):
        i = futures[future]
        try:
            results[i] = future.result()
        except Exception as e:
            results[i] = json.dumps({"error": str(e)})

    return [r or "" for r in results]


def _validate_query_cost(sql: str) -> str | None:
    """Run EXPLAIN to check query cost before executing."""
    try:
        explain = db.query(f"EXPLAIN (FORMAT JSON) {sql}")
        plan = explain[0]["QUERY PLAN"][0]["Plan"]
        total_cost = plan.get("Total Cost", 0)
        if total_cost > MAX_QUERY_COST:
            return f"Query too expensive (estimated cost: {total_cost:.0f}). Try adding filters or LIMIT."
        return None
    except Exception:
        return None


def _query(args: dict, ctx: ToolContext) -> str:
    sql = args.get("sql")
    if not sql:
        return json.dumps({"success": False, "error": "Missing 'sql' parameter."})

    logger.info("Query: %s", args.get("purpose", ""))

    cost_error = _validate_query_cost(sql)
    if cost_error:
        return json.dumps({"success": False, "error": cost_error})

    result = db.safe_query(sql)

    if result.get("error"):
        return json.dumps({
            "success": False,
            "error": result["error"],
            "hint": "Check table/column names against the schema.",
        })

    rows = result["rows"][:MAX_RESULT_ROWS]

    trimmed = [{
        k: (v[:100] + "..." if isinstance(v, str) and len(v) > 100 else v)
        for k, v in row.items()
    } for row in rows]

    # Keep the full trimmed set in ToolContext for downstream tools
    # (suggest_visualization, detect_anomalies) — they get all rows so charts
    # and stats stay accurate. The LLM only needs to see a head-slice plus a
    # summary to reason about the data, which saves significant tokens on
    # multi-step investigations.
    ctx.last_query_rows = trimmed
    ctx.all_query_rows.extend(trimmed)
    ctx.query_row_counts.append(result["row_count"])
    visible = trimmed[:LLM_VISIBLE_ROWS]
    omitted = max(0, len(trimmed) - LLM_VISIBLE_ROWS)

    payload = {
        "success": True,
        "row_count": result["row_count"],
        "truncated": len(result["rows"]) > MAX_RESULT_ROWS,
        "columns": list(trimmed[0].keys()) if trimmed else [],
        "rows": visible,
    }
    if omitted:
        payload["rows_omitted_for_brevity"] = omitted
        payload["note"] = (
            f"Showing {len(visible)} of {len(trimmed)} rows in this preview. "
            f"All {len(trimmed)} rows are available to suggest_visualization "
            f"and detect_anomalies via the shared run context."
        )

    return json.dumps(payload)


def _inspect(args: dict, ctx: ToolContext) -> str:
    table_names = args.get("tables")
    if not table_names or not isinstance(table_names, list):
        return json.dumps({"error": "Missing or invalid 'tables' parameter."})

    all_tables = db.get_schema()
    fks = db.get_foreign_keys()
    names = [n.lower() for n in table_names]

    matched = [t for t in all_tables if t["table_name"].lower() in names]
    if not matched:
        available = ", ".join(t["table_name"] for t in all_tables)
        return json.dumps({"error": f"Not found. Available: {available}"})

    relevant_fks = [
        fk for fk in fks
        if fk["source_table"].lower() in names or fk["target_table"].lower() in names
    ]

    return json.dumps({
        "tables": [{
            "name": t["table_name"],
            "row_count": t["row_count"],
            "columns": t["columns"],
            "sample_rows": t["sample_values"],
        } for t in matched],
        "relationships": relevant_fks,
    })


def _visualize(args: dict, ctx: ToolContext) -> str:
    raw_data = args.get("data")
    data = raw_data if isinstance(raw_data, list) and raw_data else None
    if data is None:
        data = ctx.last_query_rows if ctx.last_query_rows else None
    if not data or not isinstance(data[0], dict):
        return json.dumps({"error": "No data available for visualization."})

    columns = list(data[0].keys())
    x_key = args.get("x_key")
    y_keys = args.get("y_keys")

    # Auto-infer axes when the LLM omits them. Non-numeric column becomes the
    # label axis; numeric columns become the value axes.
    if not x_key or not y_keys:
        numeric, non_numeric = [], []
        for col in columns:
            v = data[0].get(col)
            if isinstance(v, bool):
                non_numeric.append(col)
            elif isinstance(v, _NUMERIC_TYPES):
                numeric.append(col)
            else:
                non_numeric.append(col)
        if not x_key:
            x_key = non_numeric[0] if non_numeric else (columns[0] if columns else None)
        if not y_keys:
            y_keys = numeric if numeric else [c for c in columns if c != x_key]

    if isinstance(y_keys, str):
        y_keys = [y_keys]

    if not x_key or not y_keys:
        return json.dumps({"error": "Could not infer chart axes from data."})

    return json.dumps({
        "type": "visualization",
        "chart_type": args.get("chart_type", "bar"),
        "title": args.get("title", ""),
        "data": data,
        "x_key": x_key,
        "y_keys": y_keys,
        "insight": args.get("insight"),
    })


def _anomalies(args: dict, ctx: ToolContext) -> str:
    data = args.get("data")
    if (not data or not isinstance(data, list)) and ctx.last_query_rows:
        data = ctx.last_query_rows
    metric = args.get("metric_column")
    if not data or not metric:
        return json.dumps({"error": "Missing 'data' or 'metric_column'."})

    values = []
    for row in data:
        try:
            values.append(float(row[metric]))
        except (ValueError, TypeError, KeyError):
            continue

    if len(values) < 3:
        return json.dumps({"error": "Need at least 3 data points."})

    mean = statistics.mean(values)
    std = statistics.pstdev(values)
    med = statistics.median(values)
    total = sum(values)
    sorted_v = sorted(values)

    group_col = args.get("group_column")
    outliers = []
    for i, row in enumerate(data):
        try:
            val = float(row[metric])
        except (ValueError, TypeError, KeyError):
            continue
        z = (val - mean) / std if std > 0 else 0
        if abs(z) > 2:
            label = row.get(group_col, f"Row {i}") if group_col else f"Row {i}"
            outliers.append({"label": label, "value": val, "z_score": round(z, 2)})

    top3 = sorted(values, reverse=True)[:3]
    top3_pct = round(sum(top3) / total * 100) if total > 0 else 0

    return json.dumps({
        "statistics": {
            "count": len(values),
            "mean": round(mean, 2),
            "median": round(med, 2),
            "std_dev": round(std, 2),
            "min": sorted_v[0],
            "max": sorted_v[-1],
        },
        "anomalies": outliers,
        "concentration": {
            "top_3_share_pct": top3_pct,
            "is_concentrated": top3_pct > 50,
        },
    })
