"""Recovery for interrupted catalog-sync pipelines."""
from __future__ import annotations

import json
import logging
from typing import Optional

import psycopg2
import psycopg2.extras

from app.core.config import settings
from app.core.db_connect import DB
from app.tasks import state
from app.tasks.lock import CatalogSyncLock

logger = logging.getLogger("deploy.recovery")

RUN_INTERRUPTED = "INTERRUPTED"

_REAL_DICT = psycopg2.extras.RealDictCursor


def mark_run_interrupted(
    run_id: int,
    reason: str,
    *,
    release_lock: bool = True,
) -> bool:
    run = state.load_catalog_run(run_id)
    if not run or run["status"] != state.RUN_RUNNING:
        return False
    details = {"reason": reason, "recoverable": True}
    conn = psycopg2.connect(DB)
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE catalog_sync_runs SET status = %s, finished_at = NOW(),"
            " error_details_json = %s, updated_at = NOW() WHERE id = %s"
            " AND status = 'RUNNING'",
            (RUN_INTERRUPTED, json.dumps(details, ensure_ascii=False), run_id),
        )
        ok = cur.rowcount == 1
        conn.commit()
    finally:
        conn.close()
    if ok and release_lock:
        token = run.get("lock_token")
        if token:
            CatalogSyncLock().release(token)
            state.clear_lock_token(run_id)
    if ok:
        state.append_run_log(run_id, "ERROR", f"Pipeline interrupted: {reason}")
        try:
            from app.imports.job_health import cancel_queued_jobs_of_run
            cancel_queued_jobs_of_run(run_id)
        except Exception:
            logger.warning(
                "Could not close queued jobs of interrupted run %s", run_id,
                exc_info=True,
            )
    return ok


def interrupt_active_pipeline(reason: str) -> Optional[int]:
    run = state.get_running_catalog_run()
    if not run:
        return None
    if mark_run_interrupted(run["id"], reason):
        return run["id"]
    return None


def reconcile_stale_running_runs() -> int:
    """Mark RUNNING runs with expired heartbeat as INTERRUPTED (not SUCCEEDED)."""
    timeout_sec = int(settings.CATALOG_SYNC_LOCK_TIMEOUT)
    reason = json.dumps(
        {
            "reason": "Pipeline heartbeat expired — worker lost or stalled",
            "recoverable": True,
        },
        ensure_ascii=False,
    )
    conn = psycopg2.connect(DB)
    try:
        cur = conn.cursor(cursor_factory=_REAL_DICT)
        cur.execute(
            "UPDATE catalog_sync_runs SET status = %s, finished_at = NOW(),"
            " error_details_json = %s, updated_at = NOW()"
            " WHERE status = 'RUNNING'"
            "   AND (heartbeat_at IS NULL"
            "        OR heartbeat_at < NOW() - make_interval(secs => %s))"
            " RETURNING id, lock_token",
            (RUN_INTERRUPTED, reason, timeout_sec),
        )
        rows = cur.fetchall()
        conn.commit()
    finally:
        conn.close()
    lock = CatalogSyncLock()
    for row in rows:
        token = row.get("lock_token")
        if token:
            lock.release(token)
            state.clear_lock_token(row["id"])
        state.append_run_log(
            row["id"], "ERROR", "Pipeline marked INTERRUPTED (heartbeat expired)",
        )
        try:
            from app.imports.job_health import cancel_queued_jobs_of_run
            cancel_queued_jobs_of_run(row["id"])
        except Exception:
            logger.warning(
                "Could not close queued jobs of interrupted run %s", row["id"],
                exc_info=True,
            )
    return len(rows)


def on_worker_shutdown() -> dict:
    """Best-effort hook when celery worker receives SIGTERM."""
    run = state.get_running_catalog_run()
    if not run:
        return {"interrupted": None}
    rid = mark_run_interrupted(
        run["id"],
        "Worker shutdown (deploy or container stop) before pipeline finished",
    )
    return {"interrupted": rid}
