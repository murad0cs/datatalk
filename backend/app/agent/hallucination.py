"""Post-hoc hallucination detection for the final response.

The brief names hallucination detection as one of the four Reliability & Trust
examples, alongside query validation, confidence scoring, and graceful failure.
This module closes that loop.

The verifier extracts numeric claims from the response text — currency amounts
("$267,868", "$267K", "$1.2M"), percentages ("42%"), and count claims with
domain nouns ("91 customers", "830 orders") — and checks each one against the
numeric values actually present in the query rows the agent fetched this turn.
Unverified claims are returned so the confidence scorer can downgrade and the
UI can flag them.

Design notes:

* Currency and counts use relative tolerance (5%) to accept rounded paraphrases
  like "approximately $267K" against an actual $267,868.31. Percentages use
  absolute tolerance (1.5%) because they rarely need multi-order-of-magnitude
  comparison.
* Numbers with no currency/percent/noun anchor (e.g. "the 3rd highest") are
  skipped — ordinal/positional references aren't factual claims about data.
* row_count values from each query are added to the known-value pool, which
  lets the verifier validate "we have N orders" style claims.
* Case is ignored, commas are stripped, K/M/B suffixes are expanded.
"""
from __future__ import annotations

import re
from typing import Iterable


_CURRENCY_RE = re.compile(
    r"\$\s?([\d,]+(?:\.\d+)?)\s*([KkMmBb])?"
)
_PERCENT_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s?%"
)
_COUNT_RE = re.compile(
    r"\b(\d{1,3}(?:,\d{3})*|\d+)\s+(orders?|customers?|products?|employees?|suppliers?|categories|rows?)\b",
    re.IGNORECASE,
)

_SUFFIX_MULTIPLIER = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}

_CURRENCY_TOLERANCE = 0.05  # 5% relative
_COUNT_TOLERANCE = 0.05     # 5% relative (covers rounded counts)
_PERCENT_TOLERANCE = 1.5    # 1.5 absolute percentage points


def _parse_number(raw: str, suffix: str | None = None) -> float | None:
    try:
        value = float(raw.replace(",", ""))
    except ValueError:
        return None
    if suffix:
        value *= _SUFFIX_MULTIPLIER.get(suffix.lower(), 1)
    return value


def extract_claims(text: str) -> list[dict]:
    """Return a list of {kind, value, raw} for each numeric claim in `text`.

    kind is one of "currency", "percent", "count".
    raw is the exact substring as it appeared (for display in the UI badge).
    """
    claims: list[dict] = []

    for m in _CURRENCY_RE.finditer(text):
        value = _parse_number(m.group(1), m.group(2))
        if value is not None:
            claims.append({"kind": "currency", "value": value, "raw": m.group(0).strip()})

    for m in _PERCENT_RE.finditer(text):
        value = _parse_number(m.group(1))
        if value is not None:
            claims.append({"kind": "percent", "value": value, "raw": m.group(0).strip()})

    for m in _COUNT_RE.finditer(text):
        value = _parse_number(m.group(1))
        if value is not None:
            claims.append({"kind": "count", "value": value, "raw": m.group(0).strip()})

    return claims


def collect_known_values(rows: Iterable[dict], row_counts: Iterable[int]) -> list[float]:
    """Flatten every numeric value from the known row sets, plus the per-query
    row counts. Booleans are excluded (isinstance-of-int trap)."""
    values: list[float] = []
    for row in rows:
        for v in row.values():
            if isinstance(v, bool):
                continue
            if isinstance(v, (int, float)):
                values.append(float(v))
    for c in row_counts:
        if isinstance(c, (int, float)):
            values.append(float(c))
    return values


def _matches(claim_value: float, known: Iterable[float], kind: str) -> bool:
    """Return True if claim_value is within tolerance of any known value."""
    if kind == "percent":
        return any(abs(claim_value - k) <= _PERCENT_TOLERANCE for k in known)

    tolerance = _COUNT_TOLERANCE if kind == "count" else _CURRENCY_TOLERANCE
    for k in known:
        if k == 0:
            if claim_value == 0:
                return True
            continue
        if abs(claim_value - k) / abs(k) <= tolerance:
            return True
    return False


def verify(response_text: str, all_query_rows: list[dict],
           query_row_counts: list[int]) -> list[dict]:
    """Return the list of unverified claims, each as {kind, value, raw}.

    If there were no queries this turn (agent responded from capability/
    off-topic path), we skip verification — there are no data claims to check
    against known data.
    """
    if not all_query_rows and not query_row_counts:
        return []

    known = collect_known_values(all_query_rows, query_row_counts)
    if not known:
        return []

    claims = extract_claims(response_text)
    unverified = [c for c in claims if not _matches(c["value"], known, c["kind"])]
    return unverified
