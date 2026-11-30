"""Supplier and channel failures stay inside their own stage.

The catalog sync keeps its order: every enabled supplier, then export only
when every supplier succeeded. A failed supplier does not stop the other
suppliers. A failed channel does not cancel or re-run a channel that
already succeeded.

Stored statuses:
    SUCCEEDED — every stage succeeded (success)
    PARTIAL   — at least one stage failed and the rest continued
                (partial_success)
    FAILED    — the pipeline cannot continue (failed)
"""
from __future__ import annotations

import json
from datetime import datetime
from unittest.mock import MagicMock

import pytest
from celery.exceptions import Retry

from app.core.config import settings
from app.tasks import state
from app.tasks.catalog_sync import after_channel_exports, after_supplier_imports
from app.tasks.supplier_import import _execute_supplier_import


def _running_run(**extra):
    run = {
        "id": extra.get("id", 40),
        "status": state.RUN_RUNNING,
        "trigger": extra.get("trigger", "manual"),
        "triggered_by_user_id": None,
        "started_at": datetime(2026, 11, 29, 8, 0, 0),
        "finished_at": None,
        "lock_token": "tok",
    }
    run.update(extra)
    return run


def _patch_orchestrator(monkeypatch, run, channels=None):
    monkeypatch.setattr(
        state, "load_catalog_run", MagicMock(side_effect=lambda run_id: dict(run)),
    )
    monkeypatch.setattr(state, "finish_catalog_run", MagicMock())
    monkeypatch.setattr(state, "append_run_log", MagicMock())
    monkeypatch.setattr(state, "update_catalog_run_progress", MagicMock())
    monkeypatch.setattr(state, "merge_catalog_run_progress", MagicMock())
    monkeypatch.setattr(state, "merge_supplier_import_progress", MagicMock())
    monkeypatch.setattr(state, "touch_catalog_run", MagicMock())
    monkeypatch.setattr("app.tasks.catalog_sync._release_run_lock", MagicMock())
    monkeypatch.setattr("app.tasks.catalog_sync._notify_failure", MagicMock())
    monkeypatch.setattr(
        "app.tasks.catalog_sync.assert_pipeline_run_active",
        lambda run_id: (True, ""),
    )
    monkeypatch.setattr(
        "app.tasks.catalog_sync.set_pipeline_stage", lambda *a, **k: None,
    )
    enqueue = MagicMock()
    monkeypatch.setattr("app.tasks.catalog_sync._enqueue_exports", enqueue)
    if channels is not None:
        monkeypatch.setattr(
            state, "resolve_enabled_channels", MagicMock(return_value=channels),
        )
    return enqueue


def _supplier(code, status, error=None, processed=None):
    return {
        "supplier": code,
        "status": status,
        "error": error,
        "job_id": {"itlink": 1, "dclink": 2, "brain": 3}.get(code, 9),
        "started_at": "2026-11-29T08:00:00+00:00",
        "finished_at": "2026-11-29T08:10:00+00:00",
        "processed": processed,
    }


def _channel(code, status, error=None, processed=None):
    return {
        "channel": code,
        "status": status,
        "error": error,
        "started_at": "2026-11-29T09:00:00+00:00",
        "finished_at": "2026-11-29T09:05:00+00:00",
        "processed": processed,
        "run_id": 70,
    }


# ── 1–3, 6–8: import phase ───────────────────────────────────────────────────


def test_one_supplier_failure_keeps_the_others_and_skips_export(monkeypatch):
    run = _running_run(id=41)
    enqueue = _patch_orchestrator(monkeypatch, run, channels=[
        {"id": 1, "code": "rozetka", "name": "Rozetka"},
    ])

    out = after_supplier_imports([
        _supplier("itlink", "FAILED", error="feed down", processed=0),
        _supplier("dclink", "SUCCEEDED", processed=120),
        _supplier("brain", "SUCCEEDED", processed=40),
    ], 41)

    assert out["status"] == state.RUN_PARTIAL
    enqueue.assert_not_called()
    state.resolve_enabled_channels.assert_not_called()
    details = state.finish_catalog_run.call_args[0][2]
    assert details["failed_suppliers"] == [{
        "supplier": "itlink",
        "status": "FAILED",
        "error": "feed down",
        "processed": 0,
        "started_at": "2026-11-29T08:00:00+00:00",
        "finished_at": "2026-11-29T08:10:00+00:00",
    }]
    assert details["succeeded_suppliers"] == ["dclink", "brain"]
    recorded = {
        call.args[1]: call.args[2]
        for call in state.merge_supplier_import_progress.call_args_list
    }
    assert recorded["itlink"]["error"] == "feed down"
    assert recorded["dclink"]["status"] == "SUCCEEDED"
    assert recorded["dclink"]["processed"] == 120
    assert recorded["brain"]["finished_at"] == "2026-11-29T08:10:00+00:00"


