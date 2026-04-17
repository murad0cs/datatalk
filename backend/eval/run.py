"""DataTalk eval harness.

Runs a JSON-defined set of business questions against a live backend
(localhost:3001 by default), scores each case on expected/forbidden phrases,
SQL patterns, tool-use, and confidence — then reports per-category pass rates.

Usage:
    python eval/run.py                       # run all cases via /api/chat
    python eval/run.py --stream              # run via /api/chat/stream (SSE)
    python eval/run.py --baseline            # swap in minimal prompt for A/B
    python eval/run.py --category positional # only one category
    python eval/run.py --case pos-01         # only one case

Output:
    eval/results.json          — production run
    eval/results_stream.json   — streaming path
    eval/results_baseline.json — baseline prompt run
    stdout                     — pretty summary table
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.request
from collections import defaultdict
from pathlib import Path

BASE = os.environ.get("DATATALK_BASE", "http://localhost:3001")
EVAL_DIR = Path(__file__).parent
CASES_FILE = EVAL_DIR / "cases.json"
RESULTS_FILE = EVAL_DIR / "results.json"
RESULTS_STREAM_FILE = EVAL_DIR / "results_stream.json"
RESULTS_BASELINE_FILE = EVAL_DIR / "results_baseline.json"

CONFIDENCE_RANK = {"low": 0, "medium": 1, "high": 2}


def post(path, body, timeout=120):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def post_sse(path, body, timeout=120):
    """POST to an SSE endpoint and parse the stream. Returns the final `done` payload."""
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
    )
    final = None
    buf = b""
    with urllib.request.urlopen(req, timeout=timeout) as r:
        current_event = None
        while True:
            chunk = r.read(4096)
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                line = line.decode("utf-8").rstrip("\r")
                if line.startswith("event: "):
                    current_event = line[7:].strip()
                elif line.startswith("data: "):
                    payload = line[6:]
                    if current_event == "done":
                        try:
                            final = json.loads(payload)
                        except json.JSONDecodeError:
                            pass
                    current_event = None
                elif line == "":
                    current_event = None
    if final is None:
        raise RuntimeError("SSE stream ended without a 'done' event")
    return final


def contains_any(text, phrases):
    if not phrases:
        return False
    t = text.lower()
    return any(p.lower() in t for p in phrases)


def evaluate_case(case, response):
    text = response.get("text") or ""
    tool_calls = response.get("toolCalls") or []
    queries = [tc for tc in tool_calls if tc.get("tool") == "query_database"]
    concat_sql = " ".join((q.get("sql") or "") for q in queries)
    confidence = response.get("confidence") or "low"
    visualizations = response.get("visualizations") or []

    checks = []

    if case.get("expect_any"):
        ok = contains_any(text, case["expect_any"])
        checks.append(("expect_any", ok, f"found={ok}"))

    if case.get("forbid_any"):
        hit = contains_any(text, case["forbid_any"])
        checks.append(("forbid_any", not hit, f"forbidden_phrase_present={hit}"))

    if case.get("must_query") is True:
        ok = len(queries) >= 1
        checks.append(("must_query", ok, f"queries={len(queries)}"))
    elif case.get("must_query") is False:
        ok = len(queries) == 0
        checks.append(("no_query", ok, f"queries={len(queries)}"))

    if case.get("min_queries"):
        ok = len(queries) >= case["min_queries"]
        checks.append(("min_queries", ok, f"queries={len(queries)} need>={case['min_queries']}"))

    if case.get("min_rows") is not None:
        # rowCount from the final query_database call must be >= min_rows
        last_row_count = (queries[-1].get("rowCount") if queries else None) or 0
        ok = last_row_count >= case["min_rows"]
        checks.append(("min_rows", ok, f"last_query_rows={last_row_count} need>={case['min_rows']}"))

    if case.get("exact_rows") is not None:
        last_row_count = (queries[-1].get("rowCount") if queries else None) or 0
        ok = last_row_count == case["exact_rows"]
        checks.append(("exact_rows", ok, f"last_query_rows={last_row_count} need=={case['exact_rows']}"))

    if case.get("sql_regex"):
        ok = bool(re.search(case["sql_regex"], concat_sql))
        checks.append(("sql_regex", ok, f"pattern={case['sql_regex']}"))

    if case.get("must_visualize") is True:
        ok = len(visualizations) >= 1 and isinstance(visualizations[0].get("data"), list) and len(visualizations[0]["data"]) > 0
        checks.append(("must_visualize", ok, f"viz_count={len(visualizations)}"))

    if case.get("min_confidence"):
        need = CONFIDENCE_RANK[case["min_confidence"]]
        got = CONFIDENCE_RANK[confidence]
        ok = got >= need
        checks.append(("min_confidence", ok, f"got={confidence} need>={case['min_confidence']}"))

    if case.get("max_confidence"):
        need = CONFIDENCE_RANK[case["max_confidence"]]
        got = CONFIDENCE_RANK[confidence]
        ok = got <= need
        checks.append(("max_confidence", ok, f"got={confidence} need<={case['max_confidence']}"))

    passed = all(ok for _, ok, _ in checks) if checks else True
    return {
        "passed": passed,
        "checks": checks,
        "confidence": confidence,
        "queries": len(queries),
        "text_preview": text[:200].replace("\n", " "),
        "sql_preview": concat_sql[:300].replace("\n", " "),
    }


def run_case(case, stream=False, prompt_override=None):
    endpoint = "/api/chat/stream" if stream else "/api/chat"
    caller = post_sse if stream else post

    convo = None
    if case.get("seed"):
        seed_body = {"message": case["seed"]}
        if prompt_override:
            seed_body["systemPromptOverride"] = prompt_override
        seed = caller(endpoint, seed_body)
        convo = seed["conversationId"]

    body = {"message": case["question"], "conversationId": convo}
    if prompt_override:
        body["systemPromptOverride"] = prompt_override

    t0 = time.time()
    resp = caller(endpoint, body)
    dt = time.time() - t0

    result = evaluate_case(case, resp)
    result["id"] = case["id"]
    result["category"] = case["category"]
    result["question"] = case["question"]
    result["seeded"] = bool(case.get("seed"))
    result["duration_s"] = round(dt, 2)
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--category", help="Only run this category")
    ap.add_argument("--case", help="Only run this case id")
    ap.add_argument("--stream", action="store_true", help="Exercise /api/chat/stream (SSE path)")
    ap.add_argument("--baseline", action="store_true", help="Override system prompt with minimal baseline prompt")
    ap.add_argument("--no-clear-cache", dest="clear_cache", action="store_false", default=True)
    args = ap.parse_args()

    with open(CASES_FILE, encoding="utf-8") as f:
        cases = json.load(f)["cases"]

    if args.category:
        cases = [c for c in cases if c["category"] == args.category]
    if args.case:
        cases = [c for c in cases if c["id"] == args.case]

    if not cases:
        print("No cases match filter.")
        return 1

    if args.clear_cache:
        for path in ("/api/cache", "/api/memory"):
            try:
                req = urllib.request.Request(BASE + path, method="DELETE")
                urllib.request.urlopen(req, timeout=5).read()
            except Exception as e:
                print(f"(warn) could not clear {path}: {e}")

    prompt_override = None
    if args.baseline:
        # Import lazily so eval harness works without a Python env that has the backend installed.
        sys.path.insert(0, str(EVAL_DIR.parent))
        from eval.baseline_prompt import build_baseline_prompt
        prompt_override = build_baseline_prompt()

    mode_label = ("stream" if args.stream else "direct") + ("+baseline" if args.baseline else "")
    print(f"Mode: {mode_label}  cases: {len(cases)}\n")

    results = []
    for i, case in enumerate(cases, 1):
        print(f"[{i}/{len(cases)}] {case['id']:<12} ({case['category']}) ... ", end="", flush=True)
        try:
            r = run_case(case, stream=args.stream, prompt_override=prompt_override)
        except Exception as e:
            r = {"id": case["id"], "category": case["category"], "passed": False,
                 "error": str(e), "checks": [], "duration_s": 0,
                 "question": case["question"]}
        tag = "PASS" if r["passed"] else "FAIL"
        print(f"{tag:<4}  ({r.get('duration_s', 0)}s)")
        if not r["passed"]:
            for name, ok, detail in r.get("checks", []):
                if not ok:
                    print(f"    - {name}: {detail}")
            if r.get("error"):
                print(f"    - error: {r['error']}")
        results.append(r)

    # Per-category summary
    by_cat = defaultdict(list)
    for r in results:
        by_cat[r["category"]].append(r)

    print("\n" + "=" * 60)
    print(f"{'Category':<14} {'Pass':>5} {'Total':>6}  Pass%")
    print("-" * 60)
    total_pass = 0
    for cat in sorted(by_cat):
        rs = by_cat[cat]
        passed = sum(1 for r in rs if r["passed"])
        total_pass += passed
        pct = 100.0 * passed / len(rs) if rs else 0
        print(f"{cat:<14} {passed:>5} {len(rs):>6}  {pct:>5.1f}%")
    print("-" * 60)
    total_pct = 100.0 * total_pass / len(results) if results else 0
    print(f"{'OVERALL':<14} {total_pass:>5} {len(results):>6}  {total_pct:>5.1f}%")

    report = {
        "mode": mode_label,
        "total": len(results),
        "passed": total_pass,
        "percent": total_pct,
        "by_category": {cat: {"passed": sum(1 for r in rs if r["passed"]), "total": len(rs)}
                        for cat, rs in by_cat.items()},
        "cases": results,
    }
    if args.baseline:
        out = RESULTS_BASELINE_FILE
    elif args.stream:
        out = RESULTS_STREAM_FILE
    else:
        out = RESULTS_FILE
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nFull report: {out}")
    return 0 if total_pass == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
