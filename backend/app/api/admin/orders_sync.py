"""Admin marketplace ORDER synchronisation API.

Backs the «Оновити статистику» action on the analytics dashboard.

WHAT THIS IS
------------
A thin HTTP shell around the EXISTING order-sync machinery.  It owns no sync
logic of its own:

* the run row, the busy guard and the stale-run reconciliation come from
  :func:`app.channels.orders_run.start_order_sync`;
* the actual Prom/Rozetka import runs in
  :func:`app.channels.orders_run.run_order_sync`;
* the status the UI polls is
  :func:`app.channels.orders_run.get_order_sync_status`, which reads the same
  ``sync_runs`` rows the exporter and taxonomy runners already use.

There is deliberately no second engine, no second table and no new queue.

WHY A THREAD AND NOT AN ``await``
---------------------------------
The web request must stay lightweight: a marketplace pull can take minutes, so
running it inline would hold the request open and block the event loop. The
sync therefore runs on its own daemon thread (see ``_start_background_sync``),
which is the same "fire and forget" shape the import and export starters use.

It is a plain ``threading.Thread`` rather than ``loop.run_in_executor`` because
this endpoint is a sync ``def``: FastAPI executes it in a threadpool worker,
where ``asyncio.get_event_loop()`` raises ``RuntimeError`` (there is no loop on
that thread) and the app-level handler masks it as an opaque 500. A thread needs
no event loop, so it behaves the same in every context.

The Celery task ``app.tasks.channel_orders.sync_marketplace_orders`` wraps the
exact same ``run_order_sync`` and stays available for programmatic dispatch;
this route deliberately does not depend on a broker being reachable, which keeps
the button working in environments without a running worker.

Only ``prom`` and ``rozetka`` can be synced.  ``website`` orders are the
storefront's own system of record and are never imported through this path.
"""

import logging
import threading
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app.api.admin.deps import require_admin
from app.channels.orders_backfill import (
    BackfillValidationError,
    backfill_status,
    validate_channels,
    validate_window,
)
from app.channels.orders_run import (
    OrderSyncRunBusy,
    RUN_TYPE_BACKFILL,
    SYNCABLE_ORDER_CHANNELS,
    get_order_sync_status,
    run_order_sync,
    start_order_sync,
)
from app.core.db_connect import admin_cursor

logger = logging.getLogger(__name__)

router = APIRouter()

#: Run states that mean "the worker is done; stop polling".
TERMINAL_STATUSES = frozenset({"SUCCEEDED", "PARTIAL", "FAILED"})

#: States that mean a run is still in flight.
ACTIVE_STATUSES = frozenset({"QUEUED", "RUNNING"})


class OrderSyncRequest(BaseModel):
    """Body of ``POST /orders/sync``. Empty/absent -> every syncable channel."""

    channels: Optional[list[str]] = None


def _run_in_thread(channel_code: str, run_id: int) -> None:
    """Worker-thread body. Never lets an exception escape unlogged.

    ``run_order_sync`` already records FAILED / PARTIAL on the run row itself,
    so a crash here still leaves an inspectable terminal state rather than a
    run stuck at QUEUED forever.
    """
    try:
        result = run_order_sync(channel_code, run_id)
        logger.info("Order sync finished for %s: %s", channel_code, result.get("status"))
    except Exception:  # noqa: BLE001 - must not kill the executor thread silently
        logger.exception("Order sync thread failed for %s (run %s)", channel_code, run_id)


def _start_background_sync(channel_code: str, run_id: int) -> None:
    """Detach the sync onto its own daemon thread and return immediately.

    A plain ``threading.Thread`` is used deliberately, NOT
    ``loop.run_in_executor``:

      * this endpoint is a sync ``def``, so FastAPI already runs it in a
        threadpool worker where there is **no event loop**. Calling
        ``asyncio.get_event_loop()`` there raises
        ``RuntimeError: There is no current event loop in thread ...``, which
        the app-level handler turns into an opaque
        ``500 {"detail":"Internal server error"}``. The pre-existing
        ``get_event_loop()`` call sites in imports.py / export.py are all
        ``async def``, so they run on the loop and are unaffected.
      * a thread needs no loop at all, so the dispatch works identically
        whether or not an event loop is present.

    The thread is a daemon, so it can never block interpreter shutdown. Its
    lifetime is bounded by the sync itself, and the run row is reconciled to
    PARTIAL if the process dies mid-sync (see ``reconcile_stale_runs``).
    """
    threading.Thread(
        target=_run_in_thread,
        args=(channel_code, run_id),
        name=f"orders-sync-{channel_code}",
        daemon=True,
    ).start()


