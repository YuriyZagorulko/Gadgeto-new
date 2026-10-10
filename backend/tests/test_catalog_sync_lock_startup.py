"""Catalog sync lock ownership on startup failures (mocked Redis/DB)."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app.tasks import catalog_sync, state
from app.tasks.lock import CatalogSyncLock


class TestCatalogSyncLockStartup:
    @patch("app.tasks.catalog_sync._enqueue_imports")
    @patch("app.tasks.catalog_sync.state.resolve_enabled_suppliers")
    @patch("app.tasks.catalog_sync.state.append_run_log")
    @patch("app.tasks.catalog_sync.try_claim_catalog_sync_run")
    @patch("app.tasks.catalog_sync.CatalogSyncLock")
    @patch("app.tasks.catalog_sync.settings")
    def test_claim_failure_releases_own_lock(
        self,
        mock_settings,
        mock_lock_cls,
        mock_claim,
        _log,
        mock_suppliers,
        _enqueue,
    ):
        mock_settings.CATALOG_SYNC_LOCK_TIMEOUT = 3600
        lock = MagicMock()
        mock_lock_cls.return_value = lock
        lock.acquire.return_value = True
        mock_claim.side_effect = RuntimeError("column owner_token does not exist")

        with pytest.raises(RuntimeError, match="owner_token"):
            catalog_sync._start_catalog_sync("manual", None)

        lock.release.assert_called_once()
        token = lock.release.call_args[0][0]
        assert lock.acquire.call_args[0][0] == token

    @patch("app.tasks.catalog_sync.state.create_catalog_run", return_value=99)
    @patch("app.tasks.catalog_sync.state.append_run_log")
    @patch("app.tasks.catalog_sync.try_claim_catalog_sync_run")
    @patch("app.tasks.catalog_sync.CatalogSyncLock")
    @patch("app.tasks.catalog_sync.settings")
    def test_foreign_lock_not_released_on_acquire_fail(
        self,
        mock_settings,
        mock_lock_cls,
        mock_claim,
        _log,
        mock_create,
    ):
        mock_settings.CATALOG_SYNC_LOCK_TIMEOUT = 3600
        lock = MagicMock()
        mock_lock_cls.return_value = lock
        lock.acquire.return_value = False

        out = catalog_sync._start_catalog_sync("manual", None)

        mock_claim.assert_not_called()
        lock.release.assert_not_called()
        assert out["status"] == "skipped"
        assert mock_create.call_args[1]["lock_token"] is None

    @patch("app.tasks.catalog_sync._enqueue_imports")
    @patch("app.tasks.catalog_sync.state.resolve_enabled_suppliers")
    @patch("app.tasks.catalog_sync.state.append_run_log")
    @patch("app.tasks.catalog_sync.try_claim_catalog_sync_run")
    @patch("app.tasks.catalog_sync.CatalogSyncLock")
    @patch("app.tasks.catalog_sync.settings")
    def test_retry_after_claim_error_releases_then_can_acquire_again(
        self,
        mock_settings,
        mock_lock_cls,
        mock_claim,
        _log,
        mock_suppliers,
        _enqueue,
    ):
        mock_settings.CATALOG_SYNC_LOCK_TIMEOUT = 3600
        lock = MagicMock()
        mock_lock_cls.return_value = lock
        lock.acquire.return_value = True
        lock.peek.return_value = {"locked": False, "available": True}

        mock_claim.side_effect = RuntimeError("db error")
        with pytest.raises(RuntimeError):
            catalog_sync._start_catalog_sync("manual", None)
        lock.release.assert_called_once()

        mock_claim.side_effect = None
        mock_claim.return_value = (7, "claimed")
        mock_suppliers.return_value = []
        with patch(
            "app.tasks.catalog_sync.state.finish_catalog_run",
        ), patch(
            "app.tasks.catalog_sync._release_run_lock",
        ):
            out = catalog_sync._start_catalog_sync("manual", None)
        assert out["status"] == "succeeded"
        assert lock.acquire.call_count == 2

    def test_release_does_not_delete_foreign_token(self):
        r = MagicMock()
        r.eval.return_value = 0
        lock = CatalogSyncLock(client=r)
        assert lock.release("wrong-token") is False
        r.eval.assert_called_once()


class TestOwnerTokenSchemaAlignment:
    def test_migration_064_adds_owner_token(self):
        from pathlib import Path

        text = Path(__file__).resolve().parents[2].joinpath(
            "migrations/versions/064_deployment_pipeline_safety.py",
        ).read_text(encoding="utf-8")
        assert "owner_token" in text
        assert "catalog_sync_runs" in text

    def test_orm_model_has_owner_token_columns(self):
        from app.models.catalog_sync import CatalogSyncRun

        assert hasattr(CatalogSyncRun, "owner_token")
        assert hasattr(CatalogSyncRun, "pipeline_stage")
