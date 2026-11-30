"""Catalog-sync export phase includes Rozetka, Prom.ua and Google Merchant."""
from __future__ import annotations

from datetime import datetime
from unittest.mock import MagicMock

from app.tasks import state
from app.tasks.catalog_sync import after_channel_exports, after_supplier_imports


def _running_run(**extra):
    run = {
        "id": extra.get("id", 20),
        "status": state.RUN_RUNNING,
        "trigger": extra.get("trigger", "scheduler"),
        "triggered_by_user_id": None,
        "started_at": datetime(2026, 10, 10, 1, 0, 0),
        "finished_at": None,
        "lock_token": "tok",
    }
    run.update(extra)
    return run


def _patch_orchestrator(monkeypatch, run, channels=None):
    monkeypatch.setattr(state, "load_catalog_run",
                        MagicMock(side_effect=lambda run_id: dict(run)))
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
    monkeypatch.setattr("app.tasks.catalog_sync.set_pipeline_stage",
                        lambda *a, **k: None)
    if channels is not None:
        monkeypatch.setattr(state, "resolve_enabled_channels",
                            MagicMock(return_value=channels))


def test_export_phase_includes_all_three_channels(monkeypatch):
    run = _running_run(id=21)
    channels = [
        {"id": 1, "code": "rozetka", "name": "Rozetka"},
        {"id": 2, "code": "prom", "name": "Prom.ua"},
        {"id": 19, "code": "google", "name": "Google Merchant"},
    ]
    _patch_orchestrator(monkeypatch, run, channels)
    captured = {}

    def _enqueue(sigs, run_id):
        captured["sigs"] = sigs
        captured["run_id"] = run_id

    monkeypatch.setattr("app.tasks.catalog_sync._enqueue_exports", _enqueue)

    out = after_supplier_imports(
        [{"supplier": "itlink", "status": "SUCCEEDED"}], 21,
    )

    assert out["status"] == "EXPORT_PHASE"
    assert out["channels"] == ["rozetka", "prom", "google"]
    assert captured["run_id"] == 21
    assert len(captured["sigs"]) == 3
    progress = state.merge_catalog_run_progress.call_args[0][1]
    assert progress["phase"] == "export"
    assert [e["channel"] for e in progress["exports"]] == [
        "rozetka", "prom", "google",
    ]
    assert all(e["status"] == "QUEUED" for e in progress["exports"])


def test_failed_supplier_import_does_not_start_any_export(monkeypatch):
    run = _running_run(id=22)
    _patch_orchestrator(monkeypatch, run, channels=[
        {"id": 1, "code": "rozetka", "name": "Rozetka"},
    ])
    enqueue = MagicMock()
    monkeypatch.setattr("app.tasks.catalog_sync._enqueue_exports", enqueue)

    out = after_supplier_imports(
        [{"supplier": "itlink", "status": "FAILED", "error": "boom"}], 22,
    )

    assert out["status"] == "FAILED"
    enqueue.assert_not_called()
    state.resolve_enabled_channels.assert_not_called()


def test_one_channel_failure_is_partial_and_keeps_the_error(monkeypatch):
    run = _running_run(id=23, trigger="manual")
    _patch_orchestrator(monkeypatch, run)

    out = after_channel_exports([
        {"channel": "rozetka", "status": "SUCCEEDED", "started_at": "a",
         "finished_at": "b"},
        {"channel": "prom", "status": "FAILED", "error": "401 token rejected",
         "import_id": "9", "started_at": "c", "finished_at": "d"},
        {"channel": "google", "status": "SUCCEEDED",
         "merchant_processing": "unverified"},
    ], 23)

    assert out["status"] == state.RUN_PARTIAL
    by_code = {e["channel"]: e for e in out["exports"]}
    assert by_code["prom"]["error"] == "401 token rejected"
    assert by_code["prom"]["import_id"] == "9"
    assert by_code["google"]["merchant_processing"] == "unverified"
    assert by_code["rozetka"]["status"] == "SUCCEEDED"


def test_all_enabled_channels_failed_is_failed(monkeypatch):
    run = _running_run(id=24)
    _patch_orchestrator(monkeypatch, run)
    out = after_channel_exports([
        {"channel": "prom", "status": "FAILED", "error": "timeout"},
        {"channel": "google", "status": "FAILED", "error": "no site url"},
    ], 24)
    assert out["status"] == state.RUN_FAILED
