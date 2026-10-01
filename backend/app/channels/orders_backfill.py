"""Historical marketplace order backfill (explicit creator-date window).

A backfill is the SAME operation as the normal order sync with one extra
argument: a creator-date window.  Nothing here re-implements normalisation,
status mapping, product mapping, idempotency or transaction handling -- the
existing channel engines and :mod:`app.channels.order_store` do all of that.

    UI -> POST /orders/backfill
       -> start_order_sync(run_type='ORDERS_BACKFILL', date_from, date_to)
       -> background thread -> run_order_sync(...)  (existing engine)
       -> sync_runs progress
       -> UI polls GET /orders/backfill/status
       -> analytics refetch on a terminal state

Date semantics
--------------
The admin picks DATE-ONLY bounds and this module converts them ONCE into the
``YYYY-MM-DD`` strings each marketplace API documents, so the two adapters never
have to re-derive them.  The range is INCLUSIVE on both ends and the end date is
passed through unchanged; both APIs treat ``date_to``/``created_to`` as an
inclusive day.  Verified live against Rozetka on 2026-09-30: an order created
2026-09-28 is returned for a window ending 2026-09-30, and a window ending
2026-09-07 correctly returns nothing.

No timestamp arithmetic is invented here: the adapters own each API's timezone.
"""

from __future__ import annotations

import json
import logging
from datetime import date
from typing import Optional

from app.channels.orders_run import (
    MAX_BACKFILL_DAYS,
    RUN_TYPE_BACKFILL,
    SYNCABLE_ORDER_CHANNELS,
)

logger = logging.getLogger(__name__)


class BackfillValidationError(ValueError):
    """The requested window or channel selection is not acceptable."""


def validate_window(date_from: Optional[date], date_to: Optional[date]) -> tuple[str, str]:
    """Validate an inclusive date window; return API-ready ``YYYY-MM-DD`` bounds.

    Raises :class:`BackfillValidationError` with a Ukrainian, user-facing message;
    the endpoint turns that into ``422``.
    """
    if date_from is None:
        raise BackfillValidationError("Вкажіть початкову дату (Від)")
    if date_to is None:
        raise BackfillValidationError("Вкажіть кінцеву дату (До)")
    if date_from > date_to:
        raise BackfillValidationError("Початкова дата не може бути пізнішою за кінцеву")

    # Inclusive on both ends, so a single-day window (from == to) is valid.
    span_days = (date_to - date_from).days + 1
    if span_days > MAX_BACKFILL_DAYS:
        raise BackfillValidationError(
            f"Період задовгий: {span_days} дн. Максимум за один імпорт — "
            f"{MAX_BACKFILL_DAYS} дн. Розділіть історію на кілька імпортів."
        )
    return date_from.strftime("%Y-%m-%d"), date_to.strftime("%Y-%m-%d")


def validate_channels(channels: Optional[list[str]]) -> list[str]:
    """Validate the channel selection. Website is never backfillable."""
    if not channels:
        raise BackfillValidationError("Виберіть хоча б один канал")
    unique: list[str] = []
    for raw in channels:
        code = (raw or "").strip().lower()
        if not code:
            continue
        if code not in SYNCABLE_ORDER_CHANNELS:
            raise BackfillValidationError(
                f"Канал '{raw}' не підтримує історичний імпорт. "
                f"Доступні: {', '.join(sorted(SYNCABLE_ORDER_CHANNELS))}"
            )
        if code not in unique:
            unique.append(code)
    if not unique:
        raise BackfillValidationError("Виберіть хоча б один канал")
    return unique


def resolve_latest_run_id(cur, channel_code: str) -> Optional[int]:
    """Newest backfill run for a channel, or ``None``.

    Lets a browser refresh (or another admin) find a backfill that is already
    running or finished, so the UI recovers the state from the backend instead
    of relying on React state.
    """
    cur.execute(
        """SELECT r.id FROM sync_runs r
           JOIN channels c ON c.id = r.channel_id
           WHERE r.run_type = %s AND c.code = %s
           ORDER BY r.id DESC LIMIT 1""",
        (RUN_TYPE_BACKFILL, channel_code),
    )
    row = cur.fetchone()
    return int(row["id"]) if row else None


def _empty_item(code: str) -> dict:
    return {
        "channel": code, "run_id": None, "status": None, "active": False,
        "date_from": None, "date_to": None, "processed": 0, "created": 0,
        "updated": 0, "skipped": 0, "errors": 0, "items": 0,
        "unmapped_items": 0, "orders_without_items": 0, "total": None,
        "current_operation": None, "started_at": None, "finished_at": None,
    }


def backfill_status(cur, channel_codes: Optional[list[str]] = None) -> dict:
    """Read-only snapshot of the latest backfill run per channel.

    Progress comes from ``sync_runs`` -- the same source the normal-sync status
    endpoint already reads -- so a page refresh cannot lose it.

    ``total`` is populated ONLY when the run recorded a real marketplace
    ``totalCount``.  When it is ``None`` the caller must render "Оброблено: N"
    and must NOT invent a percentage against a made-up denominator.
    """
    wanted = channel_codes or sorted(SYNCABLE_ORDER_CHANNELS)
    items: list[dict] = []
    active = False

    for code in wanted:
        run_id = resolve_latest_run_id(cur, code)
        if run_id is None:
            items.append(_empty_item(code))
            continue

        cur.execute(
            """SELECT r.*, c.name AS channel_name FROM sync_runs r
               JOIN channels c ON c.id = r.channel_id WHERE r.id = %s""",
            (run_id,),
        )
        run = cur.fetchone()
        progress: dict = {}
        if run and run.get("progress_json"):
            try:
                progress = json.loads(run["progress_json"]) or {}
            except (TypeError, ValueError):
                progress = {}
        if not isinstance(progress, dict):
            progress = {}

        status = str(run["status"]) if run else None
        is_active = status in ("QUEUED", "RUNNING")
        active = active or is_active
        total = int(run["total_count"]) if run and run.get("total_count") else None
        items.append({
            "channel": code,
            "channel_name": (run or {}).get("channel_name"),
            "run_id": run_id,
            "status": status,
            "active": is_active,
            "date_from": progress.get("date_from"),
            "date_to": progress.get("date_to"),
            "processed": int((run or {}).get("processed_count") or 0),
            "total": total,
            "created": int(progress.get("created") or 0),
            "updated": int(progress.get("updated") or 0),
            "skipped": int(progress.get("skipped") or 0),
            "errors": int(progress.get("errors") or 0),
            "items": int(progress.get("items") or 0),
            "unmapped_items": int(progress.get("unmapped_items") or 0),
            "orders_without_items": int(progress.get("orders_without_items") or 0),
            "current_operation": progress.get("current_operation"),
            "started_at": (run or {}).get("started_at"),
            "finished_at": (run or {}).get("finished_at"),
        })

    return {"items": items, "active": active, "max_days": MAX_BACKFILL_DAYS}


__all__ = [
    "BackfillValidationError",
    "MAX_BACKFILL_DAYS",
    "validate_window",
    "validate_channels",
    "resolve_latest_run_id",
    "backfill_status",
]