def test_first_supplier_exception_does_not_stop_the_next(monkeypatch):
    calls = []

    def fake_import(supplier_code, job_id, supplier_id, import_type, run_id=None):
        calls.append(supplier_code)
        if supplier_code == "itlink":
            raise RuntimeError("feed down")
        return {"success": True, "stats": {"processed": 15}}

    monkeypatch.setattr(
        "app.imports.importer_service.run_full_import", fake_import,
    )
    monkeypatch.setattr(
        "app.tasks.supplier_import.assert_pipeline_run_active",
        lambda run_id: (True, "ok"),
    )
    monkeypatch.setattr(
        "app.tasks.supplier_import.claim_import_job_for_task",
        lambda job_id, celery_id: "claimed",
    )
    monkeypatch.setattr(state, "append_run_log", MagicMock())
    monkeypatch.setattr(state, "touch_catalog_run", MagicMock())
    monkeypatch.setattr(state, "merge_supplier_import_progress", MagicMock())
    monkeypatch.setattr(settings, "CATALOG_SYNC_MAX_RETRIES", 0)

    task = MagicMock()
    task.request.retries = 0
    task.request.id = "t-1"

    first = _execute_supplier_import(task, "itlink", 1, 10, 41)
    second = _execute_supplier_import(task, "dclink", 2, 11, 41)

    assert calls == ["itlink", "dclink"]
    assert first["status"] == "FAILED"
    assert "feed down" in first["error"]
    assert first["started_at"] and first["finished_at"]
    assert second["status"] == "SUCCEEDED"
    assert second["processed"] == 15


def test_all_suppliers_failed_is_recorded_and_does_not_export(monkeypatch):
    run = _running_run(id=42)
    enqueue = _patch_orchestrator(monkeypatch, run, channels=[
        {"id": 1, "code": "rozetka", "name": "Rozetka"},
    ])

    out = after_supplier_imports([
        _supplier("itlink", "FAILED", error="timeout"),
        _supplier("dclink", "FAILED", error="401"),
    ], 42)

    assert out["status"] == state.RUN_FAILED
    assert out["failed_suppliers"] == ["itlink", "dclink"]
    enqueue.assert_not_called()
    details = state.finish_catalog_run.call_args[0][2]
    assert [row["error"] for row in details["failed_suppliers"]] == [
        "timeout", "401",
    ]
    assert details["succeeded_suppliers"] == []


def test_all_successful_imports_start_export_once(monkeypatch):
    run = _running_run(id=43)
    channels = [
        {"id": 1, "code": "rozetka", "name": "Rozetka"},
        {"id": 2, "code": "prom", "name": "Prom.ua"},
        {"id": 3, "code": "google", "name": "Google Merchant"},
    ]
    enqueue = _patch_orchestrator(monkeypatch, run, channels)

    out = after_supplier_imports([
        _supplier("itlink", "SUCCEEDED", processed=10),
        _supplier("dclink", "SUCCEEDED", processed=20),
    ], 43)

    assert out["status"] == "EXPORT_PHASE"
    assert out["channels"] == ["rozetka", "prom", "google"]
    enqueue.assert_called_once()
    progress = state.merge_catalog_run_progress.call_args[0][1]
    assert progress["phase"] == "export"
    assert [item["channel"] for item in progress["exports"]] == [
        "rozetka", "prom", "google",
    ]


# ── 4–7: export phase ────────────────────────────────────────────────────────


def test_one_export_failure_keeps_the_other_channels(monkeypatch):
    run = _running_run(id=44)
    enqueue = _patch_orchestrator(monkeypatch, run)

    out = after_channel_exports([
        _channel("rozetka", "FAILED", error="401 token rejected", processed=3),
        _channel("prom", "SUCCEEDED", processed=80),
        _channel("google", "SUCCEEDED", processed=80),
    ], 44)

    assert out["status"] == state.RUN_PARTIAL
    by_code = {item["channel"]: item for item in out["exports"]}
    assert by_code["rozetka"]["error"] == "401 token rejected"
    assert by_code["rozetka"]["processed"] == 3
    assert by_code["prom"]["status"] == "SUCCEEDED"
    assert by_code["google"]["status"] == "SUCCEEDED"
    enqueue.assert_not_called()
    state.finish_catalog_run.assert_called_once()
    assert state.finish_catalog_run.call_args[0][1] == state.RUN_PARTIAL