def _resolve_user_id(user: dict | None) -> Optional[int]:
    """Return the id only if it really exists in ``users``.

    ``sync_runs.triggered_by_user_id`` has a foreign key, so passing an id from
    a stale or fabricated session would fail the INSERT and surface as a 500.
    Verifying it here keeps the run attributable AND keeps the endpoint
    answering with a meaningful state. The column is nullable, so ``None`` is a
    valid "system-triggered" value.
    """
    raw = (user or {}).get("id")
    if not raw:
        return None
    try:
        user_id = int(raw)
    except (TypeError, ValueError):
        return None
    conn, cur = admin_cursor()
    try:
        cur.execute("SELECT 1 FROM users WHERE id = %s", (user_id,))
        return user_id if cur.fetchone() else None
    finally:
        conn.close()


@router.post("/orders/sync")
def start_order_sync_endpoint(
    data: Optional[OrderSyncRequest] = None,
    user: dict = Depends(require_admin),
):
    """Start marketplace order synchronisation in the background.

    Returns the created runs so the UI can poll ``/orders/sync/status``.

    ``409`` is returned when a sync is already active for the requested
    channels — the guard is the engine's own, not a second lock.
    """
    requested = (data.channels if data else None) or sorted(SYNCABLE_ORDER_CHANNELS)

    unknown = [c for c in requested if c not in SYNCABLE_ORDER_CHANNELS]
    if unknown:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Канал '{unknown[0]}' не підтримує синхронізацію замовлень. "
                f"Доступні: {', '.join(sorted(SYNCABLE_ORDER_CHANNELS))}"
            ),
        )

    user_id = _resolve_user_id(user)
    started: list[dict] = []
    busy: list[dict] = []

    for channel_code in dict.fromkeys(requested):
        try:
            run_id = start_order_sync(channel_code, user_id)
        except OrderSyncRunBusy as exc:
            # Already in flight for this channel: report it, do not duplicate.
            busy.append({"channel": channel_code, "reason": str(exc)})
            continue
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            # A DB-level failure (e.g. a trigger FK the engine cannot satisfy)
            # must surface as a clear error, never as a bare 500 with a stack.
            logger.exception("Could not start order sync for %s", channel_code)
            raise HTTPException(
                status_code=503,
                detail=f"Не вдалося запустити синхронізацію: {channel_code}",
            ) from exc

        _start_background_sync(channel_code, run_id)
        started.append({"channel": channel_code, "run_id": run_id})

    if not started:
        # Everything requested was already running.
        raise HTTPException(status_code=409, detail="Синхронізація вже виконується")

    return {
        "ok": True,
        "started": started,
        "skipped": busy,
        "detail": "Синхронізацію замовлень запущено",
    }



@router.get("/orders/sync/status")
def order_sync_status(
    channel: Optional[str] = Query(
        None, description="One channel, or omit for every syncable channel."
    ),
    user: dict = Depends(require_admin),
):
    """Latest ORDERS run per channel, for polling after «Оновити статистику».

    A channel with no run yet is reported as ``status: null`` rather than
    omitted, so the UI can render all channels consistently.
    """
    if channel and channel not in SYNCABLE_ORDER_CHANNELS:
        raise HTTPException(status_code=422, detail=f"Невідомий канал '{channel}'")

    wanted = [channel] if channel else sorted(SYNCABLE_ORDER_CHANNELS)

    conn, cur = admin_cursor()
    try:
        items = []
        for code in wanted:
            run = get_order_sync_status(cur, code) or {}
            items.append({
                "channel": code,
                "channel_name": run.get("channel_name"),
                "run_id": run.get("run_id"),
                "status": run.get("status"),
                "active": bool(run.get("run_id")) and run.get("status") in ACTIVE_STATUSES,
                "created_count": run.get("created_count", 0),
                "updated_count": run.get("updated_count", 0),
                "skipped_count": run.get("skipped_count", 0),
                "failed_count": run.get("failed_count", 0),
                "current_operation": run.get("current_operation"),
                "started_at": run.get("started_at"),
                "finished_at": run.get("finished_at"),
            })
        active = any(i["active"] for i in items)
        # When no channel is in flight, surface the newest finished run so the
        # UI can show its counters without a second request.
        latest = None
        if not active:
            finished = [i for i in items if i["status"] in TERMINAL_STATUSES]
            if finished:
                latest = max(finished, key=lambda i: i["run_id"] or 0)
    finally:
        conn.close()

    return {
        "items": items,
        "latest": latest,
        "active": active,
        "terminal_statuses": sorted(TERMINAL_STATUSES),
    }


