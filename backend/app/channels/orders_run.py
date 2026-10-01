"""Background marketplace ORDER sync runner.

Tracks each marketplace order sync in the existing ``sync_runs`` table with
``run_type = 'ORDERS'`` and reports live progress plus a rolling log through
``sync_runs.progress_json`` -- the same storage, progress, heartbeat, busy-guard
and stale-reconciliation model as
:mod:`app.channels.rozetka.taxonomy_run` and :mod:`app.channels.export_run`.

No new table, no new queue, no new schedule.  This is deliberately NOT wired
into Celery Beat: an order sync is a pull, not part of the catalogue
import/export cycle, so it runs only on demand (see
``.cline/skills/automation-pipeline``).

Chosen storage:
  * run metadata / counters  -> sync_runs (run_type='ORDERS')
  * progress + rolling logs  -> sync_runs.progress_json

``sync_logs`` is intentionally NOT used: it is strictly per-job (``job_id NOT
NULL`` -> ``sync_jobs``, which models one per-product operation) and would need a
synthetic SyncJob row per run.
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime
from typing import Callable, Optional, Sequence

from app.core.db_connect import managed_connection

logger = logging.getLogger("channels.orders_run")

# An order sync can legitimately take minutes.  Rows left QUEUED/RUNNING longer
# than this without a heartbeat are declared orphaned (e.g. container restart).
STALE_RUN_MINUTES = int(os.getenv("ORDERS_STALE_MINUTES", "5"))
#: Aggregate progress DB writes: never hammer the DB per page.
WRITE_EVERY = 0.7
MAX_LOGS = 300

#: Channels this runner knows how to sync.
SYNCABLE_ORDER_CHANNELS: frozenset[str] = frozenset({"prom", "rozetka"})

#: The two order run types. They are the same operation with an optional
#: creator-date window, so they share one engine, one busy guard and one status
#: vocabulary; ``run_type`` is what distinguishes them in ``sync_runs``.
RUN_TYPE_ORDERS = "ORDERS"
RUN_TYPE_BACKFILL = "ORDERS_BACKFILL"
ORDER_RUN_TYPES: tuple[str, ...] = (RUN_TYPE_ORDERS, RUN_TYPE_BACKFILL)

#: Hard ceiling on one backfill window. Without it an accidental request could
#: pull a decade of marketplace history in one job.  Older data is reachable by
#: running several consecutive windows.
MAX_BACKFILL_DAYS = 365


class OrderSyncRunBusy(Exception):
    """An order sync is already active for this channel."""


def resolve_channel_id(cur, channel_code: str) -> int:
    cur.execute("SELECT id FROM channels WHERE code = %s", (channel_code,))
    row = cur.fetchone()
    if not row:
        raise ValueError(f"Channel '{channel_code}' is not registered")
    return int(row["id"])


def reconcile_stale_runs(cur, channel_code: Optional[str] = None) -> int:
    """Mark orphaned QUEUED/RUNNING order runs as PARTIAL.

    Idempotent and cheap (one UPDATE).  Without this a container restart would
    leave a run reporting RUNNING forever and block every later sync.
    """
    clause = "AND channel_id = (SELECT id FROM channels WHERE code = %s)" if channel_code else ""
    params = (channel_code,) if channel_code else ()
    cur.execute(
        f"""UPDATE sync_runs
            SET status='PARTIAL', finished_at=NOW(), updated_at=NOW(), heartbeat_at=NOW()
            WHERE run_type = ANY(%s::syncruntype[])
              AND status IN ('QUEUED','RUNNING')
              {clause}
              AND (heartbeat_at IS NULL
                   OR heartbeat_at < NOW() - interval '{STALE_RUN_MINUTES} minutes')
            RETURNING id""",
        (list(ORDER_RUN_TYPES), *params),
    )
    return len(cur.fetchall())


def start_order_sync(
    channel_code: str,
    user_id: Optional[int] = None,
    *,
    run_type: str = RUN_TYPE_ORDERS,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> int:
    """Create a QUEUED order-sync run for the channel.

    ``run_type`` selects between the normal current sync (``ORDERS``) and a
    historical backfill (``ORDERS_BACKFILL``).  They are the SAME operation with
    an optional creator-date window, so they share this one run row, this one
    busy guard and one status vocabulary rather than duplicating them.

    Returns the new run id.  Raises :class:`OrderSyncRunBusy` when a run is
    already QUEUED/RUNNING for this channel.

    The busy check deliberately spans BOTH order run types: a normal sync and a
    backfill for the same marketplace both mutate that channel's orders, so the
    invariant "never two jobs mutating one channel's orders at once" holds
    regardless of which one started first.  Different channels are independent
    and may run concurrently.
    """
    if channel_code not in SYNCABLE_ORDER_CHANNELS:
        raise ValueError(f"Channel '{channel_code}' cannot sync orders")
    if run_type not in ORDER_RUN_TYPES:
        raise ValueError(f"Unknown order run type '{run_type}'")
    with managed_connection() as (conn, cur):
        conn.autocommit = True
        reconcile_stale_runs(cur, channel_code)
        channel_id = resolve_channel_id(cur, channel_code)
        cur.execute(
            """SELECT count(*) AS c FROM sync_runs
               WHERE channel_id=%s AND run_type = ANY(%s::syncruntype[])
                 AND status IN ('QUEUED','RUNNING')""",
            (channel_id, list(ORDER_RUN_TYPES)),
        )
        if cur.fetchone()["c"]:
            label = "Історичний імпорт" if run_type == RUN_TYPE_BACKFILL else "Синхронізація"
            raise OrderSyncRunBusy(
                f"{label} замовлень {channel_code} вже виконується."
            )
        # The requested window is stored in progress_json so a browser refresh
        # (or a status poll from another admin) can still show it, and so the
        # run remains self-describing after it finishes.
        progress = {"logs": [], "errors": 0, "run_type": run_type}
        if run_type == RUN_TYPE_BACKFILL:
            progress["date_from"] = date_from
            progress["date_to"] = date_to
        cur.execute(
            """INSERT INTO sync_runs
               (channel_id, run_type, status, total_count, processed_count,
                progress_json, heartbeat_at, triggered_by_user_id,
                started_at, created_at, updated_at)
               VALUES (%s, %s, 'QUEUED', 0, 0, %s, NOW(), %s, NOW(), NOW(), NOW())
               RETURNING id""",
            (channel_id, run_type, json.dumps(progress, ensure_ascii=False), user_id),
        )
        return int(cur.fetchone()["id"])


def run_order_sync(
    channel_code: str,
    run_id: int,
    *,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> dict:
    """Execute one marketplace order sync in the CURRENT thread.

    Called from a worker thread (``run_in_executor`` / a Celery task), never
    from an event loop: the Rozetka client is synchronous httpx and the writes
    are synchronous psycopg2, neither of which may run on a loop.

    A whole-run failure is recorded as FAILED and a partial one as PARTIAL; in
    BOTH cases rows already committed stay committed, so one marketplace failing
    can never damage the other marketplace's data.
    """
    with managed_connection() as (conn, cur):
        conn.autocommit = True
        progress: dict = {
            "channel": channel_code,
            "date_from": date_from,
            "date_to": date_to,
            "fetched": 0, "created": 0, "updated": 0, "skipped": 0,
            "items": 0, "unmapped_items": 0, "orders_without_items": 0,
            "missing_dates": 0, "unknown_statuses": [], "errors": 0,
            "error_details": [], "current_operation": "Initializing...", "logs": [],
        }

        def _log(level: str, message: str) -> None:
            progress["logs"].append({
                "t": round(time.time(), 2),
                "ts": datetime.now().strftime("%H:%M:%S"),
                "level": level,
                "message": message,
            })
            if len(progress["logs"]) > MAX_LOGS:
                del progress["logs"][: len(progress["logs"]) - MAX_LOGS]

        last_write = [0.0]

        def _flush(force: bool = False) -> None:
            now = time.time()
            if not force and (now - last_write[0]) < WRITE_EVERY:
                return
            last_write[0] = now
            try:
                cur.execute(
                    """UPDATE sync_runs
                       SET progress_json=%s, current_stage=%s, heartbeat_at=NOW(),
                           total_count=%s, processed_count=%s, updated_at=NOW()
                       WHERE id=%s""",
                    (
                        json.dumps(progress, ensure_ascii=False),
                        progress["current_operation"],
                        int(progress["fetched"]),
                        int(progress["created"]) + int(progress["updated"]),
                        run_id,
                    ),
                )
            except Exception:
                pass

        cur.execute(
            "UPDATE sync_runs SET status='RUNNING', heartbeat_at=NOW(),"
            " updated_at=NOW() WHERE id=%s",
            (run_id,),
        )
        window = f" ({date_from}..{date_to})" if date_from and date_to else ""
        _log("INFO", f"Order sync started for {channel_code}{window}")
        _flush(force=True)

        try:
            stats = _dispatch(
                channel_code, _log, date_from=date_from, date_to=date_to
            )
            for key in ("fetched", "created", "updated", "skipped", "items",
                        "unmapped_items", "orders_without_items", "missing_dates"):
                progress[key] = int(stats.get(key) or 0)
            progress["unknown_statuses"] = list(stats.get("unknown_statuses") or [])

            errors = list(stats.get("errors") or [])
            progress["errors"] = len(errors)
            progress["error_details"] = errors[:50]

            if progress["errors"] == 0:
                final_status, level = "SUCCEEDED", "INFO"
                progress["current_operation"] = "Completed"
            else:
                final_status, level = "PARTIAL", "WARNING"
                progress["current_operation"] = "Completed with errors"
            _log(level, f"Order sync finished: created={progress['created']}, "
                        f"updated={progress['updated']}, items={progress['items']}, "
                        f"unmapped={progress['unmapped_items']}, "
                        f"errors={progress['errors']}")

            cur.execute(
                """UPDATE sync_runs
                   SET status=%s, finished_at=NOW(), heartbeat_at=NOW(),
                       updated_at=NOW(), created_count=%s, updated_count=%s,
                       failed_count=%s, skipped_count=%s, total_count=%s,
                       processed_count=%s, progress_json=%s, current_stage=%s
                   WHERE id=%s""",
                (
                    final_status, progress["created"], progress["updated"],
                    progress["errors"], progress["skipped"], progress["fetched"],
                    progress["created"] + progress["updated"],
                    json.dumps(progress, ensure_ascii=False),
                    progress["current_operation"], run_id,
                ),
            )
            return {"status": final_status, "run_id": run_id, **progress}
        except Exception as exc:  # noqa: BLE001 - the run must always be finalised
            progress["errors"] = int(progress["errors"] or 0) + 1
            progress["current_operation"] = "Failed"
            progress["error_details"] = (progress["error_details"] + [str(exc)])[:50]
            _log("ERROR", f"Order sync failed: {type(exc).__name__}: {exc}")
            try:
                cur.execute(
                    """UPDATE sync_runs
                       SET status='FAILED', finished_at=NOW(), updated_at=NOW(),
                           failed_count=%s, progress_json=%s, current_stage='Failed'
                       WHERE id=%s""",
                    (progress["errors"], json.dumps(progress, ensure_ascii=False), run_id),
                )
            except Exception:
                pass
            logger.exception("Marketplace order sync failed for %s", channel_code)
            return {"status": "FAILED", "run_id": run_id, "error": str(exc), **progress}

        return int(cur.fetchone()["id"])


def _dispatch(channel_code: str, log: Callable[[str, str], None],
              *, date_from: Optional[str] = None,
              date_to: Optional[str] = None) -> dict:
    """Route to the right channel engine and return its stats dict.

    ``date_from``/``date_to`` are the marketplace creator-date window.  They are
    passed straight through to the adapters, which already own each API's
    expected format (``YYYY-MM-DD`` for both Prom and Rozetka) -- no date
    arithmetic is re-implemented here.

    For a normal sync both are ``None``, which is the adapters' "no window"
    case, so the existing behaviour is unchanged.
    """
    if channel_code == "prom":
        import asyncio

        from app.channels.prom.orders import import_orders

        log("INFO", "Fetching orders from Prom.ua")
        # import_orders is async; run the whole coroutine on this worker thread
        # so the event loop is never touched from inside a sync worker.
        return asyncio.run(import_orders(date_from=date_from, date_to=date_to))
    if channel_code == "rozetka":
        from app.channels.rozetka.orders import import_orders

        log("INFO", "Fetching orders from Rozetka")
        return import_orders(created_from=date_from, created_to=date_to)
    raise ValueError(f"Channel '{channel_code}' cannot sync orders")


def sync_channel_orders(channel_code: str, user_id: Optional[int] = None) -> dict:
    """Start + run one marketplace order sync.  Convenience entry point.

    Mirrors ``start_*`` / ``run_*`` in the taxonomy and export engines so a
    caller (an admin endpoint, a Celery task, a test) has a single obvious
    function to invoke.  ``OrderSyncRunBusy`` propagates to the caller.
    """
    run_id = start_order_sync(channel_code, user_id)
    return run_order_sync(channel_code, run_id)


def get_order_sync_status(cur, channel_code: str,
                         run_types: Optional[Sequence[str]] = None) -> Optional[dict]:
    """UI-friendly summary of the latest ORDERS run for a channel.

    Reconciles stale runs first, so a run whose worker died cannot report
    RUNNING forever.
    """
    try:
        reconcile_stale_runs(cur, channel_code)
    except Exception:
        pass
    wanted = list(run_types) if run_types else [RUN_TYPE_ORDERS]
    cur.execute(
        """SELECT r.*, c.name AS channel_name FROM sync_runs r
           JOIN channels c ON c.id = r.channel_id
           WHERE r.run_type = ANY(%s::syncruntype[]) AND c.code=%s
           ORDER BY r.id DESC LIMIT 1""",
        (wanted, channel_code),
    )
    run = cur.fetchone()
    if not run:
        return None
    progress: dict = {}
    if run.get("progress_json"):
        try:
            progress = json.loads(run["progress_json"]) or {}
        except (ValueError, TypeError):
            progress = {}
    if not isinstance(progress, dict):
        progress = {}
    return {
        "run_id": int(run["id"]),
        "channel": channel_code,
        "channel_name": run.get("channel_name"),
        "run_type": str(run.get("run_type") or ""),
        "date_from": progress.get("date_from"),
        "date_to": progress.get("date_to"),
        "status": str(run["status"]),
        "created_count": run.get("created_count") or 0,
        "updated_count": run.get("updated_count") or 0,
        "failed_count": run.get("failed_count") or 0,
        "skipped_count": run.get("skipped_count") or 0,
        "total_count": run.get("total_count") or 0,
        "processed_count": run.get("processed_count") or 0,
        "started_at": run.get("started_at"),
        "finished_at": run.get("finished_at"),
        "current_operation": progress.get("current_operation"),
        "progress": progress,
    }


__all__ = [
    "STALE_RUN_MINUTES",
    "SYNCABLE_ORDER_CHANNELS",
    "RUN_TYPE_ORDERS",
    "RUN_TYPE_BACKFILL",
    "ORDER_RUN_TYPES",
    "MAX_BACKFILL_DAYS",
    "OrderSyncRunBusy",
    "reconcile_stale_runs",
    "start_order_sync",
    "run_order_sync",
    "sync_channel_orders",
    "get_order_sync_status",
]

