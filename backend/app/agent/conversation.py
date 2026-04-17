import uuid
from dataclasses import dataclass, field
from datetime import datetime

MAX_HISTORY = 20
TRIM_KEEP_RECENT = 6


@dataclass
class Message:
    role: str
    content: str


@dataclass
class Conversation:
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    messages: list[Message] = field(default_factory=list)
    summary: str = ""
    created_at: datetime = field(default_factory=datetime.now)
    last_active_at: datetime = field(default_factory=datetime.now)


class ConversationManager:
    def __init__(self):
        self._store: dict[str, Conversation] = {}

    def get_or_create(self, cid: str | None = None) -> Conversation:
        if cid and cid in self._store:
            self._store[cid].last_active_at = datetime.now()
            return self._store[cid]
        conv = Conversation()
        self._store[conv.id] = conv
        return conv

    def add_message(self, cid: str, role: str, content: str):
        conv = self._store.get(cid)
        if not conv:
            return
        conv.messages.append(Message(role=role, content=content))
        conv.last_active_at = datetime.now()

        if len(conv.messages) > MAX_HISTORY:
            old = conv.messages[:-TRIM_KEEP_RECENT]
            old_text = " | ".join(
                f"{m.role}: {m.content[:150]}" for m in old
            )
            conv.summary = f"Previous conversation context: {old_text}"
            conv.messages = conv.messages[-TRIM_KEEP_RECENT:]

    def get_history(self, cid: str) -> list[dict]:
        conv = self._store.get(cid)
        if not conv:
            return []

        history = []
        if conv.summary:
            history.append({"role": "user", "content": f"[Context from earlier: {conv.summary}]"})
            history.append({"role": "assistant", "content": "Understood, I have the prior context."})

        history.extend({"role": m.role, "content": m.content} for m in conv.messages)
        return history

    def list_all(self) -> list[dict]:
        return [{
            "id": c.id,
            "message_count": len(c.messages),
            "last_active_at": c.last_active_at.isoformat(),
        } for c in self._store.values()]


conversation_manager = ConversationManager()
