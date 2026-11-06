"""Import job lifecycle helpers.

Central place for:
- stale-job reconciliation (a job the worker STARTED but stopped heartbeating),
- cooperative cancellation,
- label maps for import stages/statuses.

The heartbeat/status columns are persisted on `import_jobs`; the importer
writes them directly. This module only reads/transitions state.
"""

import json
import os
from typing import Optional

import psycopg2

from app.core.db_connect import DB

# Default staleness threshold. The import runner reports progress at least
# every N products and also runs a lightweight heartbeat thread, so a
# RUNNING job without a fresh heartbeat genuinely means the worker is gone,
# hung, or the process/container restarted. Configurable via env
# IMPORT_STALE_TIMEOUT_MIN if a given supplier stage legitimately runs longer.
DEFAULT_STALE_TIMEOUT_MIN = 10

RESTART_REASON = "Import interrupted because the backend process/container restarted."
CANCEL_DONE_MSG = "Імпорт скасовано адміністратором."
CANCEL_PENDING_MSG = "Скасування імпорту запитане адміністратором. Робота зупинниться на безпечній точці."

# Human-readable Ukrainian labels for the progress stages the importers emit.
STAGE_LABELS = {
    "initializing": "Ініціалізація імпорту",
    "authenticating": "Авторизація",
    "downloading": "Завантаження каталогу",
    "parsing": "Розбір каталогу",
    "products": "Обробка товарів",
    "content": "Контент-імпорт (характеристики)",
    "finalizing": "Завершення",
    "completed": "Імпорт завершено",
}


def stale_timeout_seconds() -> int:
    return int(os.getenv("IMPORT_STALE_TIMEOUT_MIN", str(DEFAULT_STALE_TIMEOUT_MIN))) * 60


def _stale_where() -> str:
    """SQL predicate that is TRUE when a job the worker STARTED is stale.

    QUEUED is deliberately excluded — ``QUEUED ≠ STUCK``.
    ----------------------------------------------------
    A queued row has ``started_at``, ``heartbeat_at`` and ``last_activity_at``
    all NULL *by definition*.  The importer only writes those columns once the
    job is actually taken (``_run_tracked_import`` and ``importer_service`` set
    ``status='RUNNING'`` plus the three timestamps in a single UPDATE), and
    ``refresh_heartbeat`` is guarded by ``WHERE status='RUNNING'``.  The old
    predicate fell back to ``updated_at`` for rows without a heartbeat, i.e. to
    ``created_at``, so it read as:

        "a job that has not been touched for N minutes is stuck"

    which is exactly wrong for a job that is merely waiting.  The Celery worker
    runs with ``--concurrency=1`` and ``POST /imports/run-all`` creates every
    supplier job up-front, so waiting for tens of minutes is the NORMAL state:
    job #176 (YUGCONTRACT) queued behind #175 (ERC) was rewritten to STALE and
    the admin UI rendered it as «Зависло».

    STUCK therefore requires all three of:

    * ``status = 'RUNNING'``     — the worker took the job;
    * ``started_at IS NOT NULL`` — it really began executing;
    * no heartbeat / last activity for longer than the timeout.

    An old ``QUEUED`` row is never matched, no matter how old it is.
    A QUEUED row whose parent catalog sync has already finished is not
    "waiting": ``cancel_orphaned_queued_jobs`` closes it as CANCELLED.
    That path is separate from this predicate and never writes STALE.
    """
    timeout_min = int(os.getenv("IMPORT_STALE_TIMEOUT_MIN", str(DEFAULT_STALE_TIMEOUT_MIN)))
    return (
        "(status = 'RUNNING' AND started_at IS NOT NULL AND ("
        f" (heartbeat_at IS NOT NULL AND heartbeat_at < NOW() - interval '{timeout_min} minutes')"
        f" OR (heartbeat_at IS NULL AND last_activity_at IS NOT NULL AND last_activity_at < NOW() - interval '{timeout_min} minutes')"
        f" OR (heartbeat_at IS NULL AND last_activity_at IS NULL AND updated_at < NOW() - interval '{timeout_min} minutes')"
        "))"
    )


