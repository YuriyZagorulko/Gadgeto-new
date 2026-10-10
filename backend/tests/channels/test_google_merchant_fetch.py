"""Optional Google Merchant datasources.fetch (mocked HTTP)."""
from __future__ import annotations

import httpx
import pytest

from app.channels.google.merchant_fetch import (
    fetch_merchant_datasource,
    is_merchant_api_configured,
)


@pytest.fixture(autouse=True)
def _pipeline_active(monkeypatch):
    monkeypatch.setattr(
        "app.deploy.pipeline_guard.assert_pipeline_run_active",
        lambda run_id: (True, "ok"),
    )


@pytest.mark.unit
def test_not_configured_by_default(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "GOOGLE_MERCHANT_ACCOUNT_ID", "")
    monkeypatch.setattr(settings, "GOOGLE_MERCHANT_DATASOURCE_ID", "")
    monkeypatch.setattr(settings, "GOOGLE_MERCHANT_ACCESS_TOKEN", "")
    assert is_merchant_api_configured() is False
    out = fetch_merchant_datasource()
    assert out["status"] == "not_configured"
    assert out["merchant_processing"] == "unverified"


@pytest.mark.unit
def test_fetch_accepted(monkeypatch):
    def poster(url, headers):
        assert ":fetch" in url
        assert "accounts/123" in url
        assert "dataSources/ds1" in url
        assert headers["Authorization"].startswith("Bearer ")
        assert "real-token" not in url
        return 200, {"name": "accounts/123/dataSources/ds1"}, "{}"

    out = fetch_merchant_datasource(
        account_id="123", datasource_id="ds1", access_token="real-token",
        http_post=poster,
    )
    assert out["status"] == "fetch_accepted"
    assert out["merchant_processing"] == "fetch_accepted"


@pytest.mark.unit
def test_fetch_already_in_progress_is_accepted():
    out = fetch_merchant_datasource(
        account_id="1", datasource_id="2", access_token="t",
        http_post=lambda url, headers: (409, {"error": "busy"}, "busy"),
    )
    assert out["status"] == "fetch_accepted"


@pytest.mark.unit
def test_fetch_auth_failure():
    out = fetch_merchant_datasource(
        account_id="1", datasource_id="2", access_token="t",
        http_post=lambda url, headers: (401, None, "denied"),
    )
    assert out["status"] == "fetch_failed"
    assert out["error_type"] == "auth"
    assert "401" in out["error"]


@pytest.mark.unit
def test_fetch_rate_limit():
    out = fetch_merchant_datasource(
        account_id="1", datasource_id="2", access_token="t",
        http_post=lambda url, headers: (429, None, "slow"),
    )
    assert out["error_type"] == "rate_limit"


@pytest.mark.unit
def test_fetch_timeout():
    def poster(url, headers):
        raise httpx.TimeoutException("nope")

    out = fetch_merchant_datasource(
        account_id="1", datasource_id="2", access_token="t", http_post=poster,
    )
    assert out["status"] == "fetch_failed"
    assert out["error_type"] == "timeout"


@pytest.mark.unit
def test_error_text_does_not_echo_token():
    out = fetch_merchant_datasource(
        account_id="1", datasource_id="2", access_token="super-secret",
        http_post=lambda url, headers: (
            500, None, "Bearer super-secret exploded",
        ),
    )
    assert "super-secret" not in out["error"]
    assert "[redacted]" in out["error"]


@pytest.mark.unit
def test_export_channel_google_unverified_processing(monkeypatch):
    from app.tasks import channel_export

    monkeypatch.setattr(
        channel_export.state, "get_channel_by_code",
        lambda code: {"id": 19, "code": "google", "name": "Google Merchant",
                      "is_enabled": True},
    )
    monkeypatch.setattr(channel_export.state, "export_public_base_url",
                        lambda: "https://gadgeto.com.ua")
    monkeypatch.setattr(channel_export.state, "append_run_log", lambda *a, **k: None)
    monkeypatch.setattr(channel_export.state, "touch_catalog_run", lambda *a, **k: None)
    monkeypatch.setattr(
        channel_export.state, "merge_channel_export_progress", lambda *a, **k: True)
    monkeypatch.setattr(channel_export, "_record_feed_run", lambda *a, **k: 4)
    monkeypatch.setattr(
        "app.channels.google.feed.generate_feed",
        lambda **k: {
            "item_count": 12, "path": "static/exports/google-merchant.xml",
            "url": "https://gadgeto.com.ua/static/exports/google-merchant.xml",
            "stats": {"exported": 12},
        },
    )
    monkeypatch.setattr(
        channel_export, "_publish_feed_channel",
        lambda *a, **k: {
            "status": "not_configured",
            "merchant_processing": "unverified",
        },
    )
    result = channel_export._execute_channel_export("google", run_id=8)
    assert result["status"] == "SUCCEEDED"
    assert result["merchant_processing"] == "unverified"
    assert result["products"] == 12


@pytest.mark.unit
def test_export_channel_google_fetch_failure(monkeypatch):
    from app.tasks import channel_export

    monkeypatch.setattr(
        channel_export.state, "get_channel_by_code",
        lambda code: {"id": 19, "code": "google", "name": "Google Merchant",
                      "is_enabled": True},
    )
    monkeypatch.setattr(channel_export.state, "export_public_base_url",
                        lambda: "https://gadgeto.com.ua")
    monkeypatch.setattr(channel_export.state, "append_run_log", lambda *a, **k: None)
    monkeypatch.setattr(channel_export.state, "touch_catalog_run", lambda *a, **k: None)
    monkeypatch.setattr(
        channel_export.state, "merge_channel_export_progress", lambda *a, **k: True)
    monkeypatch.setattr(channel_export, "_record_feed_run", lambda *a, **k: 5)
    monkeypatch.setattr(
        "app.channels.google.feed.generate_feed",
        lambda **k: {"item_count": 3, "path": "x", "url": "https://x/f.xml",
                     "stats": {}},
    )
    monkeypatch.setattr(
        channel_export, "_publish_feed_channel",
        lambda *a, **k: {
            "status": "fetch_failed",
            "merchant_processing": "fetch_failed",
            "error": "Google Merchant fetch HTTP 401",
        },
    )
    result = channel_export._execute_channel_export("google", run_id=9)
    assert result["status"] == "FAILED"
    assert "401" in result["error"]
