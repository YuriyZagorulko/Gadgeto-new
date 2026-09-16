"""Regression tests: orphaned (stale) export runs must not look alive.

Root cause covered here
-----------------------
A manual Rozetka export runs as a thread INSIDE the backend process
(``run_in_executor`` in ``api/admin/export.py``).  When that container is
recreated/restarted mid-run (e.g. ``docker compose up -d --build backend``),
the thread dies, the DB session is closed and the ``sync_runs`` row is left in
``RUNNING`` with a frozen ``heartbeat_at`` forever:

* the polling UI never sees a terminal ``ui_status`` and polls endlessly;
* "Скасувати" only set ``cancel_requested`` because ``worker_alive`` was
  ``heartbeat_at IS NOT NULL`` (no freshness check) — a no-op for a dead worker.

These tests pin the fixes:

1. status / history reads reconcile orphaned runs (→ PARTIAL) before reading;
2. cancel transitions an orphaned run to CANCELLED immediately, and still asks
   a LIVE worker to stop gracefully;
3. the liveness decision is made by PostgreSQL (fresh heartbeat), never by
   mere heartbeat presence.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from starlette.testclient import TestClient

from app.api.admin.deps import require_admin
from app.channels.export_run import (
    HEARTBEAT_FRESH_SQL,
    STALE_RUN_MINUTES,
    reconcile_stale_runs_and_commit,
)
from app.main import app

RUN_ID = 61
STALE_HEARTBEAT = datetime(2026, 9, 16, 9, 35, 41)          # 38 min before start
FRESH_HEARTBEAT = datetime.now() - timedelta(seconds=5)


# ── fake DB ────────────────────────────────────────────────────────────────

def _run_row(status="RUNNING", heartbeat_at=STALE_HEARTBEAT):
    return {
        "id": RUN_ID, "channel_id": 1, "run_type": "EXPORT", "status": status,
        "started_at": datetime(2026, 9, 16, 9, 32, 15),
        "finished_at": None, "heartbeat_at": heartbeat_at,
        "total_count": 16373, "processed_count": 482,
        "created_count": 0, "updated_count": 13, "failed_count": 3,
        "skipped_count": 466, "current_stage": "482/16373: без змін DCL-707148",
        "cancel_requested": False, "triggered_by_user_id": 1,
        "progress_json": '{"total": 16373, "processed": 482, "results": [],'
                         ' "logs": []}',
        "created_at": datetime(2026, 9, 16, 9, 32, 15),
        "updated_at": datetime(2026, 9, 16, 9, 35, 41),
    }


class FakeCursor:
    """Cursor for the history/status/cancel endpoint SQL shapes.

    ``stale`` drives the DB-side effect of ``reconcile_stale_runs``: when True
    the simulated UPDATE flips the run to PARTIAL, otherwise the row stays as
    it is (a live worker keeps heartbeating).
    """

    def __init__(self, run=None, stale=True, history_rows=None):
        self.run = dict(run if run is not None else _run_row())
        self.stale = stale
        self.history_rows = history_rows or []
        self.queries = []
        self._pending = []

    def execute(self, sql, params=()):
        low = " ".join(str(sql).lower().split())
        self.queries.append((low, params))
        self._pending = []

        if "from channels" in low and "where code" in low:
            code = params[-1] if params else None
            self._pending = ([{"id": 1, "code": code, "name": "Rozetka"}]
                             if code == "rozetka" else [])
        elif low.startswith("update sync_runs") and "status='partial'" in low:
            # reconcile_stale_runs()
            if self.stale and self.run.get("status") in ("QUEUED", "RUNNING"):
                self.run["status"] = "PARTIAL"
                self.run["finished_at"] = datetime.now()
            self._pending = [{"id": self.run.get("id")}]
        elif "as heartbeat_fresh" in low:
            # cancel endpoint liveness probe
            row = dict(self.run)
            row["heartbeat_fresh"] = (
                self.run.get("status") == "RUNNING" and not self.stale)
            self._pending = [row]
        elif low.startswith("select * from sync_runs where id="):
            self._pending = [dict(self.run)] if self.run else []
        elif low.startswith("update sync_runs"):
            if "status='cancelled'" in low:
                self.run["status"] = "CANCELLED"
            self.run["cancel_requested"] = True
        elif low.startswith("select count"):
            self._pending = [{"c": len(self.history_rows)}]
        elif "from sync_runs sr" in low:
            self._pending = list(self.history_rows)

    def fetchone(self):
        return self._pending[0] if self._pending else None

    def fetchall(self):
        return list(self._pending)

    def close(self):
        pass


class FakeConn:
    autocommit = True

    def __init__(self, cur):
        self.cur = cur
        self.commits = 0
        self.rollbacks = 0

    def cursor(self, cursor_factory=None):
        return self.cur

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        pass


@pytest.fixture
def client():
    app.dependency_overrides[require_admin] = lambda: {
        "id": 1, "email": "admin@test.com", "role": "admin"}
    with TestClient(app) as tc:
        yield tc
    app.dependency_overrides.clear()


def _executed(cur):
    return [sql for sql, _ in cur.queries]


def _has(sql_list, *fragments):
    return any(all(f in sql for f in fragments) for sql in sql_list)

# ── status endpoint ────────────────────────────────────────────────────────

def test_status_read_reconciles_orphaned_run(client):
    """An orphaned RUNNING run must read back as terminal, not as running."""
    cur = FakeCursor(run=_run_row(status="RUNNING"), stale=True)
    conn = FakeConn(cur)
    with patch("app.api.admin.export.admin_cursor", return_value=(conn, cur)):
        res = client.get(
            f"/api/v1/admin/export/channels/rozetka/export/status/{RUN_ID}")

    assert res.status_code == 200
    body = res.json()
    sqls = _executed(cur)

    assert _has(sqls, "update sync_runs", "status='partial'"), \
        "stale-run reconciliation must run on status reads"
    assert body["ui_status"] == "completed_with_errors", \
        "an orphaned run must stop reporting 'running' to the polling UI"

    # reconcile is executed BEFORE the run is read
    idx_reconcile = next(i for i, s in enumerate(sqls) if "status='partial'" in s)
    idx_read = next(i for i, s in enumerate(sqls)
                   if s.startswith("select * from sync_runs"))
    assert idx_reconcile < idx_read


def test_status_read_keeps_live_run_running(client):
    """A genuinely live run (fresh heartbeat) is not reconciled."""
    cur = FakeCursor(
        run=_run_row(status="RUNNING", heartbeat_at=FRESH_HEARTBEAT),
        stale=False)
    conn = FakeConn(cur)
    with patch("app.api.admin.export.admin_cursor", return_value=(conn, cur)):
        res = client.get(
            f"/api/v1/admin/export/channels/rozetka/export/status/{RUN_ID}")

    assert res.status_code == 200
    assert res.json()["ui_status"] == "running"


# ── history list ───────────────────────────────────────────────────────────

def test_history_list_reconciles_orphaned_run(client):
    """The history list must not show a phantom RUNNING run after a restart."""
    row = _run_row(status="RUNNING")
    cur = FakeCursor(run=dict(row), stale=True, history_rows=[dict(row)])
    conn = FakeConn(cur)
    with patch("app.api.admin.export_history.admin_cursor",
               return_value=(conn, cur)):
        res = client.get("/api/v1/admin/export/channels/rozetka/history")

    assert res.status_code == 200
    sqls = _executed(cur)
    assert _has(sqls, "update sync_runs", "status='partial'")
    idx_reconcile = next(i for i, s in enumerate(sqls) if "status='partial'" in s)
    idx_count = next(i for i, s in enumerate(sqls) if s.startswith("select count"))
    assert idx_reconcile < idx_count
# ── cancel endpoint ───────────────────────────────────────────────────────

def _cancel(client, cur):
    conn = FakeConn(cur)
    with patch("app.api.admin.export_history.admin_cursor",
               return_value=(conn, cur)):
        return client.post(
            f"/api/v1/admin/export/channels/rozetka/export/{RUN_ID}/cancel")


def test_cancel_probes_db_side_heartbeat_freshness(client):
    """Liveness must be decided by a FRESH heartbeat, in PostgreSQL.

    The app process and PostgreSQL may run in different timezones (the
    backend container is UTC, the DB is host-local), so a Python-side
    datetime comparison would silently treat every run as alive.
    """
    cur = FakeCursor(run=_run_row(status="RUNNING"), stale=True)
    _cancel(client, cur)

    select = next(s for s, _ in cur.queries if "as heartbeat_fresh" in s)
    assert "now() - interval" in select
    assert f"interval '{STALE_RUN_MINUTES} minutes'" in select
    assert HEARTBEAT_FRESH_SQL.strip("()").lower() in select


def test_cancel_orphaned_run_cancels_immediately(client):
    """Stale heartbeat + RUNNING → CANCELLED now (no dead-worker no-op)."""
    cur = FakeCursor(run=_run_row(status="RUNNING"), stale=True)
    res = _cancel(client, cur)

    assert res.status_code == 200
    assert res.json()["cancelled_done"] is True
    sqls = _executed(cur)
    assert _has(sqls, "update sync_runs", "status='cancelled'"), \
        "an orphaned run must transition immediately"
    assert cur.run["status"] == "CANCELLED"


def test_cancel_live_run_requests_cancellation_only(client):
    """Fresh heartbeat → graceful cancel request, worker stays in control."""
    cur = FakeCursor(
        run=_run_row(status="RUNNING", heartbeat_at=FRESH_HEARTBEAT),
        stale=False)
    res = _cancel(client, cur)

    assert res.status_code == 200
    assert res.json()["cancelled_done"] is False
    sqls = _executed(cur)
    assert not _has(sqls, "status='cancelled'")
    assert _has(sqls, "update sync_runs", "cancel_requested=true")


def test_cancel_queued_run_cancels_immediately(client):
    """QUEUED runs keep their existing immediate-cancel behaviour."""
    cur = FakeCursor(
        run=_run_row(status="QUEUED", heartbeat_at=FRESH_HEARTBEAT),
        stale=False)
    res = _cancel(client, cur)

    assert res.status_code == 200
    assert res.json()["cancelled_done"] is True


def test_cancel_terminal_run_is_rejected(client):
    """Terminal runs still return 409."""
    cur = FakeCursor(run=_run_row(status="PARTIAL"), stale=False)
    assert _cancel(client, cur).status_code == 409


# ─ reconcile helper ───────────────────────────────────────────────────────

def test_reconcile_helper_commits_when_transaction_not_autocommit():
    conn = MagicMock()
    conn.autocommit = False
    cur = MagicMock()
    cur.fetchall.return_value = [{"id": 1}, {"id": 2}]
    with patch("app.channels.export_run.reconcile_stale_runs", return_value=2):
        assert reconcile_stale_runs_and_commit(conn, cur) == 2
    conn.commit.assert_called_once()


def test_reconcile_helper_skips_commit_on_autocommit_connection():
    conn = MagicMock()
    conn.autocommit = True
    cur = MagicMock()
    cur.fetchall.return_value = []
    with patch("app.channels.export_run.reconcile_stale_runs", return_value=0):
        assert reconcile_stale_runs_and_commit(conn, cur) == 0
    conn.commit.assert_not_called()


def test_reconcile_helper_never_raises_on_db_failure():
    """Read endpoints must stay available even if cleanup fails."""
    conn = MagicMock()
    conn.autocommit = False
    cur = MagicMock()
    with patch("app.channels.export_run.reconcile_stale_runs",
               side_effect=RuntimeError("db down")):
        assert reconcile_stale_runs_and_commit(conn, cur) == 0
    conn.rollback.assert_called_once()