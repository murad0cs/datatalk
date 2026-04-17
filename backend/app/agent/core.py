"""Shared agent core.

Both the JSON endpoint (orchestrator.chat) and the SSE endpoint
(stream.chat_stream) call `run_agent()` and consume the same event stream.
This guarantees confidence calibration, tool-record shape, and correction
persistence stay in sync — they can't drift apart because they come from
the same generator.

Event types yielded:
    {"type": "status", "text": str}
    {"type": "tool_record", "record": dict}
    {"type": "visualization", "viz": dict}
    {"type": "final", "result": dict}   # always last

The `final` payload is the canonical response dict; adapters either return
it (JSON) or emit it as a terminal SSE `done` event.
"""
import json
import logging
import queue
import threading
from typing import Callable, Iterator

from app.config import get_settings
from app.agent.cache import response_cache
from app.agent.conversation import conversation_manager
from app.agent.memory import agent_memory
from app.agent.llm import get_system_prompt, get_llm_caller, call_gemini
from app.agent.hallucination import verify as verify_response
from app.tools.executor import execute_parallel, ToolContext

logger = logging.getLogger(__name__)

MAX_ITERATIONS = 10
MAX_CONSECUTIVE_FAILURES = 2

TOOL_STATUS = {
    "query_database": "Querying database",
    "inspect_schema": "Inspecting schema",
    "suggest_visualization": "Creating visualization",
    "detect_anomalies": "Detecting anomalies",
}

# Status shown while the LLM is deciding the *next* tool call. The message
# reflects what the model is reviewing, which is more useful than "step N".
_REVIEW_STATUS = {
    "query_database": "Reviewing query results",
    "inspect_schema": "Reviewing schema",
    "suggest_visualization": "Reviewing chart",
    "detect_anomalies": "Reviewing analysis",
}


def _next_step_status(last_tools: list[str]) -> str:
    """Pick the status shown during an LLM call after tools ran.

    If the previous iteration was homogeneous (all queries, or all viz), use
    the specific label. If mixed, fall back to a generic phrasing. If no tools
    ran (shouldn't happen past step 1, but defensive), say 'Thinking further'.
    """
    if not last_tools:
        return "Thinking further"
    unique = set(last_tools)
    if len(unique) == 1:
        return _REVIEW_STATUS.get(next(iter(unique)), "Reviewing results")
    return "Reviewing results"


def _tool_record(tc: dict, parsed: dict) -> dict:
    record = {"tool": tc["name"]}
    if tc["name"] == "query_database":
        record["purpose"] = tc["args"].get("purpose")
        record["sql"] = tc["args"].get("sql")
        record["rowCount"] = parsed.get("row_count")
        record["error"] = parsed.get("error")
    elif parsed.get("error"):
        record["error"] = parsed.get("error")
    return record


def _compute_confidence(user_message: str, records: list[dict],
                        unverified_claims: list[dict] | None = None) -> str:
    failed = [r for r in records if r.get("error")]
    queries = [r for r in records if r.get("tool") == "query_database"]
    has_data = any((r.get("rowCount") or 0) > 0 for r in queries)

    lower_msg = user_message.lower()
    is_pushback = agent_memory.is_correction(user_message)
    positional_terms = ("middle", "median", "percentile", "nth", "3rd", "4th", "5th",
                        "first", "last", "top ", "bottom ", "rank")
    is_positional = any(t in lower_msg for t in positional_terms)
    data_shaped_unverified = (is_pushback or is_positional) and not queries

    if failed and len(failed) == len(records) and records:
        return "low"
    if data_shaped_unverified:
        return "low"
    if failed or (queries and not has_data):
        return "medium"
    if not queries:
        return "medium"
    # Hallucination signal: numbers in the response text that don't trace back
    # to the actual query results. A business user can't tell a paraphrased
    # number from a fabricated one — the confidence badge is the warning.
    if unverified_claims:
        return "medium"
    return "high"


def _iteration_status(tool_calls: list[dict]) -> Iterator[dict]:
    for tc in tool_calls:
        status = TOOL_STATUS.get(tc["name"], tc["name"])
        if tc["name"] == "query_database" and tc["args"].get("purpose"):
            status = f"Querying: {tc['args']['purpose']}"
        yield {"type": "status", "text": status}


