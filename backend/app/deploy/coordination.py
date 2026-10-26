"""Durable deployment phase coordination (PostgreSQL singleton row).

Phases:
  idle              — normal operation; new pipelines allowed.
  release_pending   — release armed; new pipelines blocked; wait for idle.
  migrating         — alembic running; new pipelines blocked.
  failed            — migrate/release failed; operator must reset to idle.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

import psycopg2
import psycopg2.extras
from psycopg2.errors import UndefinedTable

from app.core.db_connect import DB

logger = logging.getLogger("deploy.coordination")

PHASE_IDLE = "idle"
PHASE_RELEASE_PENDING = "release_pending"
PHASE_MIGRATING = "migrating"
PHASE_FAILED = "failed"

BLOCKING_PHASES = frozenset({PHASE_RELEASE_PENDING, PHASE_MIGRATING})

_REAL_DICT = psycopg2.extras.RealDictCursor

# SQL to bootstrap the deployment_control table when it does not yet exist
# (before migration 064 has run).  Mirrors the schema from
# migrations/versions/064_deployment_pipeline_safety.py.
_BOOTSTRAP_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS deployment_control (
    id          INTEGER NOT NULL,
    phase       VARCHAR(32) NOT NULL DEFAULT 'idle',
    release_token VARCHAR(64),
    reason      TEXT,
    blocked_since TIMESTAMP,
    updated_at  TIMESTAMP NOT NULL DEFAULT NOW(),
    PRIMARY KEY (id),
    CONSTRAINT deployment_control_singleton CHECK (id = 1)
)
"""
_BOOTSTRAP_ROW_SQL = """
INSERT INTO deployment_control (id, phase) VALUES (1, 'idle')
ON CONFLICT (id) DO NOTHING
"""


def _conn():
    return psycopg2.connect(DB)


def _bootstrap_table(conn) -> None:
    """Create the deployment_control table and idle row if they don't exist."""
    cur = conn.cursor()
    cur.execute(_BOOTSTRAP_TABLE_SQL)
    cur.execute(_BOOTSTRAP_ROW_SQL)
    conn.commit()


def get_deploy_state() -> dict:
    conn = _conn()
    try:
        cur = conn.cursor(cursor_factory=_REAL_DICT)
        try:
            cur.execute("SELECT * FROM deployment_control WHERE id = 1")
        except UndefinedTable:
            conn.rollback()
            return {"phase": PHASE_IDLE, "release_token": None, "reason": None}
        row = cur.fetchone()
        if not row:
            return {"phase": PHASE_IDLE, "release_token": None, "reason": None}
        return dict(row)
    finally:
        conn.close()


def new_release_token() -> str:
    return uuid.uuid4().hex


def arm_release(release_token: str, reason: Optional[str] = None) -> tuple[bool, str]:
    """Arm a release: idle → release_pending. Idempotent for same token.

    If the ``deployment_control`` table does not yet exist (first deploy before
    migration 064), it is bootstrapped automatically so the release gate can
    proceed.  Migration 064 must use ``IF NOT EXISTS`` to stay idempotent.
    """
    conn = _conn()
    try:
        conn.autocommit = False
        cur = conn.cursor(cursor_factory=_REAL_DICT)
        try:
            cur.execute(
                "SELECT phase, release_token FROM deployment_control WHERE id = 1 FOR UPDATE"
            )
        except UndefinedTable:
            conn.rollback()
            conn.autocommit = True
            _bootstrap_table(conn)
            conn.autocommit = False
            cur = conn.cursor(cursor_factory=_REAL_DICT)
            cur.execute(
                "SELECT phase, release_token FROM deployment_control WHERE id = 1 FOR UPDATE"
            )
        row = cur.fetchone()
        if not row:
            conn.rollback()
            return False, "deployment_control row missing"
        phase = row["phase"]
        existing = row["release_token"]
        if phase == PHASE_IDLE:
            cur.execute(
                "UPDATE deployment_control SET phase = %s, release_token = %s,"
                " reason = %s, blocked_since = NOW(), updated_at = NOW() WHERE id = 1",
                (PHASE_RELEASE_PENDING, release_token, reason),
            )
            conn.commit()
            return True, "armed"
        if phase == PHASE_RELEASE_PENDING and existing == release_token:
            conn.commit()
            return True, "already_armed"
        if phase == PHASE_MIGRATING and existing == release_token:
            conn.commit()
            return True, "migrating"
        conn.rollback()
        return False, f"blocked: phase={phase} token={existing}"
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def enter_migrating(release_token: str) -> tuple[bool, str]:
    conn = _conn()
    try:
        conn.autocommit = False
        cur = conn.cursor(cursor_factory=_REAL_DICT)
        cur.execute("SELECT phase, release_token FROM deployment_control WHERE id = 1 FOR UPDATE")
        row = cur.fetchone()
        if not row:
            conn.rollback()
            return False, "missing deployment_control"
        if row["phase"] not in (PHASE_RELEASE_PENDING, PHASE_MIGRATING):
            conn.rollback()
            return False, f"invalid phase {row['phase']}"
        if row["release_token"] and row["release_token"] != release_token:
            conn.rollback()
            return False, "release token mismatch"
        cur.execute(
            "UPDATE deployment_control SET phase = %s, updated_at = NOW() WHERE id = 1",
            (PHASE_MIGRATING,),
        )
        conn.commit()
        return True, "migrating"
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def complete_release() -> None:
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE deployment_control SET phase = %s, release_token = NULL,"
            " reason = NULL, blocked_since = NULL, updated_at = NOW() WHERE id = 1",
            (PHASE_IDLE,),
        )
        conn.commit()
    finally:
        conn.close()