def test_several_export_failures_keep_the_successful_channel(monkeypatch):
    run = _running_run(id=45)
    enqueue = _patch_orchestrator(monkeypatch, run)

    out = after_channel_exports([
        _channel("rozetka", "FAILED", error="api down"),
        _channel("prom", "FAILED", error="cabinet rejected the feed"),
        _channel("google", "SUCCEEDED", processed=12),
    ], 45)

    assert out["status"] == state.RUN_PARTIAL
    by_code = {item["channel"]: item for item in out["exports"]}
    assert by_code["google"]["status"] == "SUCCEEDED"
    assert by_code["google"]["processed"] == 12
    assert by_code["rozetka"]["status"] == "FAILED"
    assert by_code["prom"]["error"] == "cabinet rejected the feed"
    enqueue.assert_not_called()


def test_all_exports_succeeded_is_success(monkeypatch):
    run = _running_run(id=46)
    enqueue = _patch_orchestrator(monkeypatch, run)

    out = after_channel_exports([
        _channel("rozetka", "SUCCEEDED", processed=4),
        _channel("prom", "SUCCEEDED", processed=4),
        _channel("google", "SUCCEEDED", processed=4),
    ], 46)

    assert out["status"] == state.RUN_SUCCEEDED
    enqueue.assert_not_called()
    from app.tasks import catalog_sync
    catalog_sync._notify_failure.assert_not_called()


def test_channel_exception_does_not_stop_the_next_export(monkeypatch):
    from app.tasks import channel_export

    monkeypatch.setattr(
        "app.deploy.pipeline_guard.assert_pipeline_run_active",
        lambda run_id: (True, "ok"),
    )
    monkeypatch.setattr(state, "append_run_log", MagicMock())
    monkeypatch.setattr(state, "merge_channel_export_progress", MagicMock())

    def get_channel(code):
        raise RuntimeError(f"{code} down")

    monkeypatch.setattr(state, "get_channel_by_code", get_channel)

    outcomes = [
        channel_export._execute_channel_export(code, run_id=46)
        for code in ("rozetka", "prom")
    ]

    assert [item["status"] for item in outcomes] == ["FAILED", "FAILED"]
    assert "rozetka down" in outcomes[0]["error"]
    assert "prom down" in outcomes[1]["error"]
    assert outcomes[0]["started_at"] and outcomes[0]["finished_at"]
    assert outcomes[1]["started_at"] and outcomes[1]["finished_at"]


def test_non_dict_export_result_does_not_fail_the_successful_channel(monkeypatch):
    run = _running_run(id=47)
    enqueue = _patch_orchestrator(monkeypatch, run)

    out = after_channel_exports([
        _channel("rozetka", "SUCCEEDED", processed=2),
        RuntimeError("prom worker lost the result"),
    ], 47)

    assert out["status"] == state.RUN_PARTIAL
    by_code = {item["channel"]: item for item in out["exports"]}
    assert by_code["rozetka"]["status"] == "SUCCEEDED"
    failed = [item for item in out["exports"] if item["status"] == "FAILED"]
    assert len(failed) == 1
    assert "prom worker lost the result" in failed[0]["error"]
    enqueue.assert_not_called()


# ── 8: critical orchestration failure ────────────────────────────────────────


def test_critical_orchestration_error_is_failed_and_does_not_export(monkeypatch):
    run = _running_run(id=48)
    enqueue = _patch_orchestrator(monkeypatch, run)
    monkeypatch.setattr(
        state, "resolve_enabled_channels",
        MagicMock(side_effect=RuntimeError("channels table unavailable")),
    )

    out = after_supplier_imports([
        _supplier("itlink", "SUCCEEDED", processed=5),
    ], 48)

    assert out["status"] == state.RUN_FAILED
    assert "channels table unavailable" in out["error"]
    enqueue.assert_not_called()
    details = state.finish_catalog_run.call_args[0][2]
    assert details["critical"] is True
    assert details["phase"] == "import"
    assert "channels table unavailable" in details["error"]


def test_supplier_phase_non_list_is_a_critical_failure(monkeypatch):
    run = _running_run(id=49)
    enqueue = _patch_orchestrator(monkeypatch, run)

    out = after_supplier_imports(None, 49)

    assert out["status"] == state.RUN_FAILED
    assert "not a list" in out["error"]
    enqueue.assert_not_called()
    assert state.finish_catalog_run.call_args[0][1] == state.RUN_FAILED


# ── retries stay bounded; a lost claim does not abort the chord ─────────────


