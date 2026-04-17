"""JSON endpoint adapter — drains run_agent() and returns the final result dict."""
from app.agent.core import run_agent


def chat(user_message: str, conversation_id: str | None = None,
         system_prompt_override: str | None = None) -> dict:
    final = None
    for event in run_agent(user_message, conversation_id, system_prompt_override):
        if event.get("type") == "final":
            final = event["result"]
    return final or {
        "conversationId": "",
        "text": "Internal error: no final event emitted.",
        "toolCalls": [], "visualizations": [], "confidence": "low",
        "correction": None,
        "unverifiedClaims": [],
        "usage": {"prompt": 0, "cached": 0, "completion": 0,
                  "paid_input_tokens": 0, "total": 0},
    }