def fail_release(reason: str) -> None:
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE deployment_control SET phase = %s, reason = %s, updated_at = NOW()"
            " WHERE id = 1",
            (PHASE_FAILED, reason),
        )
        conn.commit()
    finally:
        conn.close()


def reset_failed_to_idle(operator_note: str = "") -> tuple[bool, str]:
    conn = _conn()
    try:
        conn.autocommit = False
        cur = conn.cursor(cursor_factory=_REAL_DICT)
        cur.execute("SELECT phase FROM deployment_control WHERE id = 1 FOR UPDATE")
        row = cur.fetchone()
        if not row or row["phase"] != PHASE_FAILED:
            conn.rollback()
            return False, "not in failed phase"
        cur.execute(
            "UPDATE deployment_control SET phase = %s, release_token = NULL,"
            " reason = %s, blocked_since = NULL, updated_at = NOW() WHERE id = 1",
            (PHASE_IDLE, operator_note or "operator reset"),
        )
        conn.commit()
        return True, "idle"
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def deployment_allows_new_pipeline() -> tuple[bool, str]:
    state = get_deploy_state()
    phase = state.get("phase") or PHASE_IDLE
    if phase in BLOCKING_PHASES:
        return False, f"deployment phase {phase}"
    if phase == PHASE_FAILED:
        return False, "deployment phase failed — operator reset required"
    return True, "ok"


def is_protected_pipeline_active() -> bool:
    """True when a catalog sync pipeline is in progress (DB source of truth).

    Any row in ``catalog_sync_runs`` with status ``RUNNING`` blocks migration,
    regardless of ``heartbeat_at`` freshness.  A stale heartbeat is *not*
    treated as proof the pipeline finished — use ``reconcile_stale_running_runs``
    only from explicit operator/recovery paths (worker shutdown, admin), not
    from the release-gate migrate path.
    """
    from app.tasks import state as task_state

    run = task_state.get_running_catalog_run()
    if run:
        return True
    return False


def wait_for_protected_pipeline_idle(timeout_sec: int, poll_sec: int) -> tuple[bool, str]:
    """Poll until no RUNNING catalog-sync pipeline or deadline exceeded."""
    import time

    deadline = time.time() + max(1, int(timeout_sec))
    poll = max(1, int(poll_sec))
    while time.time() < deadline:
        if not is_protected_pipeline_active():
            return True, "idle"
        time.sleep(poll)
    return False, f"timeout after {timeout_sec}s waiting for pipeline idle"


def abort_release(reason: str) -> None:
    """Return deployment gate to idle after a non-fatal deploy abort.

    Used when migration never started or was blocked (pipeline wait, gate
    mismatch) so operators can retry without ``reset-failed-gate``.
    """
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE deployment_control SET phase = %s, release_token = NULL,"
            " reason = %s, blocked_since = NULL, updated_at = NOW() WHERE id = 1",
            (PHASE_IDLE, reason),
        )
        conn.commit()
    finally:
        conn.close()