def _accumulate_usage(total: dict, step: dict) -> None:
    """Sum a per-call usage dict into the running per-request total."""
    if not step:
        return
    for k in ("prompt", "cached", "completion"):
        total[k] = total.get(k, 0) + (step.get(k, 0) or 0)


def _streamed_call(call_fn, messages):
    """Drive a streaming LLM call from a sync generator context.

    The OpenAI SDK delivers content deltas via a callback, which can't itself
    `yield` (wrong scope). We run the call on a worker thread that pushes
    chunks to a queue; the generator drains the queue and yields
    `{"type": "token", "text": ...}` events, then returns the final result
    dict. The non-streaming fallback is built-in: if call_fn doesn't accept
    `on_chunk`, we just call it normally."""
    q: queue.Queue = queue.Queue()
    result_box: dict = {}

    def on_chunk(text: str) -> None:
        q.put(("chunk", text))

    def worker() -> None:
        try:
            result_box["result"] = call_fn(messages, on_chunk=on_chunk)
        except Exception as e:
            result_box["error"] = e
        finally:
            q.put(("done", None))

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()

    while True:
        kind, payload = q.get()
        if kind == "chunk":
            yield {"type": "token", "text": payload}
        else:  # "done"
            thread.join(timeout=5)
            if "error" in result_box:
                raise result_box["error"]
            yield {"type": "_result", "result": result_box.get("result")}
            return


def _run_openai_compatible(messages: list[dict], call_fn: Callable,
                           records: list, vizs: list, tool_ctx: ToolContext,
                           usage_total: dict) -> Iterator[dict]:
    """Yields status / tool_record / visualization events. Returns final text via the last status's text? No — use a closing convention: we set `_final_text` in the last event."""
    final_text = ""
    consecutive_failures = 0
    last_tools: list[str] = []

    for i in range(MAX_ITERATIONS):
        if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            final_text = "Analysis stopped after repeated tool failures."
            break

        # Skip a status ping on the first iteration — "Thinking" was just shown.
        # After that, show what the model is reviewing (based on what just ran).
        if i > 0:
            yield {"type": "status", "text": _next_step_status(last_tools)}

        try:
            result = None
            for ev in _streamed_call(call_fn, messages):
                if ev.get("type") == "token":
                    yield ev
                elif ev.get("type") == "_result":
                    result = ev["result"]
            if result is None:
                raise RuntimeError("Streaming call returned no result")
        except Exception as e:
            logger.exception("LLM error")
            final_text = f"LLM error: {e}"
            break

        _accumulate_usage(usage_total, result.get("usage"))

        if not result["tool_calls"]:
            final_text = result["text"] or ""
            break

        raw = result.get("raw_message")
        # In streaming mode `raw_message` is None; the accumulated text is on
        # `result["text"]`. Either way, fall back gracefully.
        assistant_content = raw.content if raw else (result.get("text") or None)
        messages.append({
            "role": "assistant",
            "content": assistant_content,
            "tool_calls": [{
                "id": tc["id"], "type": "function",
                "function": {"name": tc["name"], "arguments": json.dumps(tc["args"])},
            } for tc in result["tool_calls"]],
        })

        yield from _iteration_status(result["tool_calls"])

        result_strings = execute_parallel(result["tool_calls"], tool_ctx)
        had_failure = False
        for tc, result_str in zip(result["tool_calls"], result_strings):
            parsed = json.loads(result_str)
            record = _tool_record(tc, parsed)
            records.append(record)
            if record.get("error"):
                had_failure = True
            elif tc["name"] == "query_database" and parsed.get("row_count"):
                yield {"type": "status", "text": f"Found {parsed['row_count']} rows"}
            yield {"type": "tool_record", "record": record}
            if tc["name"] == "suggest_visualization" and parsed.get("type") == "visualization":
                vizs.append(parsed)
                yield {"type": "visualization", "viz": parsed}

        consecutive_failures = consecutive_failures + 1 if had_failure else 0
        last_tools = [tc["name"] for tc in result["tool_calls"]]

        for tc, rs in zip(result["tool_calls"], result_strings):
            messages.append({"role": "tool", "tool_call_id": tc["id"], "content": rs})
    else:
        final_text = final_text or "Reached maximum analysis steps."

    # Signal completion text through a terminal sentinel. Caller reads records/vizs for side-effects.
    yield {"type": "_final_text", "text": final_text}


