"""Storefront search analytics.

One row is one executed search (Enter, the search button, a history item,
or "show all"), not a keystroke. The suggestion endpoint never calls this.
Personal data is not collected: no IP, cookie, account, email or phone.
A query that itself looks like an email or a phone number is stored redacted.
"""
import re

from app.core.db_connect import admin_cursor

SOURCES = frozenset({"header", "mobile", "search_page"})
MAX_LEN = 200

_EMAIL = re.compile(r"[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}", re.IGNORECASE)
_PHONE_CANDIDATE = re.compile(r"(?<!\w)\+?\d[\d\-\s().]{8,20}\d(?!\w)")


def _redact_phones(text: str) -> str:
    def repl(match: re.Match) -> str:
        raw = match.group(0)
        digits = re.sub(r"\D", "", raw)
        if raw.lstrip().startswith("+") and 10 <= len(digits) <= 15:
            return "[phone]"
        if len(digits) == 10 and digits.startswith("0"):
            return "[phone]"
        if len(digits) == 12 and digits.startswith("380"):
            return "[phone]"
        return raw

    return _PHONE_CANDIDATE.sub(repl, text)


def prepare_search_query(raw: str) -> tuple[str, str] | None:
    """Return (display text, grouping key) or None when nothing should be stored."""
    if not isinstance(raw, str):
        return None
    text = " ".join(raw.split())
    if not text:
        return None
    text = _EMAIL.sub("[email]", text)
    text = _redact_phones(text)
    text = " ".join(text.split())
    if not text:
        return None
    text = text[:MAX_LEN]
    return text, text.casefold()[:MAX_LEN]


def record_search_event(raw: str, source: str) -> bool:
    """Insert one event. Returns False when the query or source is not stored.

    Raises on a database failure so the caller can keep the product search
    response and only drop the analytics write.
    """
    if source not in SOURCES:
        return False
    prepared = prepare_search_query(raw)
    if prepared is None:
        return False
    display, normalized = prepared
    conn, cur = admin_cursor()
    try:
        cur.execute(
            """
            INSERT INTO search_events (
                query_text, query_normalized, source, created_at, updated_at
            )
            VALUES (%s, %s, %s, NOW(), NOW())
            """,
            (display, normalized, source),
        )
    finally:
        conn.close()
    return True
