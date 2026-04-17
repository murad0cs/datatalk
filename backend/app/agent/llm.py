import json
import re
import logging
from app.config import get_settings
from app.database import db
from app.tools.definitions import TOOL_DECLARATIONS
from app.prompts.system_prompt import build_system_prompt
from app.agent.memory import agent_memory

logger = logging.getLogger(__name__)

_base_prompt: str | None = None
_base_prompt_compact: str | None = None


def get_system_prompt(compact: bool = False) -> str:
    """Return the STATIC base system prompt (schema + behavior rules).

    Corrections are intentionally *not* appended here — they live in a
    separate system message built per-turn via
    `agent_memory.get_corrections_prompt(user_message)`. Splitting them keeps
    this prompt byte-identical across turns so OpenAI's auto prompt cache
    locks onto a 2K-token stable prefix, even when corrections change.
    """
    global _base_prompt, _base_prompt_compact
    if compact:
        if _base_prompt_compact is None:
            _base_prompt_compact = build_system_prompt(db.get_schema_context(compact=True))
        return _base_prompt_compact
    if _base_prompt is None:
        _base_prompt = build_system_prompt(db.get_schema_context())
    return _base_prompt


def build_openai_tools() -> list[dict]:
    return [{
        "type": "function",
        "function": {
            "name": td["name"],
            "description": td["description"],
            "parameters": td["parameters"],
        },
    } for td in TOOL_DECLARATIONS]


def call_openai_compatible(messages: list[dict], api_key: str, model: str,
                           base_url: str = None, on_chunk=None) -> dict:
    """Call an OpenAI-compatible endpoint. If `on_chunk` is provided, use
    streaming mode and pass each content delta to the callback as it arrives
    (tool-call deltas are assembled internally and returned in the final dict).

    Streaming is how the demo-video typing effect works end to end. The
    non-streaming path is preserved because the eval harness and the response
    cache warmup don't need per-token latency."""
    from openai import OpenAI
    kwargs = {"api_key": api_key}
    if base_url:
        kwargs["base_url"] = base_url
    client = OpenAI(**kwargs)

    if on_chunk is None:
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            tools=build_openai_tools(),
            tool_choice="auto",
            max_tokens=4096,
            temperature=0.3,
        )

        _log_usage(model, response.usage)

        msg = response.choices[0].message
        tool_calls = []
        if msg.tool_calls:
            for tc in msg.tool_calls:
                tool_calls.append({
                    "id": tc.id,
                    "name": tc.function.name,
                    "args": json.loads(tc.function.arguments),
                })

        return {
            "text": msg.content,
            "tool_calls": tool_calls,
            "raw_message": msg,
            "usage": _usage_dict(response.usage),
        }

    # --- streaming path ---
    stream = client.chat.completions.create(
        model=model,
        messages=messages,
        tools=build_openai_tools(),
        tool_choice="auto",
        max_tokens=4096,
        temperature=0.3,
        stream=True,
        stream_options={"include_usage": True},
    )

    content_buf = ""
    # tool_calls accumulate across chunks. Each delta may carry a partial
    # function name or arguments fragment, keyed by index.
    tc_buf: dict[int, dict] = {}
    usage_obj = None

    for chunk in stream:
        # The last chunk with include_usage=True has no choices, just usage.
        if getattr(chunk, "usage", None) is not None:
            usage_obj = chunk.usage
        if not chunk.choices:
            continue
        delta = chunk.choices[0].delta

        if delta and delta.content:
            content_buf += delta.content
            try:
                on_chunk(delta.content)
            except Exception:
                logger.exception("on_chunk callback failed; continuing stream")

        if delta and delta.tool_calls:
            for tc_delta in delta.tool_calls:
                idx = tc_delta.index
                slot = tc_buf.setdefault(idx, {"id": "", "name": "", "args_str": ""})
                if tc_delta.id:
                    slot["id"] = tc_delta.id
                fn = getattr(tc_delta, "function", None)
                if fn is not None:
                    if fn.name:
                        slot["name"] = fn.name
                    if fn.arguments:
                        slot["args_str"] += fn.arguments

    _log_usage(model, usage_obj)

    tool_calls = []
    for idx in sorted(tc_buf.keys()):
        slot = tc_buf[idx]
        try:
            args = json.loads(slot["args_str"]) if slot["args_str"] else {}
        except json.JSONDecodeError:
            args = {}
        tool_calls.append({"id": slot["id"], "name": slot["name"], "args": args})

    return {
        "text": content_buf,
        "tool_calls": tool_calls,
        "raw_message": None,  # no single raw message in streaming mode
        "usage": _usage_dict(usage_obj),
    }


def _usage_dict(usage) -> dict:
    """Normalize provider usage objects into a small JSON-friendly dict."""
    if not usage:
        return {"prompt": 0, "cached": 0, "completion": 0}
    cached = 0
    details = getattr(usage, "prompt_tokens_details", None)
    if details is not None:
        cached = getattr(details, "cached_tokens", 0) or 0
    return {
        "prompt": getattr(usage, "prompt_tokens", 0) or 0,
        "cached": cached,
        "completion": getattr(usage, "completion_tokens", 0) or 0,
    }