def _run_gemini(history: list[dict], records: list, vizs: list, tool_ctx: ToolContext,
                usage_total: dict, system_instruction: str | None = None) -> Iterator[dict]:
    from google.genai import types

    contents = [
        types.Content(
            role="user" if m["role"] == "user" else "model",
            parts=[types.Part.from_text(text=m["content"])],
        ) for m in history
    ]

    final_text = ""
    consecutive_failures = 0
    last_tools: list[str] = []
    for i in range(MAX_ITERATIONS):
        if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            final_text = "Analysis stopped after repeated tool failures."
            break

        if i > 0:
            yield {"type": "status", "text": _next_step_status(last_tools)}

        try:
            result = call_gemini(contents, system_instruction=system_instruction)
        except Exception as e:
            logger.exception("LLM error")
            final_text = f"LLM error: {e}"
            break

        _accumulate_usage(usage_total, result.get("usage"))

        if not result["tool_calls"]:
            final_text = result["text"]
            break

        contents.append(types.Content(role="model", parts=result["raw_parts"]))
        yield from _iteration_status(result["tool_calls"])

        result_strings = execute_parallel(result["tool_calls"], tool_ctx)
        had_failure = False
        for tc, result_str in zip(result["tool_calls"], result_strings):
            parsed = json.loads(result_str)
            record = _tool_record(tc, parsed)
            records.append(record)
            if record.get("error"):
                had_failure = True
            elif tc["name"] == "query_database" and parsed.get("row_count"):
                yield {"type": "status", "text": f"Found {parsed['row_count']} rows"}
            yield {"type": "tool_record", "record": record}
            if tc["name"] == "suggest_visualization" and parsed.get("type") == "visualization":
                vizs.append(parsed)
                yield {"type": "visualization", "viz": parsed}

        consecutive_failures = consecutive_failures + 1 if had_failure else 0
        last_tools = [tc["name"] for tc in result["tool_calls"]]

        fn_responses = [
            types.Part.from_function_response(name=tc["name"], response={"result": rs})
            for tc, rs in zip(result["tool_calls"], result_strings)
        ]
        contents.append(types.Content(role="user", parts=fn_responses))
    else:
        final_text = final_text or "Reached maximum analysis steps."

    yield {"type": "_final_text", "text": final_text}


