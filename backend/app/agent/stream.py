"""SSE endpoint adapter — re-emits run_agent() events as Server-Sent Events."""
import json

from app.agent.core import run_agent


def _sse(event_type: str, data: dict) -> dict:
    return {"event": event_type, "data": json.dumps(data)}


def chat_stream(user_message: str, conversation_id: str | None = None,
                system_prompt_override: str | None = None):
    for event in run_agent(user_message, conversation_id, system_prompt_override):
        t = event.get("type")
        if t == "status":
            yield _sse("status", {"text": event["text"]})
        elif t == "token":
            yield _sse("token", {"text": event["text"]})
        elif t == "final":
            yield _sse("done", event["result"])
        # tool_record / visualization events are already captured in the final
        # payload's `toolCalls` and `visualizations` arrays — no need to emit
        # them inline over SSE. The frontend consumes status + token + done.
