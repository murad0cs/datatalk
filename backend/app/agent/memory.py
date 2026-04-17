import json
import logging
import re
from pathlib import Path
from app.database import db

logger = logging.getLogger(__name__)

MEMORY_FILE = Path(__file__).parent.parent.parent / "data" / "learned_corrections.json"
MAX_CORRECTIONS = 100

# Strong signals: declarative corrections. Always treated as a correction.
# Matched with word boundaries to avoid false positives like "I know" matching "no".
_STRONG_CORRECTION_PATTERNS = [
    r"\bthat'?s\s+wrong\b", r"\bthat\s+is\s+wrong\b",
    r"\bincorrect\b", r"\bnot\s+right\b",
    r"\byou'?re\s+wrong\b", r"\bwrong\s+answer\b",
    r"\bactually\b",
    # "should be X", "should not be X", "shouldn't be X"
    r"\bshould\s+be\b", r"\bshould\s+not\s+be\b", r"\bshouldn'?t\s+be\b",
    # "shouldn't X be Y" / "shouldn't it X be Y" — up to 3 words between "shouldn't" and "be"
    r"\bshouldn'?t\s+\S+(?:\s+\S+){0,2}\s+be\b",
    # "isn't it X", "aren't they X" — disagreement phrased as rhetorical question
    r"\bisn'?t\s+it\b", r"\baren'?t\s+(?:they|those|these|we)\b",
    # "I thought X was Y" — user expected a different answer
    r"\bi\s+thought\b",
    r"\bi\s+meant\b", r"\bwhat\s+i\s+meant\b",
    r"\bfix\s+that\b", r"\bcorrect\s+that\b",
    r"\bnot\s+what\s+i\s+asked\b", r"\bmisunderstood\b",
    r"\bnope\b",
]
_STRONG_CORRECTION_RE = re.compile("|".join(_STRONG_CORRECTION_PATTERNS), re.IGNORECASE)

# Weak signals: only valid when the message reads as a statement, not a question.
# "no, it's X" → correction. "no any other year?" → follow-up, NOT a correction.
_WEAK_CORRECTION_PATTERNS = [
    r"^\s*no[,\s]",          # starts with "no," or "no " then content
    r"^\s*not\s+",           # starts with "not "
]
_WEAK_CORRECTION_RE = re.compile("|".join(_WEAK_CORRECTION_PATTERNS), re.IGNORECASE)


