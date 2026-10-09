"""Protected full-update pipeline guards (DB claims + deploy phase)."""
from __future__ import annotations

import json
import logging
import uuid
from typing import Optional

import psycopg2
import psycopg2.extras

from app.core.db_connect import DB
from app.deploy.coordination import deployment_allows_new_pipeline
from app.tasks import state

logger = logging.getLogger("deploy.pipeline_guard")

_REAL_DICT = psycopg2.extras.RealDictCursor

STAGE_IMPORT = "import"
STAGE_EXPORT = "export"
STAGE_DONE = "done"


def try_claim_catalog_sync_run(
    trigger: str,
    triggered_by_user_id: Optional[int],
    lock_token: str,
) -> tuple[Optional[int], str]:
    """Atomically create a RUNNING catalog sync run or return skip reason.

    Returns (run_id, status) where status is 'claimed' | 'skipped' | 'blocked'.
    """
    allowed, why = deployment_allows_new_pipeline()
    if not allowed:
        return None, f"blocked:{why}"

    owner = uuid.uuid4().hex
    conn = psycopg2.connect(DB)
    try:
        conn.autocommit = False
        cur = conn.cursor(cursor_factory=_REAL_DICT)
        cur.execute(
            "SELECT id FROM catalog_sync_runs WHERE status = 'RUNNING' LIMIT 1 FOR UPDATE"
        )
        if cur.fetchone():
            conn.rollback()
            return None, "skipped:running"

        cur.execute(
            "INSERT INTO catalog_sync_runs"
            " (status, trigger, triggered_by_user_id, started_at, heartbeat_at,"
            "  lock_token, owner_token, pipeline_stage, created_at, updated_at)"
            " VALUES ('RUNNING', %s, %s, NOW(), NOW(), %s, %s, %s, NOW(), NOW())"
            " RETURNING id",
            (trigger, triggered_by_user_id, lock_token, owner, STAGE_IMPORT),
        )
        run_id = cur.fetchone()["id"]
        conn.commit()
        return run_id, "claimed"
    except psycopg2.errors.UniqueViolation:
        conn.rollback()
        return None, "skipped:unique"
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def set_pipeline_stage(run_id: int, stage: str) -> None:
    conn = psycopg2.connect(DB)
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE catalog_sync_runs SET pipeline_stage = %s, updated_at = NOW()"
            " WHERE id = %s AND status = 'RUNNING'",
            (stage, run_id),
        )
        conn.commit()
    finally:
        conn.close()


def assert_pipeline_run_active(run_id: int) -> tuple[bool, str]:
    """Tasks must verify the parent pipeline is still active before writes.

    During ``release_pending`` an existing RUNNING pipeline may continue (drain).
    During ``migrating`` / ``failed`` in-flight work must stop (schema/release).
    """
    if not run_id:
        return True, "no-run"
    run = state.load_catalog_run(run_id)
    if not run:
        return False, "run missing"
    if run["status"] != state.RUN_RUNNING:
        return False, f"run status {run['status']}"

    from app.deploy.coordination import PHASE_FAILED, PHASE_MIGRATING, get_deploy_state

    phase = (get_deploy_state().get("phase") or "idle")
    if phase == PHASE_MIGRATING:
        return False, "deployment migrating"
    if phase == PHASE_FAILED:
        return False, "deployment gate failed"
    return True, "ok"


def claim_import_job_for_task(job_id: int, celery_task_id: str) -> str:
    """Claim import job execution. Returns claim, already_done, or lost."""
    conn = psycopg2.connect(DB)
    try:
        conn.autocommit = False
        cur = conn.cursor(cursor_factory=_REAL_DICT)
        cur.execute(
            "SELECT id, status, celery_task_id FROM import_jobs WHERE id = %s FOR UPDATE",
            (job_id,),
        )
        row = cur.fetchone()
        if not row:
            conn.rollback()
            return "missing"
        status = row["status"]
        existing = row["celery_task_id"]
        if status == "SUCCEEDED":
            conn.rollback()
            return "already_done"
        if status in ("FAILED", "CANCELLED", "STALE"):
            conn.rollback()
            return "terminal"
        if existing and existing != celery_task_id:
            conn.rollback()
            return "lost"
        cur.execute(
            "UPDATE import_jobs SET celery_task_id = %s, updated_at = NOW()"
            " WHERE id = %s",
            (celery_task_id, job_id),
        )
        conn.commit()
        return "claimed"
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