def _patch_import_task(monkeypatch, run_full_import):
    monkeypatch.setattr(
        "app.imports.importer_service.run_full_import", run_full_import,
    )
    monkeypatch.setattr(
        "app.tasks.supplier_import.assert_pipeline_run_active",
        lambda run_id: (True, "ok"),
    )
    monkeypatch.setattr(
        "app.tasks.supplier_import.claim_import_job_for_task",
        lambda job_id, celery_id: "claimed",
    )
    monkeypatch.setattr(state, "append_run_log", MagicMock())
    monkeypatch.setattr(state, "touch_catalog_run", MagicMock())
    monkeypatch.setattr(state, "merge_supplier_import_progress", MagicMock())
    monkeypatch.setattr(state, "reset_import_job_for_retry", MagicMock())


def test_transient_failure_still_retries_once_within_the_limit(monkeypatch):
    monkeypatch.setattr(settings, "CATALOG_SYNC_MAX_RETRIES", 2)
    monkeypatch.setattr(settings, "CATALOG_SYNC_RETRY_BACKOFF", 5)
    _patch_import_task(
        monkeypatch, lambda *a, **k: {"success": False, "error": "connection timeout"},
    )
    task = MagicMock()
    task.request.retries = 0
    task.request.id = "t-retry"
    task.retry.side_effect = Retry("again")

    with pytest.raises(Retry):
        _execute_supplier_import(task, "brain", 3, 12, 50)

    task.retry.assert_called_once()
    assert task.retry.call_args.kwargs["max_retries"] == 2
    state.reset_import_job_for_retry.assert_called_once_with(3)


def test_exhausted_retry_is_a_failed_result(monkeypatch):
    monkeypatch.setattr(settings, "CATALOG_SYNC_MAX_RETRIES", 2)
    monkeypatch.setattr(settings, "CATALOG_SYNC_RETRY_BACKOFF", 5)
    _patch_import_task(
        monkeypatch, lambda *a, **k: {"success": False, "error": "connection timeout"},
    )
    task = MagicMock()
    task.request.retries = 0
    task.request.id = "t-exhausted"
    task.retry.side_effect = RuntimeError("Can't retry")

    result = _execute_supplier_import(task, "brain", 3, 12, 50)

    assert result["status"] == "FAILED"
    assert result["error"] == "connection timeout"
    task.retry.assert_called_once()


def test_unclaimable_job_is_a_failed_result(monkeypatch):
    monkeypatch.setattr(
        "app.tasks.supplier_import.assert_pipeline_run_active",
        lambda run_id: (True, "ok"),
    )
    monkeypatch.setattr(
        "app.tasks.supplier_import.claim_import_job_for_task",
        lambda job_id, celery_id: "lost",
    )
    monkeypatch.setattr(state, "append_run_log", MagicMock())
    monkeypatch.setattr(state, "merge_supplier_import_progress", MagicMock())
    task = MagicMock()
    task.request.retries = 0
    task.request.id = "t-lost"

    result = _execute_supplier_import(task, "erc", 8, 14, 51)

    assert result["status"] == "FAILED"
    assert "not claimable: lost" in result["error"]


def test_supplier_progress_merge_keeps_the_sibling(monkeypatch):
    written = {}

    class Cur:
        def __init__(self):
            self.calls = 0

        def execute(self, sql, params=None):
            self.calls += 1
            if sql.strip().startswith("UPDATE") and params is not None:
                written["progress"] = params[0]

        def fetchone(self):
            return {"progress_json": json.dumps({
                "phase": "import",
                "suppliers": [
                    {"code": "itlink", "status": "FAILED", "error": "feed down"},
                    {"code": "dclink", "status": "QUEUED", "job_id": 2},
                ],
            })}

    class Conn:
        def cursor(self, cursor_factory=None):
            return Cur()

        def commit(self):
            return None

        def rollback(self):
            return None

        def close(self):
            return None

    monkeypatch.setattr(
        "app.tasks.state.psycopg2.connect", lambda *a, **k: Conn(),
    )
    ok = state.merge_supplier_import_progress(60, "dclink", {
        "status": "SUCCEEDED",
        "processed": 9,
        "error": None,
        "finished_at": "2026-11-29T08:20:00+00:00",
    })

    assert ok is True
    progress = json.loads(written["progress"])
    by_code = {item["code"]: item for item in progress["suppliers"]}
    assert by_code["itlink"]["status"] == "FAILED"
    assert by_code["itlink"]["error"] == "feed down"
    assert by_code["dclink"]["status"] == "SUCCEEDED"
    assert by_code["dclink"]["processed"] == 9
    assert by_code["dclink"]["job_id"] == 2