class AgentMemory:
    def __init__(self):
        self._corrections: list[dict] = []
        self._load()

    def _load(self):
        if MEMORY_FILE.exists():
            try:
                with open(MEMORY_FILE, "r") as f:
                    self._corrections = json.load(f)
                logger.info("Loaded %d learned corrections", len(self._corrections))
            except Exception:
                self._corrections = []

    def _save(self):
        MEMORY_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(MEMORY_FILE, "w") as f:
            json.dump(self._corrections[-MAX_CORRECTIONS:], f, indent=2)

    def is_correction(self, message: str) -> bool:
        normalized = message.strip()
        if not normalized:
            return False

        if _STRONG_CORRECTION_RE.search(normalized):
            return True

        # Weak signals only count for statements, not questions. A question mark
        # at the end means the user is asking, not correcting.
        is_question = normalized.rstrip().endswith("?")
        if not is_question and _WEAK_CORRECTION_RE.search(normalized):
            return True

        return False

    def validate_and_add(self, user_said: str, context: str) -> dict:
        """Validate and commit in one shot. Kept for callers that don't need
        to defer the write. The agent's streaming path calls `_validate_against_db`
        + `commit_validated` separately to keep the current turn's prompt free
        of the correction being handled this turn."""
        validation = self._validate_against_db(user_said, context)
        self.commit_validated(user_said, context, validation)
        return validation

    def commit_validated(self, user_said: str, context: str, validation: dict) -> None:
        """Persist a correction whose validation status was computed earlier.
        Rejected corrections are dropped; verified + accepted are stored with
        deduplication on the correction text."""
        if validation["status"] == "rejected":
            logger.info("Correction rejected: %s — %s", user_said[:60], validation["reason"])
            return

        # Deduplicate: if the exact same correction text is already stored, move
        # it to the end instead of adding a duplicate. Keeps the "last N" window
        # honest when users repeat themselves across sessions.
        normalized = user_said.strip().lower()
        self._corrections = [
            c for c in self._corrections
            if c.get("correction", "").strip().lower() != normalized
        ]

        self._corrections.append({
            "correction": user_said,
            "context": context,
            "validated": validation["status"] == "verified",
        })
        if len(self._corrections) > MAX_CORRECTIONS:
            self._corrections = self._corrections[-MAX_CORRECTIONS:]
        self._save()
        logger.info("Learned correction (%s): %s", validation["status"], user_said[:60])

    def _validate_against_db(self, correction: str, context: str) -> dict:
        """Try to verify the correction against actual data."""
        lower = correction.lower()

        # Word-boundary entity matching: `name in lower` would false-positive
        # (e.g. "anne" matches "anneal"). \b ensures we only match whole words
        # or hyphen-separated tokens the user could plausibly be naming.
        def mentions(haystack: str, needle: str) -> bool:
            pattern = r"\b" + re.escape(needle) + r"\b"
            return re.search(pattern, haystack) is not None

        try:
            employees = db.query("SELECT first_name, last_name FROM employees")
            emp_first = [e["first_name"].lower() for e in employees]
            emp_last = [e["last_name"].lower() for e in employees]

            # Load all — Northwind has 91 customers and 77 products. Earlier
            # code used LIMIT 50 which arbitrarily dropped rows (including
            # well-known names like "QUICK-Stop") and broke entity matching.
            customers = db.query("SELECT company_name FROM customers")
            cust_names = [c["company_name"].lower() for c in customers]

            products = db.query("SELECT product_name FROM products")
            prod_names = [p["product_name"].lower() for p in products]

            matched = None
            for name in emp_first + emp_last:
                if mentions(lower, name):
                    matched = name
                    break
            if not matched:
                for name in cust_names:
                    if mentions(lower, name):
                        matched = name
                        break
            if not matched:
                for name in prod_names:
                    if mentions(lower, name):
                        matched = name
                        break

            if matched:
                return {
                    "status": "verified",
                    "reason": f"References a real entity in the database ({matched!r}).",
                }

            # if it's about ordering/ranking (middle, top, first, last), accept as preference.
            # Word-boundary match so "top" doesn't false-match inside "stop"/"laptop".
            ranking_words = ["middle", "top", "bottom", "first", "last", "highest", "lowest", "rank"]
            if any(mentions(lower, w) for w in ranking_words):
                return {"status": "accepted", "reason": "Ranking/ordering preference noted."}

            # if it's a general behavioral correction, accept
            behavior_words = ["format", "show", "display", "chart", "table", "list", "don't", "always", "never", "include", "exclude"]
            if any(mentions(lower, w) for w in behavior_words):
                return {"status": "accepted", "reason": "Behavioral preference noted."}

            # if correction contains obviously false claims about data we can check
            # e.g. "there are 1000 customers" when there are 91
            number_match = re.search(r'(\d+)\s*(customers?|orders?|products?|employees?)', lower)
            if number_match:
                claimed_count = int(number_match.group(1))
                entity = number_match.group(2).rstrip('s')
                table_map = {"customer": "customers", "order": "orders", "product": "products", "employee": "employees"}
                table = table_map.get(entity)
                if table:
                    actual = db.query(f"SELECT COUNT(*)::int as c FROM {table}")
                    actual_count = actual[0]["c"]
                    if abs(claimed_count - actual_count) <= actual_count * 0.1:
                        return {"status": "verified", "reason": f"Confirmed: {actual_count} {entity}s in database."}
                    else:
                        return {
                            "status": "rejected",
                            "reason": f"Claimed {claimed_count} {entity}s but database has {actual_count}.",
                        }

            # only accept if it relates to data topics
            data_words = ["revenue", "sales", "order", "product", "customer", "employee",
                          "category", "supplier", "ship", "price", "discount", "quantity"]
            if any(w in lower for w in data_words):
                return {"status": "accepted", "reason": "Data-related correction, stored as preference."}

            return {"status": "rejected", "reason": "Not related to Northwind data."}

        except Exception as e:
            logger.warning("Validation error: %s", e)
            return {"status": "accepted", "reason": "Validation skipped due to error."}

    def get_corrections_prompt(self, user_message: str = "", limit: int = 5) -> str:
        """Build the corrections block for injection into the LLM prompt.

        If `user_message` is supplied, the block is relevance-filtered:
        always include the most recent 3 corrections (recency guarantee),
        then fill up to `limit` with the highest-scoring older ones by keyword
        overlap with the current user message. This reduces prompt bloat when
        memory has many corrections most of which are irrelevant to the turn.
        Falls back to simple "last N" if no user_message is provided.
        """
        if not self._corrections:
            return ""

        chosen: list[dict]
        if not user_message:
            chosen = self._corrections[-limit:]
        else:
            recent = self._corrections[-3:]
            older = self._corrections[:-3] if len(self._corrections) > 3 else []

            user_tokens = {w for w in re.findall(r"\w+", user_message.lower()) if len(w) > 2}

            def score(c: dict) -> int:
                text = (c.get("correction", "") + " " + c.get("context", "")).lower()
                tokens = set(re.findall(r"\w+", text))
                return len(user_tokens & tokens)

            scored = sorted(
                enumerate(older), key=lambda it: (-score(it[1]), -it[0])
            )
            slots_remaining = max(0, limit - len(recent))
            relevant = [c for _, c in scored[:slots_remaining] if score(c) > 0]
            chosen = relevant + recent

        lines = ["## Learned corrections from previous interactions:\n"]
        for c in chosen:
            verified = " (verified)" if c.get("validated") else ""
            lines.append(f"- User corrected: \"{c['correction']}\"{verified}")
        lines.append("\nApply these corrections when relevant.")
        return "\n".join(lines)

    def list_all(self) -> list[dict]:
        return self._corrections

    def clear(self) -> None:
        """Reset in-memory state and wipe the on-disk file. Used by tests."""
        self._corrections = []
        try:
            MEMORY_FILE.unlink(missing_ok=True)
        except Exception as e:
            logger.warning("Could not remove memory file: %s", e)


agent_memory = AgentMemory()
