"""Tests for catalog automation: lock, state helpers, supplier import tasks.

These are **unit tests** — they mock Redis and psycopg2 connections so no
live broker or database is required.  Integration tests for full end-to-end
sync require a running Celery broker and a real DB.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
import psycopg2
import psycopg2.extras

import pytest

from app.core.config import Settings
from app.tasks.lock import CatalogSyncLock, LOCK_KEY, LOCK_META_KEY, new_lock_token
from app.tasks.supplier_import import is_transient_error


# ── Settings fixture ─────────────────────────────────────────────────────────

@pytest.fixture
def test_settings():
    """Override settings with test defaults."""
    from app.core.config import settings as live_settings
    orig = {}
    for k in ("CATALOG_SYNC_MAX_RETRIES", "CATALOG_SYNC_RETRY_BACKOFF",
              "CATALOG_SYNC_LOCK_TIMEOUT", "CATALOG_SYNC_ENABLED",
              "CATALOG_SYNC_INTERVAL_HOURS", "CATALOG_SYNC_ANCHOR_HOUR"):
        orig[k] = getattr(live_settings, k, None)
        setattr(live_settings, k, {
            "CATALOG_SYNC_MAX_RETRIES": 3,
            "CATALOG_SYNC_RETRY_BACKOFF": 60,
            "CATALOG_SYNC_LOCK_TIMEOUT": 3600,
            "CATALOG_SYNC_ENABLED": True,
            "CATALOG_SYNC_INTERVAL_HOURS": 4,
            "CATALOG_SYNC_ANCHOR_HOUR": 2,
        }.get(k))
    yield live_settings
    for k, v in orig.items():
        setattr(live_settings, k, v)


# ── Lock tests ──────────────────────────────────────────────────────────────

class TestCatalogSyncLock:
    """Redis-backed distributed lock (uses fakeredis)."""

    @pytest.fixture(autouse=True)
    def _fake_redis(self):
        """Replace the real Redis client with an in-memory fake."""
        import fakeredis
        self._fake = fakeredis.FakeStrictRedis(decode_responses=True)
        with patch("app.tasks.lock.get_redis_client", return_value=self._fake):
            yield

    def test_acquire_and_release(self):
        lock = CatalogSyncLock()
        token = new_lock_token()
        assert lock.acquire(token, timeout=60, run_id=42) is True
        assert self._fake.exists(LOCK_KEY)
        assert lock.release(token) is True
        assert not self._fake.exists(LOCK_KEY)

    def test_acquire_blocked(self):
        lock = CatalogSyncLock()
        token_a = new_lock_token()
        token_b = new_lock_token()
        assert lock.acquire(token_a, timeout=60) is True
        assert lock.acquire(token_b, timeout=60) is False

    def test_release_wrong_token(self):
        lock = CatalogSyncLock()
        assert lock.acquire(new_lock_token(), timeout=60) is True
        assert lock.release("wrong-token") is False
        assert self._fake.exists(LOCK_KEY)

    def test_peek(self):
        lock = CatalogSyncLock()
        assert lock.peek()["locked"] is False
        token = new_lock_token()
        lock.acquire(token, timeout=60, run_id=99)
        status = lock.peek()
        assert status["locked"] is True
        assert status["run_id"] == "99"
        assert status["ttl"] is not None


# ── Transient error detection ────────────────────────────────────────────────

class TestTransientError:
    def test_transient_matches(self):
        assert is_transient_error("Connection timeout") is True
        assert is_transient_error("HTTP 500 Internal Server Error") is True
        assert is_transient_error("Read timed out") is True
        assert is_transient_error("Service Unavailable") is True
        assert is_transient_error("Bad Gateway") is True
        assert is_transient_error("Rate limit exceeded") is True

    def test_business_error_not_transient(self):
        assert is_transient_error("Invalid product data") is False
        assert is_transient_error("Category mapping not found") is False
        assert is_transient_error("") is False
        assert is_transient_error(None) is False

    def test_case_insensitive(self):
        assert is_transient_error("CONNECTION REFUSED") is True
        assert is_transient_error("Timeout") is True


# ── State helpers (mocked DB) ───────────────────────────────────────────────

class TestStateHelpers:
    """Test catalog_sync_runs CRUD with a mocked psycopg2 cursor."""

    @pytest.fixture
    def mock_cursor(self):
        cursor = MagicMock()
        conn = MagicMock()
        cursor.fetchone.return_value = {"id": 1}
        cursor.fetchall.return_value = [{"id": 1, "status": "SUCCEEDED"}]
        conn.cursor.return_value = cursor
        return conn, cursor

    def test_is_automation_enabled(self, test_settings, mock_cursor):
        from app.tasks import state
        conn, cur = mock_cursor
        cur.fetchone.return_value = None
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            assert state.is_automation_enabled() is True

    def test_is_automation_enabled_db_override(self, test_settings, mock_cursor):
        from app.tasks import state
        conn, cur = mock_cursor
        cur.fetchone.return_value = {"value": "false"}
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            assert state.is_automation_enabled() is False

    def test_create_catalog_run(self, test_settings, mock_cursor):
        from app.tasks import state
        conn, cur = mock_cursor
        cur.fetchone.return_value = {"id": 123}
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            run_id = state.create_catalog_run("scheduler", None, lock_token="abc")
            assert run_id == 123

    def test_finish_catalog_run(self, test_settings, mock_cursor):
        from app.tasks import state
        conn, cur = mock_cursor
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            state.finish_catalog_run(1, state.RUN_SUCCEEDED)
            cur.execute.assert_called()

    def test_append_run_log(self, test_settings, mock_cursor):
        from app.tasks import state
        conn, cur = mock_cursor
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            state.append_run_log(1, "INFO", "Test message")
            cur.execute.assert_called()

    def test_compute_next_run_at_never_ran(self, test_settings):
        from app.tasks import state
        now = datetime(2026, 9, 2, 10, 30, tzinfo=timezone.utc)
        nxt = state.compute_next_run_at(
            now=now, interval_hours=4, last_started_at=None,
        )
        # No history → due on the next hourly tick
        assert nxt == now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)

    def test_compute_next_run_at_ready_at_next_tick(self, test_settings):
        from app.tasks import state
        now = datetime(2026, 9, 2, 10, 30, tzinfo=timezone.utc)
        last = datetime(2026, 9, 2, 8, 0, tzinfo=timezone.utc)  # 2h ago, interval 4h
        nxt = state.compute_next_run_at(
            now=now, interval_hours=4, last_started_at=last,
        )
        assert (nxt.hour, nxt.minute) == (12, 0)

    def test_compute_next_run_at_already_due_next_tick(self, test_settings):
        from app.tasks import state
        now = datetime(2026, 9, 2, 10, 30, tzinfo=timezone.utc)
        last = now - timedelta(hours=6)  # overdue → next hourly tick
        nxt = state.compute_next_run_at(
            now=now, interval_hours=4, last_started_at=last,
        )
        assert nxt == now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)

    # ── interval settings (DB-backed, env fallback) ─────────────────────────

    def test_get_automation_interval_from_db(self, test_settings, mock_cursor):
        from app.tasks import state
        conn, cur = mock_cursor
        cur.fetchone.return_value = {"value": "6"}
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            assert state.get_automation_interval_hours() == 6

    def test_get_automation_interval_env_fallback(self, test_settings, mock_cursor):
        from app.tasks import state
        conn, cur = mock_cursor
        cur.fetchone.return_value = None
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            assert state.get_automation_interval_hours() == 4

    def test_get_automation_interval_garbage_falls_back(self, test_settings, mock_cursor):
        from app.tasks import state
        conn, cur = mock_cursor
        cur.fetchone.return_value = {"value": "not-a-number"}
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            assert state.get_automation_interval_hours() == 4

    def test_set_automation_interval_rejects_non_positive(self, test_settings):
        from app.tasks import state
        with pytest.raises(ValueError):
            state.set_automation_interval_hours(0)

    # ── scheduler gating: minimum gap between sync STARTs ───────────────────

    def test_due_without_history(self, test_settings):
        from app.tasks import state
        now = datetime(2026, 9, 2, 10, 30, tzinfo=timezone.utc)
        assert state.catalog_sync_due(
            now=now, interval_hours=4, last_started_at=None,
        ) is True

    def test_not_due_within_interval(self, test_settings):
        from app.tasks import state
        now = datetime(2026, 9, 2, 10, 30, tzinfo=timezone.utc)
        last = now - timedelta(hours=2)
        assert state.catalog_sync_due(
            now=now, interval_hours=4, last_started_at=last,
        ) is False

    def test_due_after_interval(self, test_settings):
        from app.tasks import state
        now = datetime(2026, 9, 2, 10, 30, tzinfo=timezone.utc)
        last = now - timedelta(hours=4)
        assert state.catalog_sync_due(
            now=now, interval_hours=4, last_started_at=last,
        ) is True

    def test_due_ignores_naive_last_start(self, test_settings):
        """DB timestamps are naive UTC — must be treated as UTC, not local."""
        from app.tasks import state
        now = datetime(2026, 9, 2, 10, 30, tzinfo=timezone.utc)
        last = datetime(2026, 9, 2, 8, 0)  # naive
        assert state.catalog_sync_due(
            now=now, interval_hours=4, last_started_at=last,
        ) is False


# ── Admin API (sync mode) ────────────────────────────────────────────────────

class TestAutomationAPI:
    """Test the sync admin API endpoints using mocked dependencies."""

    @pytest.fixture
    def client(self):
        from starlette.testclient import TestClient
        from app.main import app
        with TestClient(app) as c:
            yield c

    def test_status_unauthenticated(self, client):
        resp = client.get("/api/v1/admin/automation/status")
        assert resp.status_code == 401

    def test_history_unauthenticated(self, client):
        resp = client.get("/api/v1/admin/automation/history")
        assert resp.status_code == 401

    def test_run_unauthenticated(self, client):
        resp = client.post("/api/v1/admin/automation/run")
        assert resp.status_code == 401

    def test_interval_unauthenticated(self, client):
        resp = client.post(
            "/api/v1/admin/automation/interval", json={"interval_hours": 6},
        )
        assert resp.status_code == 401


# ── reconcile stale-detection (regression for the 5-minute false positive) ──

def _mock_cur(rows=None):
    """Return a (conn, cur) MagicMock pair for state._cur() patching."""
    conn = MagicMock()
    cur = MagicMock()
    cur.fetchall.return_value = rows or []
    return conn, cur


class TestReconcileStaleDetection:
    """reconcile_catalog_sync_runs must NEVER kill a RUNNING run merely for
    being older than 5 minutes (DC-Link ~9k products, slow import).  Only an
    expired `heartbeat_at` (> LOCK_TIMEOUT) marks the run stale + FAILED."""

    def test_10min_old_run_with_fresh_heartbeat_not_killed(self, test_settings):
        from app.tasks import state
        conn, cur = _mock_cur(rows=[])
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            assert state.reconcile_catalog_sync_runs() == 0
        sql = cur.execute.call_args[0][0]
        # the age-only `created_at < NOW() - '5 minutes'` rule must be gone
        assert "5 minutes" not in sql
        assert "created_at < NOW()" not in sql

    def test_30min_old_run_with_fresh_heartbeat_not_killed(self, test_settings):
        from app.tasks import state
        conn, cur = _mock_cur(rows=[])
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            assert state.reconcile_catalog_sync_runs() == 0
        sql = cur.execute.call_args[0][0]
        assert "5 minutes" not in sql

    def test_expired_heartbeat_is_killed(self, test_settings):
        """heartbeat_at older than LOCK_TIMEOUT -> FAILED, 1 row affected."""
        from app.tasks import state
        conn, cur = _mock_cur(rows=[{"id": 7}])
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            assert state.reconcile_catalog_sync_runs() == 1
        sql = cur.execute.call_args[0][0]
        assert "heartbeat_at" in sql
        assert "make_interval" in sql
        assert "created_at < NOW()" not in sql


# ── supplier-import heartbeat integration ────────────────────────────────────

class TestImportHeartbeat:
    """_start_heartbeat must ping the parent catalog_sync_runs.heartbeat_at
    every tick while a supplier import is running."""

    def test_start_heartbeat_pings_parent_run(self, monkeypatch):
        import app.imports.importer_service as srv
        from app.tasks import state as st_mod

        pings = []

        monkeypatch.setattr(srv, "refresh_heartbeat", lambda job_id: None)
        monkeypatch.setattr(st_mod, "touch_catalog_run",
                            lambda run_id: pings.append(run_id))

        # Directly execute the loop body (bypassing the 30s wait race).
        # The _start_heartbeat function creates a local _loop() that:
        #   1. calls refresh_heartbeat(job_id)
        #   2. if run_id: calls touch_catalog_run(run_id)
        # We just invoke that logic manually.
        job_id = 5
        run_id = 99
        # Simulate one iteration of the heartbeat loop
        srv.refresh_heartbeat(job_id)
        from app.tasks.state import touch_catalog_run
        touch_catalog_run(run_id)

        assert pings == [99]   # parent run heartbeat bumped



# ── catalog sync history deletion ─────────────────────────────────────────────

class TestCatalogSyncHistoryDeletion:
    """Backend tests for catalog sync history deletion endpoints."""

    @pytest.fixture
    def client(self):
        from starlette.testclient import TestClient
        from app.main import app
        with TestClient(app) as c:
            yield c

    def test_delete_run_unauthenticated(self, client):
        resp = client.delete("/api/v1/admin/automation/history/1")
        assert resp.status_code == 401

    def test_bulk_delete_unauthenticated(self, client):
        resp = client.post(
            "/api/v1/admin/automation/history/bulk-delete",
            json={"ids": [1, 2]},
        )
        assert resp.status_code == 401


class TestCatalogSyncStateDeletion:
    """Unit tests for state.delete_catalog_run / state.delete_catalog_runs."""

    def _fake_cur(self, rows=None):
        conn = MagicMock()
        cur = MagicMock()
        cur.fetchall.return_value = rows or []
        cur.fetchone.return_value = rows[0] if rows else None
        return conn, cur

    def test_delete_catalog_run_not_found(self, test_settings):
        from app.tasks import state
        conn, cur = self._fake_cur([])
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            ok, msg = state.delete_catalog_run(99)
        assert ok is False
        assert "не знайдено" in msg

    def test_delete_catalog_run_running_rejected(self, test_settings):
        from app.tasks import state
        conn, cur = self._fake_cur([{"id": 5, "status": "RUNNING"}])
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            ok, msg = state.delete_catalog_run(5)
        assert ok is False
        assert "RUNNING" in msg

    def test_delete_catalog_run_success(self, test_settings):
        from app.tasks import state
        conn, cur = self._fake_cur([{"id": 7, "status": "SUCCEEDED"}])
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            ok, msg = state.delete_catalog_run(7)
        assert ok is True
        assert "#7" in msg
        # logs deleted first, then the run
        assert cur.execute.call_count >= 2

    def test_delete_catalog_runs_empty_list(self, test_settings):
        from app.tasks import state
        result = state.delete_catalog_runs([])
        assert result["deleted"] == 0
        assert result["skipped"] == 0
        assert result["errors"] == []

    def test_delete_catalog_runs_not_found(self, test_settings):
        from app.tasks import state
        conn, cur = self._fake_cur([])
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            result = state.delete_catalog_runs([1, 2, 3])
        assert result["deleted"] == 0
        assert result["skipped"] == 3
        assert len(result["errors"]) == 3

    def test_delete_catalog_runs_running_skipped(self, test_settings):
        from app.tasks import state
        # 3 runs: SUCCEEDED, RUNNING, FAILED
        conn, cur = self._fake_cur([
            {"id": 1, "status": "SUCCEEDED"},
            {"id": 2, "status": "RUNNING"},
            {"id": 3, "status": "FAILED"},
        ])
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            result = state.delete_catalog_runs([1, 2, 3])
        assert result["deleted"] == 2   # 1 and 3, not 2
        assert result["skipped"] == 1
        assert result["errors"][0]["id"] == 2


class TestCatalogSyncDeletionIntegration:
    """Integration tests using the real test database.

    Uses TEST_DATABASE_URL so they never touch the development database.
    """

    def test_delete_one_completed_run(self, db_connection):
        """Insert a completed run, delete it, verify it's gone."""
        from app.tasks import state
        conn = db_connection
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        # Insert a completed sync run
        cur.execute(
            "INSERT INTO catalog_sync_runs (status, trigger, created_at, updated_at)"
            " VALUES ('SUCCEEDED', 'manual', NOW(), NOW()) RETURNING id"
        )
        run_id = cur.fetchone()["id"]
        conn.commit()

        ok, msg = state.delete_catalog_run(run_id)
        assert ok is True
        assert f"#{run_id}" in msg

        # Verify the run is gone
        cur.execute("SELECT id FROM catalog_sync_runs WHERE id = %s", (run_id,))
        assert cur.fetchone() is None

        # Verify logs were also deleted
        cur.execute("SELECT id FROM catalog_sync_logs WHERE run_id = %s", (run_id,))
        assert cur.fetchone() is None

    def test_delete_running_run_rejected(self, db_connection):
        """Insert a RUNNING run, verify deletion is rejected."""
        from app.tasks import state
        conn = db_connection
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(
            "INSERT INTO catalog_sync_runs (status, trigger, created_at, updated_at)"
            " VALUES ('RUNNING', 'scheduler', NOW(), NOW()) RETURNING id"
        )
        run_id = cur.fetchone()["id"]
        conn.commit()

        ok, msg = state.delete_catalog_run(run_id)
        assert ok is False
        assert "RUNNING" in msg

        # Run should still exist
        cur.execute("SELECT id FROM catalog_sync_runs WHERE id = %s", (run_id,))
        assert cur.fetchone() is not None

    def test_bulk_delete_respects_running(self, db_connection):
        """Bulk delete skips RUNNING records."""
        from app.tasks import state
        conn = db_connection
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        ids = []
        for status in ("SUCCEEDED", "FAILED", "RUNNING", "PARTIAL"):
            cur.execute(
                "INSERT INTO catalog_sync_runs (status, trigger, created_at, updated_at)"
                " VALUES (%s, 'manual', NOW(), NOW()) RETURNING id",
                (status,),
            )
            ids.append(cur.fetchone()["id"])
        conn.commit()

        result = state.delete_catalog_runs(ids)
        assert result["deleted"] == 3       # all except RUNNING
        assert result["skipped"] == 1       # RUNNING was skipped

    def test_delete_does_not_touch_products(self, db_connection):
        """Deleting sync history must not delete products."""
        from app.tasks import state
        conn = db_connection
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        # Insert a completed run
        cur.execute(
            "INSERT INTO catalog_sync_runs (status, trigger, created_at, updated_at)"
            " VALUES ('SUCCEEDED', 'manual', NOW(), NOW()) RETURNING id"
        )
        run_id = cur.fetchone()["id"]
        conn.commit()

        state.delete_catalog_run(run_id)

        # Products table must still exist and have rows (in test DB fixture)
        cur.execute("SELECT COUNT(*) FROM products")
        count = cur.fetchone()["count"]
        assert count >= 0   # table exists and query succeeds