# ══════════════════════════════════════════════════════════════════════════
# Historical backfill
#
# A SEPARATE admin operation from the normal sync above.  It is intentionally
# NOT triggered by «Оновити статистику»: refreshing current statistics must
# never kick off a months-long historical pull.
#
# It reuses the same engine (start_order_sync / run_order_sync with
# run_type='ORDERS_BACKFILL'), the same busy guard, the same sync_runs progress
# and the same normalisation/upsert path -- only the creator-date window is
# added.  Credentials stay server-side; the browser sends a date range and a
# channel list and nothing else.
# ══════════════════════════════════════════════════════════════════════════


class BackfillRequest(BaseModel):
    """Body of ``POST /orders/backfill``.

    ``date_from``/``date_to`` are DATE-ONLY and INCLUSIVE on both ends.
    """

    date_from: Optional[date] = Field(
        None, alias="from",
        description="Inclusive start date, ISO (YYYY-MM-DD).",
    )
    date_to: Optional[date] = Field(
        None, alias="to",
        description="Inclusive end date, ISO (YYYY-MM-DD).",
    )
    channels: Optional[list[str]] = Field(
        None, description="Any of: prom, rozetka. Website is never backfilled.",
    )

    model_config = ConfigDict(populate_by_name=True)


def _backfill_thread(channel_code: str, run_id: int,
                     date_from: str, date_to: str) -> None:
    """Worker body for one channel's backfill. Never lets an exception escape."""
    try:
        result = run_order_sync(
            channel_code, run_id, date_from=date_from, date_to=date_to
        )
        logger.info(
            "Backfill finished for %s: %s", channel_code, result.get("status")
        )
    except Exception:  # noqa: BLE001 - the run row itself records the failure
        logger.exception("Backfill thread failed for %s (run %s)", channel_code, run_id)


@router.post("/orders/backfill")
def start_backfill(
    data: BackfillRequest,
    user: dict = Depends(require_admin),
):
    """Start a historical marketplace order import for an explicit date range.

    Lightweight: creates the run rows and returns immediately.  The actual
    pagination happens on a background thread, so the request never blocks.

    * ``422`` invalid / missing dates, from > to, range > MAX_BACKFILL_DAYS,
      empty selection, ``website`` or an unknown channel.
    * ``409`` the channel already has an order run in flight (normal sync OR
      backfill) -- the engine's own guard, not a second lock.
    """
    try:
        date_from, date_to = validate_window(data.date_from, data.date_to)
        channels = validate_channels(data.channels)
    except BackfillValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    user_id = _resolve_user_id(user)
    started: list[dict] = []
    busy: list[dict] = []

    for channel_code in channels:
        try:
            run_id = start_order_sync(
                channel_code,
                user_id,
                run_type=RUN_TYPE_BACKFILL,
                date_from=date_from,
                date_to=date_to,
            )
        except OrderSyncRunBusy as exc:
            busy.append({"channel": channel_code, "reason": str(exc)})
            continue
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            logger.exception("Could not start backfill for %s", channel_code)
            raise HTTPException(
                status_code=503,
                detail=f"Не вдалося запустити імпорт: {channel_code}",
            ) from exc

        threading.Thread(
            target=_backfill_thread,
            args=(channel_code, run_id, date_from, date_to),
            name=f"orders-backfill-{channel_code}",
            daemon=True,
        ).start()
        started.append({"channel": channel_code, "run_id": run_id})

    if not started:
        raise HTTPException(
            status_code=409, detail="Імпорт уже виконується для вибраних каналів"
        )

    return {
        "ok": True,
        "started": started,
        "skipped": busy,
        "date_from": date_from,
        "date_to": date_to,
        "detail": "Історичний імпорт запущено",
    }


@router.get("/orders/backfill/status")
def backfill_status_endpoint(
    channel: Optional[str] = Query(
        None, description="Restrict to one channel, or omit for all.",
    ),
    user: dict = Depends(require_admin),
):
    """Per-channel backfill progress, read from ``sync_runs``.

    Survives a browser refresh: the UI re-reads this instead of trusting React
    state, so an admin who reloads mid-import still sees the run and cannot
    accidentally start a second one.
    """
    if channel and channel not in SYNCABLE_ORDER_CHANNELS:
        raise HTTPException(status_code=422, detail=f"Невідомий канал '{channel}'")

    conn, cur = admin_cursor()
    try:
        return backfill_status(cur, [channel] if channel else None)
    finally:
        conn.close()
