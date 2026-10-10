"""Prom.ua feed export via the unified channel-export task.

``export_channel("prom", run_id)`` must regenerate the YML feed — the same
entry point the catalog-sync orchestrator (and the admin manual button) uses
for Rozetka.  Feed generation itself is mocked: the unit under test is the
branching and the run-log/result contract, not the XML builder.
"""
from unittest.mock import patch

import pytest


@pytest.fixture
def fake_channel(monkeypatch):
    monkeypatch.setattr(
        "app.tasks.channel_export.state.get_channel_by_code",
        lambda code: {"id": 2, "code": "prom", "name": "Prom.ua",
                      "is_enabled": True},
    )
    monkeypatch.setattr(
        "app.deploy.pipeline_guard.assert_pipeline_run_active",
        lambda run_id: (True, "ok"),
    )


def test_export_channel_prom_generates_feed(fake_channel, monkeypatch):
    """The prom branch calls generate_feed and reports SUCCEEDED."""
    from app.tasks import channel_export

    generated = {}

    def fake_generate_feed(*args, **kwargs):
        generated.update(kwargs)
        return {"product_count": 5424, "categories_count": 44,
                "path": "static/exports/prom.xml"}

    monkeypatch.setattr("app.channels.prom.feed.generate_feed",
                        fake_generate_feed)
    monkeypatch.setattr(
        "app.tasks.channel_export.state.export_public_base_url",
        lambda: "https://example.com",
    )
    monkeypatch.setattr(
        "app.tasks.channel_export.state.append_run_log", lambda *a, **k: None)
    monkeypatch.setattr(
        "app.tasks.channel_export.state.touch_catalog_run", lambda *a, **k: None)
    monkeypatch.setattr(
        channel_export, "_publish_feed_channel",
        lambda code, feed, run_id=0: {"status": "SUCCEEDED", "import_id": "42"},
    )
    monkeypatch.setattr(channel_export, "_record_feed_run", lambda *a, **k: 11)
    monkeypatch.setattr(
        channel_export.state, "merge_channel_export_progress", lambda *a, **k: True)

    result = channel_export._execute_channel_export("prom", run_id=7)

    assert result["channel"] == "prom"
    assert result["status"] == "SUCCEEDED"
    assert result["products"] == 5424
    assert result["feed_path"] == "static/exports/prom.xml"
    assert result["import_id"] == "42"
    assert generated["public_base_url"] == "https://example.com"


def test_export_channel_prom_failure_is_isolated(fake_channel, monkeypatch):
    """A feed-generation failure returns FAILED instead of raising."""
    from app.tasks import channel_export

    monkeypatch.setattr(
        "app.channels.prom.feed.generate_feed",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db down")),
    )
    monkeypatch.setattr(
        "app.tasks.channel_export.state.export_public_base_url",
        lambda: "",
    )
    logged = []
    monkeypatch.setattr(
        "app.tasks.channel_export.state.append_run_log",
        lambda rid, level, msg: logged.append((level, msg)))
    monkeypatch.setattr(
        "app.tasks.channel_export.state.touch_catalog_run", lambda *a, **k: None)
    monkeypatch.setattr(channel_export, "_record_feed_run", lambda *a, **k: None)
    monkeypatch.setattr(
        channel_export.state, "merge_channel_export_progress", lambda *a, **k: True)

    result = channel_export._execute_channel_export("prom", run_id=7)

    assert result["status"] == "FAILED"
    assert "db down" in result["error"]
    assert any(lvl == "ERROR" for lvl, _ in logged)


def test_rozetka_path_not_feeded(fake_channel, monkeypatch):
    """Rozetka must NOT take the feed branch (still the per-product engine)."""
    from app.tasks import channel_export

    assert "rozetka" not in channel_export.FEED_CHANNEL_CODES
    assert "prom" in channel_export.FEED_CHANNEL_CODES


def test_no_prom_entries_in_beat_schedule():
    """Beat schedule must contain NO hard-coded Prom.ua crons."""
    from app.tasks.celery_app import build_beat_schedule

    sched = build_beat_schedule()
    assert "prom-feed-refresh" not in sched
    assert "prom-stock-push" not in sched
    for entry in sched.values():
        assert not entry["task"].startswith("app.tasks.prom")