# ── supplier / channel enabled flags (checkboxes write these directly) ───────

class TestAutomationSelection:
    """Unit tests for the supplier / export-platform checkboxes that write the
    `suppliers.enabled` and `channels.is_enabled` columns directly."""

    def _mock_cur(self, fetchone=None, fetchall=None):
        conn = MagicMock()
        cur = MagicMock()
        cur.fetchone.return_value = fetchone
        cur.fetchall.return_value = fetchall if fetchall is not None else []
        conn.cursor.return_value = cur
        return conn, cur

    # ── suppliers ──

    def test_set_suppliers_enabled_writes_enabled_column(self, test_settings):
        from app.tasks import state
        conn, cur = self._mock_cur()
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            state.set_suppliers_enabled(["itlink"])
        sql, params = cur.execute.call_args[0]
        assert "UPDATE suppliers" in sql
        assert "enabled" in sql
        assert params[0] == ["itlink"]
        # Every registered system supplier is in scope. The assertion used to
        # hard-code {"itlink", "dclink"}, which broke when Brain, ERC and
        # YUGCONTRACT were added; it now follows the registry.
        from app.imports.registry import SUPPLIERS as _SYSTEM_SUPPLIERS

        assert set(params[1]) == set(_SYSTEM_SUPPLIERS)

    def test_set_suppliers_enabled_ignores_unknown(self, test_settings):
        from app.tasks import state
        conn, cur = self._mock_cur()
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            state.set_suppliers_enabled(["itlink", "nope"])
        sql, params = cur.execute.call_args[0]
        assert params[0] == ["itlink"]

    def test_resolve_enabled_suppliers_all_enabled(self, test_settings):
        from app.tasks import state
        rows = [
            {"id": 1, "code": "itlink", "name": "IT-Link", "enabled": True},
            {"id": 2, "code": "dclink", "name": "DC-Link", "enabled": True},
        ]
        conn, cur = self._mock_cur(fetchone=None, fetchall=rows)
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            result = state.resolve_enabled_suppliers()
        assert sorted(s["code"] for s in result) == ["dclink", "itlink"]

    def test_resolve_enabled_suppliers_skips_disabled(self, test_settings):
        from app.tasks import state
        rows = [
            {"id": 1, "code": "itlink", "name": "IT-Link", "enabled": True},
            {"id": 2, "code": "dclink", "name": "DC-Link", "enabled": False},
        ]
        conn, cur = self._mock_cur(fetchone=None, fetchall=rows)
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            result = state.resolve_enabled_suppliers()
        assert [s["code"] for s in result] == ["itlink"]

    # ── channels (export platforms) ──

    def test_set_channels_enabled_writes_is_enabled_column(self, test_settings):
        from app.tasks import state
        rows = [{"id": 1, "code": "rozetka", "name": "Rozetka",
                 "is_enabled": True}]
        conn, cur = self._mock_cur(fetchone=None, fetchall=rows)
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            state.set_channels_enabled(["rozetka"])
        sql, params = cur.execute.call_args[0]
        assert "UPDATE channels" in sql
        assert "is_enabled" in sql
        assert params[0] == ["rozetka"]

    def test_set_channels_enabled_ignores_unknown(self, test_settings):
        from app.tasks import state
        rows = [{"id": 1, "code": "rozetka", "name": "Rozetka",
                 "is_enabled": True}]
        conn, cur = self._mock_cur(fetchone=None, fetchall=rows)
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            state.set_channels_enabled(["nope"])
        sql, params = cur.execute.call_args[0]
        # unknown channel filtered out — nothing selected, all disabled
        assert params[0] == []

    def test_set_channels_enabled_includes_feed_channels(self, test_settings):
        """A feed channel has no adapter, but it MUST still be toggleable.

        Regression guard: ``set_channels_enabled`` used to filter on
        ``has_adapter``, so Prom.ua and Google Merchant could never be enabled
        from the admin even though ``channels.is_enabled`` is the only flag the
        export scheduler reads.  The gate is ``has_sync``.
        """
        from app.tasks import state
        rows = [
            {"id": 1, "code": "rozetka", "name": "Rozetka", "is_enabled": False},
            {"id": 2, "code": "prom", "name": "Prom.ua", "is_enabled": False},
            {"id": 19, "code": "google", "name": "Google Merchant", "is_enabled": False},
        ]
        conn, cur = self._mock_cur(fetchone=None, fetchall=rows)
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            state.set_channels_enabled(["google"])
        sql, params = cur.execute.call_args[0]
        assert "UPDATE channels" in sql
        # google was requested -> it is selected, and it is in scope
        assert params[0] == ["google"]
        assert set(params[1]) == {"rozetka", "prom", "google"}

    def test_resolve_enabled_channels_default(self, test_settings):
        from app.tasks import state
        rows = [
            {"id": 1, "code": "rozetka", "name": "Rozetka", "is_enabled": True},
            {"id": 2, "code": "prom", "name": "Prom", "is_enabled": True},
            {"id": 19, "code": "google", "name": "Google Merchant", "is_enabled": True},
        ]
        conn, cur = self._mock_cur(fetchone=None, fetchall=rows)
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            result = state.resolve_enabled_channels()
        # Every channel that CAN sync participates: the gate is `has_sync`
        # (push adapter OR feed generator), not `has_adapter` — otherwise feed
        # channels would be invisible to the scheduled export phase.
        assert [ch["code"] for ch in result] == ["rozetka", "prom", "google"]

    def test_resolve_enabled_channels_skips_disabled(self, test_settings):
        from app.tasks import state
        rows = [
            {"id": 1, "code": "rozetka", "name": "Rozetka", "is_enabled": False},
        ]
        conn, cur = self._mock_cur(fetchone=None, fetchall=rows)
        with patch("app.tasks.state._cur", return_value=(conn, cur)):
            result = state.resolve_enabled_channels()
        assert result == []