def run_agent(user_message: str, conversation_id: str | None = None,
              system_prompt_override: str | None = None) -> Iterator[dict]:
    """Run the agent, yielding progress events. Last event is always `final`.

    system_prompt_override is used by the eval harness to swap in a baseline prompt
    for comparison. Production traffic passes None.
    """
    settings = get_settings()
    provider = settings.resolve_provider()

    if provider == "none":
        yield {
            "type": "final",
            "result": {
                "conversationId": "",
                "text": "No LLM API key configured. Add one to .env.",
                "toolCalls": [], "visualizations": [], "confidence": "low",
                "correction": None,
                "unverifiedClaims": [],
                "usage": {"prompt": 0, "cached": 0, "completion": 0,
                          "paid_input_tokens": 0, "total": 0},
            },
        }
        return

    cached = response_cache.get(user_message)
    if cached:
        yield {"type": "status", "text": "Retrieving cached result"}
        # Don't serve the original call's usage numbers on a cache hit — no LLM
        # call was made, so the honest number is zero. Flag it so the UI can
        # distinguish "cached response" from "live low-token answer".
        served = {
            **cached,
            "unverifiedClaims": cached.get("unverifiedClaims", []),
            "usage": {
                "prompt": 0, "cached": 0, "completion": 0,
                "paid_input_tokens": 0, "total": 0,
                "served_from_cache": True,
            },
        }
        yield {"type": "final", "result": served}
        return

    conversation = conversation_manager.get_or_create(conversation_id)
    conversation_manager.add_message(conversation.id, "user", user_message)
    history = conversation_manager.get_history(conversation.id)

    # Correction handling is deferred: we detect + validate now (to pick the right
    # status label and emit an SSE event), but we don't commit to memory until
    # AFTER the LLM response is generated. Otherwise the just-stored correction
    # lands in this turn's system prompt and biases the LLM into agreeing with
    # itself on pushback-shaped messages ("shouldn't it be X?"). Future turns
    # still see it; only this turn is insulated.
    pending_correction: dict | None = None
    correction_result: dict | None = None
    if agent_memory.is_correction(user_message):
        prev_messages = [m for m in history if m["role"] == "assistant"]
        context = prev_messages[-1]["content"][:200] if prev_messages else ""
        validation = agent_memory._validate_against_db(user_message, context)
        pending_correction = {
            "user_said": user_message,
            "context": context,
            "validation": validation,
        }
        correction_result = {
            "status": validation["status"],  # verified | accepted | rejected
            "reason": validation["reason"],
        }
        status_label = {
            "verified": "Learned correction (verified against DB)",
            "accepted": "Noted correction (preference)",
            "rejected": "Rejected correction (contradicts DB)",
        }.get(validation["status"], "Learning from correction")
        yield {"type": "status", "text": status_label}

    yield {"type": "status", "text": "Thinking"}

    records: list[dict] = []
    vizs: list[dict] = []
    tool_ctx = ToolContext()
    usage_total: dict = {"prompt": 0, "cached": 0, "completion": 0}
    final_text = ""

    if provider in ("openai", "anthropic", "groq"):
        call_fn, compact = get_llm_caller(provider)
        base_prompt = system_prompt_override or get_system_prompt(compact=compact)
        messages = [{"role": "system", "content": base_prompt}]
        # Corrections injected as a SEPARATE system message, relevance-filtered
        # by the current user message. Split form keeps the base prompt a
        # stable cacheable prefix even when memory changes turn-to-turn.
        corrections_block = agent_memory.get_corrections_prompt(user_message=user_message)
        if corrections_block:
            messages.append({"role": "system", "content": corrections_block})
        messages.extend({"role": m["role"], "content": m["content"]} for m in history)
        # On pushback-shaped messages, inject a system reminder right before
        # the user's message so the instruction is close to the generation point
        # and harder for the model to ignore on long contexts.
        if pending_correction and correction_result and correction_result["status"] != "rejected":
            pushback_reminder = (
                "CRITICAL: The user is challenging your previous answer. "
                "Re-run the SAME ranking/positional query you ran last turn to verify your original answer. "
                "Do NOT look up the product the user suggested — re-run the original query. "
                "If the result still matches your previous answer, firmly restate it with the SQL as evidence. "
                "Only change your answer if the re-run query produces a genuinely different result."
            )
            messages.insert(-1, {"role": "system", "content": pushback_reminder})
        gen = _run_openai_compatible(messages, call_fn, records, vizs, tool_ctx, usage_total)
    elif provider == "gemini":
        corrections_block = agent_memory.get_corrections_prompt(user_message=user_message)
        gemini_system = get_system_prompt()
        if corrections_block:
            gemini_system = gemini_system + "\n\n" + corrections_block
        gen = _run_gemini(history, records, vizs, tool_ctx, usage_total, gemini_system)
    else:
        gen = iter([{"type": "_final_text", "text": f"Unknown provider: {provider}"}])

    for event in gen:
        if event.get("type") == "_final_text":
            final_text = event["text"]
            break
        yield event

    yield {"type": "status", "text": "Composing response"}

    if not final_text or len(final_text.strip()) < 5:
        final_text = "I wasn't able to generate a clear answer. Please try rephrasing your question."

    # Hallucination verification: extract numeric claims from the final text and
    # check each one against the query rows this run actually fetched. Unverified
    # claims are surfaced in the API response and downgrade confidence to Medium.
    unverified_claims = verify_response(
        final_text, tool_ctx.all_query_rows, tool_ctx.query_row_counts,
    )

    confidence = _compute_confidence(user_message, records, unverified_claims)
    conversation_manager.add_message(conversation.id, "assistant", final_text)

    # Now safe to persist: the response is already composed and can't be
    # influenced by seeing this correction in the prompt.
    if pending_correction is not None:
        agent_memory.commit_validated(
            pending_correction["user_said"],
            pending_correction["context"],
            pending_correction["validation"],
        )

    # Derive a paid-input number: cached tokens (50% off on OpenAI) count as half.
    paid_input = usage_total["prompt"] - usage_total["cached"] // 2
    result = {
        "conversationId": conversation.id,
        "text": final_text,
        "toolCalls": records,
        "visualizations": vizs,
        "confidence": confidence,
        "correction": correction_result,
        "unverifiedClaims": unverified_claims,
        "usage": {
            **usage_total,
            "paid_input_tokens": max(0, paid_input),
            "total": usage_total["prompt"] + usage_total["completion"],
        },
    }

    response_cache.put(user_message, result)
    yield {"type": "final", "result": result}