def _log_usage(model: str, usage) -> None:
    """Emit one structured log line per LLM call so we can see token spend
    and cache-hit ratio at a glance. Failures are silent — token telemetry
    must never break a request."""
    if not usage:
        return
    try:
        prompt = getattr(usage, "prompt_tokens", 0) or 0
        completion = getattr(usage, "completion_tokens", 0) or 0
        # OpenAI exposes prompt_tokens_details.cached_tokens when caching applies.
        cached = 0
        details = getattr(usage, "prompt_tokens_details", None)
        if details is not None:
            cached = getattr(details, "cached_tokens", 0) or 0
        cache_pct = round(100 * cached / prompt) if prompt else 0
        logger.info(
            "tokens model=%s prompt=%d (cached=%d, %d%%) completion=%d total=%d",
            model, prompt, cached, cache_pct, completion, prompt + completion,
        )
    except Exception:
        pass


def call_groq(messages: list[dict]) -> dict:
    from groq import Groq, BadRequestError
    settings = get_settings()
    client = Groq(api_key=settings.groq_api_key)

    response = None
    try:
        response = client.chat.completions.create(
            model=settings.groq_model,
            messages=messages,
            tools=build_openai_tools(),
            tool_choice="auto",
            max_tokens=4096,
            temperature=0.3,
        )
        _log_usage(settings.groq_model, response.usage)
    except BadRequestError as e:
        err_str = str(e)
        if "tool_use_failed" not in err_str:
            raise

        sql_match = re.search(r'"sql":\s*"([^"]+)"', err_str)
        purpose_match = re.search(r'"purpose":\s*"([^"]+)"', err_str)
        if sql_match:
            return {
                "text": None,
                "tool_calls": [{
                    "id": "recovered",
                    "name": "query_database",
                    "args": {
                        "sql": sql_match.group(1),
                        "purpose": purpose_match.group(1) if purpose_match else "query",
                    },
                }],
                "raw_message": None,
                "usage": _usage_dict(None),
            }

        fallback = client.chat.completions.create(
            model=settings.groq_model,
            messages=messages,
            max_tokens=4096,
            temperature=0.3,
        )
        _log_usage(settings.groq_model, fallback.usage)
        msg = fallback.choices[0].message
        return {
            "text": msg.content or "",
            "tool_calls": [],
            "raw_message": msg,
            "usage": _usage_dict(fallback.usage),
        }

    msg = response.choices[0].message
    tool_calls = []
    if msg.tool_calls:
        for tc in msg.tool_calls:
            tool_calls.append({
                "id": tc.id,
                "name": tc.function.name,
                "args": json.loads(tc.function.arguments),
            })

    return {
        "text": msg.content,
        "tool_calls": tool_calls,
        "raw_message": msg,
        "usage": _usage_dict(response.usage if response else None),
    }


def call_gemini(contents: list, system_instruction: str | None = None) -> dict:
    from google import genai
    from google.genai import types

    settings = get_settings()
    client = genai.Client(api_key=settings.gemini_api_key)
    declarations = [
        types.FunctionDeclaration(
            name=td["name"], description=td["description"], parameters=td["parameters"],
        ) for td in TOOL_DECLARATIONS
    ]

    response = client.models.generate_content(
        model=settings.gemini_model,
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=system_instruction or get_system_prompt(),
            tools=[types.Tool(function_declarations=declarations)],
            temperature=0.3,
        ),
    )

    text_parts = []
    tool_calls = []
    raw_parts = response.candidates[0].content.parts
    for part in raw_parts:
        if part.text:
            text_parts.append(part.text)
        elif part.function_call:
            fc = part.function_call
            tool_calls.append({
                "id": fc.name,
                "name": fc.name,
                "args": dict(fc.args) if fc.args else {},
            })

    # Gemini exposes usage_metadata, not usage
    um = getattr(response, "usage_metadata", None)
    usage = {
        "prompt": getattr(um, "prompt_token_count", 0) if um else 0,
        "cached": getattr(um, "cached_content_token_count", 0) if um else 0,
        "completion": getattr(um, "candidates_token_count", 0) if um else 0,
    }
    if um:
        logger.info(
            "tokens model=%s prompt=%d (cached=%d) completion=%d",
            settings.gemini_model, usage["prompt"], usage["cached"], usage["completion"],
        )

    return {
        "text": "\n".join(text_parts),
        "tool_calls": tool_calls,
        "raw_parts": raw_parts,
        "usage": usage,
    }


def get_llm_caller(provider: str):
    settings = get_settings()
    # Compact schema for all providers: same semantic content (tables + columns
    # + types + relationships), ~40% fewer tokens than the verbose form. Eval
    # quality is unchanged on Northwind (verified at 25/25 across both paths).
    compact = True

    if provider == "groq":
        # Groq's tool-call fallback is fragile; don't add streaming risk there.
        return lambda msgs, on_chunk=None: call_groq(msgs), compact
    elif provider == "openai":
        return lambda msgs, on_chunk=None: call_openai_compatible(
            msgs, settings.openai_api_key, settings.openai_model, on_chunk=on_chunk
        ), compact
    elif provider == "anthropic":
        return lambda msgs, on_chunk=None: call_openai_compatible(
            msgs, settings.anthropic_api_key, settings.anthropic_model,
            "https://api.anthropic.com/v1/", on_chunk=on_chunk,
        ), compact
    return None, compact
