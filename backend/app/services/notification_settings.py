"""Admin notification settings stored in the ``settings`` table as JSON."""
from __future__ import annotations

import json
import re
from typing import Any

from email_validator import EmailNotValidError, validate_email

NOTIFICATION_SETTINGS_KEY = "notification_settings"

EVENT_NEW_ORDER = "new_order"

_DEFAULT: dict[str, Any] = {
    "events": {
        EVENT_NEW_ORDER: {"enabled": False},
    },
    "recipients": [],
}

_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def default_notification_settings() -> dict[str, Any]:
    return json.loads(json.dumps(_DEFAULT))


def _normalize_email(raw: str) -> str:
    value = (raw or "").strip()
    if not value:
        raise ValueError("Введіть email-адресу")
    try:
        validated = validate_email(value, check_deliverability=False)
    except EmailNotValidError as exc:
        raise ValueError("Невірний формат email") from exc
    return validated.normalized.lower()


def normalize_recipients(recipients: list[str] | None) -> list[str]:
    """Validate, normalize (lowercase), and dedupe recipient emails."""
    if not recipients:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for raw in recipients:
        email = _normalize_email(str(raw))
        if email in seen:
            continue
        seen.add(email)
        out.append(email)
    return out


def parse_notification_settings(raw: str | None) -> dict[str, Any]:
    if not raw:
        return default_notification_settings()
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return default_notification_settings()
    if not isinstance(data, dict):
        return default_notification_settings()
    events = data.get("events") if isinstance(data.get("events"), dict) else {}
    new_order = events.get(EVENT_NEW_ORDER) if isinstance(events.get(EVENT_NEW_ORDER), dict) else {}
    enabled = bool(new_order.get("enabled"))
    recipients_raw = data.get("recipients")
    recipients: list[str] = []
    if isinstance(recipients_raw, list):
        for item in recipients_raw:
            if isinstance(item, str) and item.strip():
                try:
                    recipients.append(_normalize_email(item))
                except ValueError:
                    continue
    # Dedupe while preserving order
    seen: set[str] = set()
    deduped: list[str] = []
    for email in recipients:
        if email in seen:
            continue
        seen.add(email)
        deduped.append(email)
    return {
        "events": {EVENT_NEW_ORDER: {"enabled": enabled}},
        "recipients": deduped,
    }


def validate_notification_settings_payload(data: dict[str, Any]) -> dict[str, Any]:
    """Validate a full settings document from the admin API."""
    if not isinstance(data, dict):
        raise ValueError("Невірний формат налаштувань")
    events_in = data.get("events")
    if not isinstance(events_in, dict):
        raise ValueError("Невірний формат подій сповіщень")
    new_order_in = events_in.get(EVENT_NEW_ORDER)
    if not isinstance(new_order_in, dict):
        raise ValueError("Невірні налаштування події «Нове замовлення»")
    enabled = bool(new_order_in.get("enabled"))
    recipients_in = data.get("recipients")
    if recipients_in is None:
        recipients_in = []
    if not isinstance(recipients_in, list):
        raise ValueError("Список одержувачів має бути масивом")
    if len(recipients_in) > 50:
        raise ValueError("Занадто багато одержувачів (максимум 50)")
    normalized: list[str] = []
    seen: set[str] = set()
    for item in recipients_in:
        email = _normalize_email(str(item))
        if email in seen:
            raise ValueError(f"Дублікат email: {email}")
        seen.add(email)
        normalized.append(email)
    return {
        "events": {EVENT_NEW_ORDER: {"enabled": enabled}},
        "recipients": normalized,
    }


def read_notification_settings(cur) -> dict[str, Any]:
    cur.execute(
        "SELECT value FROM settings WHERE key = %s",
        (NOTIFICATION_SETTINGS_KEY,),
    )
    row = cur.fetchone()
    raw = row["value"] if row and row.get("value") is not None else None
    if raw is None and row is None:
        return default_notification_settings()
    return parse_notification_settings(raw)


def write_notification_settings(cur, payload: dict[str, Any]) -> dict[str, Any]:
    validated = validate_notification_settings_payload(payload)
    encoded = json.dumps(validated, ensure_ascii=False)
    cur.execute(
        "UPDATE settings SET value = %s, updated_at = NOW() WHERE key = %s",
        (encoded, NOTIFICATION_SETTINGS_KEY),
    )
    if cur.rowcount == 0:
        cur.execute(
            "INSERT INTO settings (key, value, is_secret, created_at, updated_at) "
            "VALUES (%s, %s, FALSE, NOW(), NOW())",
            (NOTIFICATION_SETTINGS_KEY, encoded),
        )
    return validated


def is_new_order_notification_enabled(cfg: dict[str, Any]) -> bool:
    return bool(cfg.get("events", {}).get(EVENT_NEW_ORDER, {}).get("enabled"))
