import hashlib
import time
import logging
import os

logger = logging.getLogger(__name__)

TTL_SECONDS = 300
MAX_ENTRIES = 200

_INSTANCE_ID = hashlib.md5(f"{os.getpid()}:{time.time()}".encode()).hexdigest()[:6]

_NON_DATA_PATTERNS = [
    "who are you", "what are you", "hello", "hi", "hey", "thanks",
    "thank you", "help", "what can you do", "how are you",
    "can you", "what's your", "whats your", "your strength",
    "who is the president", "who is the prime minister",
]


class ResponseCache:
    def __init__(self):
        self._store: dict[str, dict] = {}
        self._data_fingerprint: str = ""
        self._fingerprint_ts: float = 0
        self._fingerprint_ttl: float = 30

    def _get_data_fingerprint(self) -> str:
        now = time.time()
        if self._data_fingerprint and (now - self._fingerprint_ts) < self._fingerprint_ttl:
            return self._data_fingerprint

        try:
            from app.database import db
            result = db.query(
                "SELECT "
                "(SELECT COUNT(*) FROM orders) AS o, "
                "(SELECT COUNT(*) FROM order_details) AS od, "
                "(SELECT COUNT(*) FROM customers) AS c"
            )
            r = result[0]
            raw = f"{r['o']}:{r['od']}:{r['c']}"
            self._data_fingerprint = hashlib.md5(raw.encode()).hexdigest()[:8]
            self._fingerprint_ts = now
        except Exception:
            self._data_fingerprint = "unknown"

        return self._data_fingerprint

    def _is_standalone_question(self, message: str) -> bool:
        """Only cache questions that make sense without conversation context."""
        normalized = message.strip().lower()

        if len(normalized) < 15:
            return False

        if any(normalized.startswith(p) or normalized == p for p in _NON_DATA_PATTERNS):
            return False

        # short or vague questions likely depend on context
        words = normalized.split()
        if len(words) < 6:
            return False

        return True

    def _make_key(self, message: str) -> str:
        normalized = message.strip().lower()
        fingerprint = self._get_data_fingerprint()
        raw = f"{_INSTANCE_ID}:{fingerprint}:{normalized}"
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def get(self, message: str) -> dict | None:
        if not self._is_standalone_question(message):
            return None
        key = self._make_key(message)
        entry = self._store.get(key)
        if not entry:
            return None
        if time.time() - entry["ts"] > TTL_SECONDS:
            del self._store[key]
            return None
        logger.info("Cache hit: %s", message[:50])
        return entry["response"]

    def put(self, message: str, response: dict):
        if not self._is_standalone_question(message):
            return
        if response.get("confidence") == "low":
            return
        if "error" in response.get("text", "").lower()[:50]:
            return

        key = self._make_key(message)
        if len(self._store) >= MAX_ENTRIES:
            oldest_key = min(self._store, key=lambda k: self._store[k]["ts"])
            del self._store[oldest_key]
        self._store[key] = {"response": response, "ts": time.time()}

    def clear(self):
        self._store.clear()
        self._data_fingerprint = ""
        self._fingerprint_ts = 0


response_cache = ResponseCache()