# A standalone QUEUED job with no live sibling and no parent run is closed
# only after this long.  Waiting behind a fresh RUNNING job (run-all,
# concurrency=1) is not judged by this timeout.
DEFAULT_ORPHAN_QUEUED_TIMEOUT_MIN = 180
# run-all inserts every supplier job in one request.  Their created_at values
# sit within seconds of each other; the window only has to cover that burst.
SIBLING_BATCH_WINDOW_SEC = 600

PARENT_RUN_CLOSED_MSG = (
    "Завдання знято з черги: синхронізація каталогу вже завершена, "
    "це завдання не буде виконане."
)
STANDALONE_ORPHAN_MSG = (
    "Завдання знято з черги: виконавець не взяв його в роботу."
)

# Distinct from any other advisory lock in the project.  The second key is
# the supplier id, so two suppliers never block each other.
SUPPLIER_IMPORT_LOCK_CLASS = 881236


def orphan_queued_timeout_minutes() -> int:
    return int(os.getenv(
        "IMPORT_ORPHAN_QUEUED_TIMEOUT_MIN",
        str(DEFAULT_ORPHAN_QUEUED_TIMEOUT_MIN),
    ))


def _job_ids_in_progress(raw) -> list[int]:
    if not raw:
        return []
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    suppliers = data.get("suppliers") if isinstance(data, dict) else None
    if not isinstance(suppliers, list):
        return []
    ids = []
    for item in suppliers:
        if not isinstance(item, dict) or item.get("job_id") is None:
            continue
        try:
            ids.append(int(item["job_id"]))
        except (TypeError, ValueError):
            continue
    return ids


def _cancel_queued_ids(cur, job_ids: list[int], message: str) -> list[int]:
    if not job_ids:
        return []
    cur.execute(
        "UPDATE import_jobs SET status='CANCELLED', finished_at=NOW(),"
        " updated_at=NOW(), error_details_json=%s"
        " WHERE id = ANY(%s) AND status='QUEUED' AND started_at IS NULL"
        " RETURNING id",
        (json.dumps({"reason": message}, ensure_ascii=False), list(job_ids)),
    )
    cancelled = []
    for row in cur.fetchall():
        cancelled.append(row["id"] if isinstance(row, dict) else row[0])
    return cancelled


def cancel_orphaned_queued_jobs(cur) -> list[int]:
    """Close QUEUED jobs that nothing will start.

    A job listed in a still-RUNNING catalog sync stays queued: with one
    worker it may wait behind another supplier of that same run.  A job
    listed only in a finished, failed, skipped or interrupted run is
    cancelled.  A standalone job is cancelled only when it is older than
    the orphan timeout and no fresh RUNNING job was created in the same
    burst (the run-all queue).
    """
    cur.execute(
        "SELECT id, status, progress_json FROM catalog_sync_runs"
    )
    live_job_ids: set[int] = set()
    terminal_job_ids: set[int] = set()
    for run in cur.fetchall():
        status = run[1] if not isinstance(run, dict) else run["status"]
        raw = run[2] if not isinstance(run, dict) else run["progress_json"]
        ids = _job_ids_in_progress(raw)
        if status == "RUNNING":
            live_job_ids.update(ids)
        else:
            terminal_job_ids.update(ids)

    cur.execute(
        "SELECT id, created_at,"
        " created_at < NOW() - make_interval(mins => %s) AS is_old"
        " FROM import_jobs"
        " WHERE status='QUEUED' AND started_at IS NULL",
        (orphan_queued_timeout_minutes(),),
    )
    queued = cur.fetchall()

    timeout_sec = stale_timeout_seconds()
    cur.execute(
        "SELECT created_at FROM import_jobs"
        " WHERE status='RUNNING' AND started_at IS NOT NULL"
        " AND ("
        " (heartbeat_at IS NOT NULL AND heartbeat_at > NOW() - make_interval(secs => %s))"
        " OR (heartbeat_at IS NULL AND last_activity_at IS NOT NULL"
        "     AND last_activity_at > NOW() - make_interval(secs => %s))"
        " OR (heartbeat_at IS NULL AND last_activity_at IS NULL"
        "     AND updated_at > NOW() - make_interval(secs => %s))"
        " )",
        (timeout_sec, timeout_sec, timeout_sec),
    )
    fresh_created = []
    for row in cur.fetchall():
        fresh_created.append(row[0] if not isinstance(row, dict) else row["created_at"])

    def _aware(ts):
        if ts is None:
            return None
        if getattr(ts, "tzinfo", None) is None:
            from datetime import timezone
            return ts.replace(tzinfo=timezone.utc)
        return ts

    def _field(row, index, name):
        if isinstance(row, dict):
            return row[name]
        return row[index]

    parent_closed = []
    standalone = []
    for row in queued:
        job_id = _field(row, 0, "id")
        created = _aware(_field(row, 1, "created_at"))
        is_old = bool(_field(row, 2, "is_old"))
        if job_id in live_job_ids:
            continue
        if job_id in terminal_job_ids:
            parent_closed.append(job_id)
            continue
        if not is_old:
            continue
        waiting_on_sibling = False
        for sibling_created in fresh_created:
            sibling_created = _aware(sibling_created)
            if sibling_created is None or created is None:
                continue
            if abs((created - sibling_created).total_seconds()) <= SIBLING_BATCH_WINDOW_SEC:
                waiting_on_sibling = True
                break
        if not waiting_on_sibling:
            standalone.append(job_id)

    cancelled = []
    for job_id, message in (
        *[(jid, PARENT_RUN_CLOSED_MSG) for jid in _cancel_queued_ids(
            cur, parent_closed, PARENT_RUN_CLOSED_MSG)],
        *[(jid, STANDALONE_ORPHAN_MSG) for jid in _cancel_queued_ids(
            cur, standalone, STANDALONE_ORPHAN_MSG)],
    ):
        try:
            _append_log(cur.connection, job_id, "INFO", message)
        except Exception:
            pass
        cancelled.append(job_id)
    return cancelled