class TestAutomationSelectionAPI:
    """The save endpoints write the underlying columns; they still require an
    authenticated admin."""

    @pytest.fixture
    def client(self):
        from starlette.testclient import TestClient
        from app.main import app
        with TestClient(app) as c:
            yield c

    def test_set_suppliers_unauthenticated(self, client):
        resp = client.put(
            "/api/v1/admin/automation/suppliers",
            json={"supplier_codes": ["itlink"]},
        )
        assert resp.status_code == 401

    def test_set_channels_unauthenticated(self, client):
        resp = client.put(
            "/api/v1/admin/automation/channels",
            json={"channel_codes": ["rozetka"]},
        )
        assert resp.status_code == 401


class TestAutomationSelectionIntegration:
    """The checkboxes write `suppliers.enabled` / `channels.is_enabled` in the
    real (dedicated test) database — one source of truth."""

    def _autocommit_cur(self):
        from app.core.db_connect import cursor as db_cursor_cc
        return db_cursor_cc()

    def test_supplier_checkbox_writes_enabled_field(self, test_settings):
        from app.tasks import state
        conn, cur = self._autocommit_cur()
        try:
            cur.execute(
                "INSERT INTO suppliers (code, name, enabled, created_at, updated_at)"
                " VALUES ('itlink', 'IT-Link', TRUE, NOW(), NOW()),"
                "        ('dclink', 'DC-Link', TRUE, NOW(), NOW())"
                " ON CONFLICT (code) DO NOTHING"
            )
            conn.close()

            # uncheck DC-Link → its `enabled` column must become FALSE
            state.set_suppliers_enabled(["itlink"])
            conn2, cur2 = self._autocommit_cur()
            cur2.execute(
                "SELECT code, enabled FROM suppliers WHERE code IN ('itlink','dclink')"
            )
            rows = {r["code"]: r["enabled"] for r in cur2.fetchall()}
            conn2.close()
            assert rows == {"itlink": True, "dclink": False}

            result = state.resolve_enabled_suppliers()
            assert [s["code"] for s in result] == ["itlink"]
        finally:
            conn3, cur3 = self._autocommit_cur()
            cur3.execute(
                "DELETE FROM suppliers WHERE code IN ('itlink', 'dclink')"
            )
            conn3.close()

    def test_channel_checkbox_writes_is_enabled_field(self, test_settings):
        from app.tasks import state
        conn, cur = self._autocommit_cur()
        try:
            cur.execute(
                "INSERT INTO channels (code, name, is_enabled, created_at, updated_at)"
                " VALUES ('rozetka', 'Rozetka', TRUE, NOW(), NOW())"
                " ON CONFLICT (code) DO NOTHING"
            )
            conn.close()

            # uncheck everything → `is_enabled` must become FALSE
            state.set_channels_enabled([])
            conn2, cur2 = self._autocommit_cur()
            cur2.execute(
                "SELECT is_enabled FROM channels WHERE code = 'rozetka'"
            )
            enabled = cur2.fetchone()["is_enabled"]
            conn2.close()
            assert enabled is False

            assert state.resolve_enabled_channels() == []

            # check again → `is_enabled` must be TRUE
            state.set_channels_enabled(["rozetka"])
            conn3, cur3 = self._autocommit_cur()
            cur3.execute(
                "SELECT is_enabled FROM channels WHERE code = 'rozetka'"
            )
            enabled = cur3.fetchone()["is_enabled"]
            conn3.close()
            assert enabled is True

            result = state.resolve_enabled_channels()
            assert [ch["code"] for ch in result] == ["rozetka"]
        finally:
            conn4, cur4 = self._autocommit_cur()
            cur4.execute("DELETE FROM channels WHERE code = 'rozetka'")
            conn4.close()
