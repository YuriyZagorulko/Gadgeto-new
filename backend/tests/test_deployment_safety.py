"""Deployment gate and protected pipeline safety tests (mocked DB/Redis)."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app.cli import release_gate_enter_migrate, release_gate_wait_for_idle
from app.deploy import coordination, pipeline_guard, recovery
from app.tasks import state


class TestDeploymentCoordination:
    @patch("app.deploy.coordination._conn")
    def test_arm_release_from_idle(self, mock_conn_fn):
        conn = MagicMock()
        mock_conn_fn.return_value = conn
        cur = MagicMock()
        conn.cursor.return_value = cur
        cur.fetchone.side_effect = [
            {"phase": "idle", "release_token": None},
        ]
        ok, msg = coordination.arm_release("tok123", "test")
        assert ok is True
        assert msg == "armed"

    @patch("app.deploy.coordination._conn")
    def test_concurrent_arm_rejected(self, mock_conn_fn):
        conn = MagicMock()
        mock_conn_fn.return_value = conn
        cur = MagicMock()
        conn.cursor.return_value = cur
        cur.fetchone.return_value = {"phase": "release_pending", "release_token": "other"}
        ok, msg = coordination.arm_release("tok123")
        assert ok is False
        assert "blocked" in msg

    @patch("app.deploy.coordination.get_deploy_state")
    def test_deployment_blocks_new_pipeline(self, mock_state):
        mock_state.return_value = {"phase": "migrating"}
        allowed, why = coordination.deployment_allows_new_pipeline()
        assert allowed is False
        assert "migrating" in why


class TestPipelineClaim:
    @patch("app.deploy.pipeline_guard.deployment_allows_new_pipeline", return_value=(True, "ok"))
    @patch("app.deploy.pipeline_guard.psycopg2.connect")
    def test_try_claim_inserts_run(self, mock_connect, _allow):
        conn = MagicMock()
        mock_connect.return_value = conn
        cur = MagicMock()
        conn.cursor.return_value = cur
        cur.fetchone.side_effect = [None, {"id": 42}]
        run_id, status = pipeline_guard.try_claim_catalog_sync_run("scheduler", None, "locktok")
        assert run_id == 42
        assert status == "claimed"

    @patch("app.deploy.pipeline_guard.deployment_allows_new_pipeline")
    @patch("app.deploy.pipeline_guard.psycopg2.connect")
    def test_try_claim_blocked_when_running_exists(self, mock_connect, mock_allow):
        mock_allow.return_value = (True, "ok")
        conn = MagicMock()
        mock_connect.return_value = conn
        cur = MagicMock()
        conn.cursor.return_value = cur
        cur.fetchone.return_value = {"id": 7}
        run_id, status = pipeline_guard.try_claim_catalog_sync_run("scheduler", None, "x")
        assert run_id is None
        assert status == "skipped:running"


class TestImportJobClaim:
    @patch("app.deploy.pipeline_guard.psycopg2.connect")
    def test_claim_already_done(self, mock_connect):
        conn = MagicMock()
        mock_connect.return_value = conn
        cur = MagicMock()
        conn.cursor.return_value = cur
        cur.fetchone.return_value = {
            "id": 1, "status": "SUCCEEDED", "celery_task_id": "a",
        }
        assert pipeline_guard.claim_import_job_for_task(1, "b") == "already_done"

    @patch("app.deploy.pipeline_guard.psycopg2.connect")
    def test_claim_lost_when_other_task(self, mock_connect):
        conn = MagicMock()
        mock_connect.return_value = conn
        cur = MagicMock()
        conn.cursor.return_value = cur
        cur.fetchone.return_value = {
            "id": 1, "status": "RUNNING", "celery_task_id": "other-task",
        }
        assert pipeline_guard.claim_import_job_for_task(1, "new-task") == "lost"


class TestCatalogSyncStageGating:
    def test_after_supplier_imports_ignored_when_run_not_running(self):
        from app.tasks.catalog_sync import after_supplier_imports

        with patch("app.tasks.catalog_sync.state.load_catalog_run") as load:
            load.return_value = {"status": "INTERRUPTED", "trigger": "scheduler"}
            out = after_supplier_imports([], 99)
            assert out["status"] == "INTERRUPTED"

    def test_after_supplier_imports_blocked_during_deploy(self):
        from app.tasks.catalog_sync import after_supplier_imports

        with patch("app.tasks.catalog_sync.state.load_catalog_run") as load, patch(
            "app.tasks.catalog_sync.assert_pipeline_run_active",
            return_value=(False, "deployment phase migrating"),
        ), patch("app.tasks.catalog_sync.state.append_run_log"):
            load.return_value = {"status": state.RUN_RUNNING, "trigger": "scheduler"}
            out = after_supplier_imports([{"status": "SUCCEEDED"}], 1)
            assert out["status"] == "ignored"


class TestRecovery:
    @patch("app.deploy.recovery.state.load_catalog_run")
    @patch("app.deploy.recovery.psycopg2.connect")
    @patch("app.deploy.recovery.CatalogSyncLock")
    def test_mark_run_interrupted(self, mock_lock_cls, mock_connect, mock_load):
        mock_load.return_value = {"status": state.RUN_RUNNING, "lock_token": "tok"}
        conn = MagicMock()
        mock_connect.return_value = conn
        cur = MagicMock()
        conn.cursor.return_value = cur
        cur.rowcount = 1
        with patch("app.imports.job_health.cancel_queued_jobs_of_run") as close:
            assert recovery.mark_run_interrupted(5, "test") is True
            close.assert_called_once_with(5)
        mock_lock_cls.return_value.release.assert_called_once_with("tok")


class TestProtectedPipelineIdle:
    @patch("app.deploy.coordination.is_protected_pipeline_active")
    def test_wait_succeeds_when_pipeline_finishes(self, mock_active):
        mock_active.side_effect = [True, True, False]
        with patch("time.sleep", return_value=None):
            ok, msg = coordination.wait_for_protected_pipeline_idle(60, 1)
        assert ok is True
        assert msg == "idle"

    @patch("app.deploy.coordination.is_protected_pipeline_active", return_value=True)
    def test_wait_times_out_while_pipeline_still_running(self, _active):
        with patch("time.sleep", return_value=None), patch(
            "time.time",
            side_effect=[0, 0, 100],
        ):
            ok, msg = coordination.wait_for_protected_pipeline_idle(30, 1)
        assert ok is False
        assert "timeout" in msg

    @patch("app.tasks.state.get_running_catalog_run")
    def test_stale_heartbeat_still_counts_as_active(self, mock_run):
        mock_run.return_value = {
            "id": 1,
            "status": state.RUN_RUNNING,
            "heartbeat_at": None,
        }
        assert coordination.is_protected_pipeline_active() is True


class TestReleaseGateCli:
    @patch("app.deploy.coordination.enter_migrating", return_value=(True, "migrating"))
    @patch("app.deploy.coordination.wait_for_protected_pipeline_idle", return_value=(True, "idle"))
    def test_enter_migrate_waits_then_enters(self, _wait, _enter):
        assert release_gate_enter_migrate("tok") == 0

    @patch("app.deploy.recovery.reconcile_stale_running_runs")
    @patch("app.deploy.coordination.wait_for_protected_pipeline_idle", return_value=(True, "idle"))
    @patch("app.deploy.coordination.enter_migrating", return_value=(True, "migrating"))
    def test_enter_migrate_does_not_reconcile_stale(self, _enter, _wait, mock_reconcile):
        release_gate_enter_migrate("tok")
        mock_reconcile.assert_not_called()

    @patch("app.deploy.coordination.enter_migrating")
    @patch(
        "app.deploy.coordination.wait_for_protected_pipeline_idle",
        return_value=(False, "timeout after 10s"),
    )
    def test_enter_migrate_fails_on_wait_timeout(self, _wait, mock_enter):
        assert release_gate_enter_migrate("tok") == 2
        mock_enter.assert_not_called()

    @patch("app.deploy.coordination.wait_for_protected_pipeline_idle", return_value=(True, "idle"))
    def test_wait_for_idle_cli_success(self, _wait):
        assert release_gate_wait_for_idle(10) == 0


class TestAbortRelease:
    @patch("app.deploy.coordination._conn")
    def test_abort_release_sets_idle(self, mock_conn_fn):
        conn = MagicMock()
        mock_conn_fn.return_value = conn
        cur = MagicMock()
        conn.cursor.return_value = cur
        coordination.abort_release("migrate_gate_blocked")
        cur.execute.assert_called_once()
        args = cur.execute.call_args[0]
        assert coordination.PHASE_IDLE in args[1]
        conn.commit.assert_called_once()