def cancel_queued_jobs_of_run(run_id: int) -> list[int]:
    """Cancel QUEUED jobs recorded on one catalog sync run.

    Called when that run has just become terminal, including a lost Celery
    chord that was marked INTERRUPTED.  A job the worker already started
    (RUNNING) is left to the existing heartbeat reconciliation.
    """
    conn = psycopg2.connect(DB)
    conn.autocommit = True
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT progress_json FROM catalog_sync_runs WHERE id=%s",
            (run_id,),
        )
        row = cur.fetchone()
        raw = None if not row else (row[0] if not isinstance(row, dict) else row["progress_json"])
        cancelled = _cancel_queued_ids(
            cur, _job_ids_in_progress(raw), PARENT_RUN_CLOSED_MSG,
        )
        cur.close()
        for jid in cancelled:
            try:
                _append_log(conn, jid, "INFO", PARENT_RUN_CLOSED_MSG)
            except Exception:
                pass
        return cancelled
    finally:
        conn.close()


def reconcile_stale_jobs(reason: Optional[str] = None) -> list[int]:
    """Mark dead RUNNING jobs as STALE and close QUEUED jobs nothing will start.

    A QUEUED job that is still in line behind a live run is not a failure
    (see :func:`_stale_where` and :func:`cancel_orphaned_queued_jobs`).

    Returns the ids of jobs marked STALE.  Orphan cancellation is recorded
    on those rows and in import_logs.
    """
    if reason is None:
        timeout_min = int(os.getenv("IMPORT_STALE_TIMEOUT_MIN", str(DEFAULT_STALE_TIMEOUT_MIN)))
        reason = f"Імпорт зависнув: активність (heartbeat) не оновлювалась понад {timeout_min} хвилин."
    conn = psycopg2.connect(DB)
    conn.autocommit = True
    try:
        cur = conn.cursor()
        try:
            cancel_orphaned_queued_jobs(cur)
        except Exception:
            pass
        cur.execute(
            f"UPDATE import_jobs SET status='STALE', finished_at=NOW(), updated_at=NOW(), "
            f"error_details_json=%s WHERE {_stale_where()} RETURNING id",
            (json.dumps({"reason": reason}, ensure_ascii=False),),
        )
        affected = [r[0] for r in cur.fetchall()]
        cur.close()
        for jid in affected:
            try:
                _append_log(conn, jid, "ERROR", reason)
            except Exception:
                pass
        return affected
    finally:
        conn.close()


def try_claim_supplier_import(supplier_id: int, import_type: str,
                              triggered_by_user_id: Optional[int] = None) -> Optional[int]:
    """Insert one QUEUED job for this supplier, or return None if one is active.

    The advisory lock and the existence check share one transaction, so two
    concurrent requests cannot both insert.
    """
    from app.core.db_connect import transaction

    with transaction() as (conn, cur):
        cur.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)",
            (SUPPLIER_IMPORT_LOCK_CLASS, int(supplier_id)),
        )
        cur.execute(
            "SELECT id FROM import_jobs"
            " WHERE supplier_id=%s AND status IN ('QUEUED','RUNNING')"
            " LIMIT 1 FOR UPDATE",
            (supplier_id,),
        )
        if cur.fetchone():
            return None
        cur.execute(
            "INSERT INTO import_jobs (supplier_id, import_type, status,"
            " triggered_by_user_id, created_at, updated_at)"
            " VALUES (%s, %s, 'QUEUED', %s, NOW(), NOW()) RETURNING id",
            (supplier_id, import_type, triggered_by_user_id),
        )
        return cur.fetchone()["id"]


def refresh_heartbeat(job_id: int) -> None:
    """Touch heartbeat_at for a RUNNING job (called periodically)."""
    conn = psycopg2.connect(DB)
    conn.autocommit = True
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE import_jobs SET heartbeat_at=NOW(), updated_at=NOW()"
            " WHERE id=%s AND status='RUNNING'",
            (job_id,),
        )
        cur.close()
    finally:
        conn.close()


def is_cancelled(job_id: int) -> bool:
    """True if the job should stop cooperatively (CANCELLED or requested)."""
    conn = psycopg2.connect(DB)
    conn.autocommit = True
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT status, cancel_requested FROM import_jobs WHERE id=%s",
            (job_id,),
        )
        row = cur.fetchone()
        cur.close()
        if not row:
            return True
        status, cancel_requested = row
        return status == "CANCELLED" or bool(cancel_requested)
    finally:
        conn.close()


def request_cancellation(job_id: int) -> dict:
    """Request cancellation of a running job.

    - If the job has no live heartbeat (worker gone/hung), transition it
      immediately to CANCELLED.
    - Otherwise set cancel_requested and let the worker stop at a safe point.
    """
    conn = psycopg2.connect(DB)
    conn.autocommit = True
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT status, heartbeat_at FROM import_jobs WHERE id=%s",
            (job_id,),
        )
        row = cur.fetchone()
        if not row:
            return {"error": "Імпорт не знайдено"}
        status = row[0]
        if status not in ("QUEUED", "RUNNING", "STALE"):
            return {"error": "Активний імпорт можна скасувати лише у статусі QUEUED/RUNNING/STALE."}

        heartbeat_at = row[1]
        worker_alive = status != "STALE" and heartbeat_at is not None and _is_fresh(heartbeat_at)

        if worker_alive:
            cur.execute(
                "UPDATE import_jobs SET cancel_requested=TRUE, updated_at=NOW()"
                " WHERE id=%s AND status='RUNNING'",
                (job_id,),
            )
            try:
                _append_log(conn, job_id, "INFO", CANCEL_PENDING_MSG)
            except Exception:
                pass
            return {
                "status": status,
                "cancelled_done": False,
                "detail": "Скасування запитано. Робота зупиниться на безпечній точці.",
            }

        # No live worker — transition immediately (this also covers STALE).
        cur.execute(
            "UPDATE import_jobs SET status='CANCELLED', finished_at=NOW(), updated_at=NOW(), "
            "cancel_requested=TRUE, error_details_json=%s WHERE id=%s",
            (json.dumps({"reason": CANCEL_DONE_MSG}, ensure_ascii=False), job_id),
        )
        try:
            _append_log(conn, job_id, "INFO", CANCEL_DONE_MSG)
        except Exception:
            pass
        return {
            "status": "CANCELLED",
            "cancelled_done": True,
            "detail": "Імпорт перервано адміністратором.",
        }
    finally:
        conn.close()


def _is_fresh(ts) -> bool:
    from datetime import datetime, timedelta, timezone

    if not ts:
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - ts) < timedelta(seconds=stale_timeout_seconds())


def _append_log(conn, job_id: int, level: str, message: str) -> None:
    cur = conn.cursor()
    try:
        cur.execute(
            "INSERT INTO import_logs (job_id, level, message, created_at, updated_at)"
            " VALUES (%s, %s, %s, NOW(), NOW())",
            (job_id, level, message),
        )
    finally:
        cur.close()