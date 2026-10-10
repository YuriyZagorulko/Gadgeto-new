"""Prom.ua cabinet import via the documented Public API (mocked HTTP)."""
from __future__ import annotations

import json

import httpx
import pytest

from app.channels.prom.client import (
    PromApiAuthError,
    PromApiClient,
    PromApiError,
    PromApiRateLimitError,
    PromApiTimeoutError,
    redact_secrets,
)
from app.channels.prom.import_job import (
    classify_import_status,
    parse_import_id,
    public_feed_url,
    run_prom_cabinet_import,
    trigger_and_watch_import,
)


@pytest.fixture(autouse=True)
def _pipeline_active(monkeypatch):
    monkeypatch.setattr(
        "app.deploy.pipeline_guard.assert_pipeline_run_active",
        lambda run_id: (True, "ok"),
    )


class _FakeResponse:
    def __init__(self, status_code, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        if text:
            self.text = text
        elif payload is None:
            self.text = ""
        else:
            self.text = json.dumps(payload)

    def json(self):
        if self._payload is None:
            raise ValueError("No JSON")
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                "error", request=httpx.Request("GET", "https://x"),
                response=httpx.Response(self.status_code),
            )


class _FakeAsyncClient:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def request(self, method, url, headers=None, json=None, params=None):
        self.calls.append({
            "method": method, "url": url, "headers": headers,
            "json": json, "params": params,
        })
        return self.handler(method, url, json)


def _install_http(monkeypatch, handler):
    fake = _FakeAsyncClient(handler)

    class _Factory:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return fake

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr("app.channels.prom.client.httpx.AsyncClient", _Factory)
    return fake


@pytest.mark.unit
def test_parse_import_id_shapes():
    assert parse_import_id({"id": 77}) == "77"
    assert parse_import_id({"import_id": "abc"}) == "abc"
    assert parse_import_id({"data": {"id": 3}}) == "3"
    assert parse_import_id({}) is None
    assert parse_import_id("nope-not-a-dict") == "nope-not-a-dict"


@pytest.mark.unit
def test_classify_import_status():
    assert classify_import_status({"status": "success"}) == "succeeded"
    assert classify_import_status({"state": "failed"}) == "failed"
    assert classify_import_status({"status": "in_progress"}) == "running"
    assert classify_import_status({"status": "mystery"}) == "running"


@pytest.mark.unit
def test_public_feed_url_override(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "PROM_FEED_PUBLIC_URL",
                        "https://gadgeto.com.ua/static/exports/prom.xml")
    assert public_feed_url("https://ignored.example") == (
        "https://gadgeto.com.ua/static/exports/prom.xml"
    )


@pytest.mark.unit
def test_public_feed_url_from_base(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "PROM_FEED_PUBLIC_URL", "")
    assert public_feed_url("https://gadgeto.com.ua") == (
        "https://gadgeto.com.ua/static/exports/prom.xml"
    )


@pytest.mark.unit
def test_redact_secrets_strips_bearer():
    assert "[redacted]" in redact_secrets("Bearer super-secret-token-value")
    assert "super-secret-token-value" not in redact_secrets(
        "Authorization: Bearer super-secret-token-value"
    )


@pytest.mark.asyncio
async def test_import_url_then_poll_success(monkeypatch):
    monkeypatch.setattr(
        "app.core.config.settings.PROM_TOKEN", "test-token",
    )
    responses = [
        _FakeResponse(200, {"id": 101, "status": "pending"}),
        _FakeResponse(200, {"id": 101, "status": "success"}),
    ]

    def handler(method, url, body):
        return responses.pop(0)

    fake = _install_http(monkeypatch, handler)
    client = PromApiClient(token="test-token")
    out = await trigger_and_watch_import(
        "https://gadgeto.com.ua/static/exports/prom.xml",
        poll_interval=0, timeout=30, sleep=lambda _: None, client=client,
    )
    assert out["status"] == "SUCCEEDED"
    assert out["import_id"] == "101"
    assert fake.calls[0]["method"] == "POST"
    assert fake.calls[0]["url"].endswith("/products/import_url")
    assert fake.calls[0]["json"] == {
        "url": "https://gadgeto.com.ua/static/exports/prom.xml",
    }
    assert fake.calls[0]["headers"]["Authorization"] == "Bearer test-token"
    assert fake.calls[1]["method"] == "GET"
    assert fake.calls[1]["url"].endswith("/products/import/status/101")


@pytest.mark.asyncio
async def test_import_status_failed_is_failed(monkeypatch):
    monkeypatch.setattr("app.core.config.settings.PROM_TOKEN", "t")
    responses = [
        _FakeResponse(200, {"id": 5}),
        _FakeResponse(200, {"id": 5, "status": "error", "error": "bad yml"}),
    ]
    _install_http(monkeypatch, lambda *a: responses.pop(0))
    out = await trigger_and_watch_import(
        "https://gadgeto.com.ua/static/exports/prom.xml",
        poll_interval=0, timeout=30, sleep=lambda _: None,
        client=PromApiClient(token="t"),
    )
    assert out["status"] == "FAILED"
    assert out["import_id"] == "5"
    assert "bad yml" in out["error"]


@pytest.mark.asyncio
async def test_import_auth_error(monkeypatch):
    _install_http(monkeypatch, lambda *a: _FakeResponse(401, text="no"))
    with pytest.raises(PromApiAuthError):
        await trigger_and_watch_import(
            "https://gadgeto.com.ua/static/exports/prom.xml",
            client=PromApiClient(token="bad"),
            sleep=lambda _: None,
        )


@pytest.mark.asyncio
async def test_import_rate_limit(monkeypatch):
    _install_http(monkeypatch, lambda *a: _FakeResponse(429, text="slow"))
    with pytest.raises(PromApiRateLimitError):
        await trigger_and_watch_import(
            "https://gadgeto.com.ua/static/exports/prom.xml",
            client=PromApiClient(token="t"),
            sleep=lambda _: None,
        )


@pytest.mark.asyncio
async def test_import_timeout(monkeypatch):
    def handler(*a):
        raise httpx.TimeoutException("slow")

    _install_http(monkeypatch, handler)
    with pytest.raises(PromApiTimeoutError):
        await trigger_and_watch_import(
            "https://gadgeto.com.ua/static/exports/prom.xml",
            client=PromApiClient(token="t"),
            sleep=lambda _: None,
        )


@pytest.mark.asyncio
async def test_invalid_json_is_safe(monkeypatch):
    _install_http(
        monkeypatch,
        lambda *a: _FakeResponse(200, payload=None, text="<html>nope"),
    )
    with pytest.raises(PromApiError, match="Invalid JSON"):
        await trigger_and_watch_import(
            "https://gadgeto.com.ua/static/exports/prom.xml",
            client=PromApiClient(token="t"),
            sleep=lambda _: None,
        )


@pytest.mark.asyncio
async def test_missing_job_id_is_error(monkeypatch):
    _install_http(monkeypatch, lambda *a: _FakeResponse(200, {"status": "ok"}))
    with pytest.raises(PromApiError, match="job id"):
        await trigger_and_watch_import(
            "https://gadgeto.com.ua/static/exports/prom.xml",
            client=PromApiClient(token="t"),
            sleep=lambda _: None,
        )


@pytest.mark.unit
def test_run_prom_cabinet_import_maps_auth(monkeypatch):
    async def _boom(*a, **k):
        raise PromApiAuthError("Prom.ua auth failed (token rejected).")

    monkeypatch.setattr(
        "app.channels.prom.import_job.trigger_and_watch_import", _boom,
    )
    out = run_prom_cabinet_import("https://gadgeto.com.ua/static/exports/prom.xml")
    assert out["status"] == "FAILED"
    assert out["error_type"] == "auth"
    assert "token rejected" in out["error"]


@pytest.mark.unit
def test_export_channel_calls_prom_import(monkeypatch):
    from app.tasks import channel_export

    monkeypatch.setattr(
        channel_export.state, "get_channel_by_code",
        lambda code: {"id": 2, "code": "prom", "name": "Prom.ua",
                      "is_enabled": True},
    )
    monkeypatch.setattr(channel_export.state, "export_public_base_url",
                        lambda: "https://gadgeto.com.ua")
    monkeypatch.setattr(channel_export.state, "append_run_log", lambda *a, **k: None)
    monkeypatch.setattr(channel_export.state, "touch_catalog_run", lambda *a, **k: None)
    monkeypatch.setattr(
        channel_export.state, "merge_channel_export_progress", lambda *a, **k: True)
    monkeypatch.setattr(channel_export, "_record_feed_run", lambda *a, **k: 3)
    monkeypatch.setattr(
        "app.channels.prom.feed.generate_feed",
        lambda **k: {
            "product_count": 10, "path": "static/exports/prom.xml",
            "url": "https://gadgeto.com.ua/static/exports/prom.xml",
        },
    )
    seen = {}

    def fake_publish(code, feed, run_id=0):
        seen["code"] = code
        seen["url"] = feed.get("url")
        return {"status": "SUCCEEDED", "import_id": "88"}

    monkeypatch.setattr(channel_export, "_publish_feed_channel", fake_publish)
    result = channel_export._execute_channel_export("prom", run_id=4)
    assert result["status"] == "SUCCEEDED"
    assert seen["code"] == "prom"
    assert seen["url"].endswith("/static/exports/prom.xml")
    assert result["import_id"] == "88"


@pytest.mark.unit
def test_duplicate_channel_export_is_rejected(monkeypatch):
    from app.tasks import channel_export

    class _Held:
        def acquire(self, token, timeout):
            return False

        def release(self, token):
            return False

    monkeypatch.setattr(channel_export, "ChannelExportLock", lambda code: _Held())
    monkeypatch.setattr(
        channel_export.state, "get_channel_by_code",
        lambda code: {"id": 2, "code": "prom", "name": "Prom.ua",
                      "is_enabled": True},
    )
    monkeypatch.setattr(channel_export.state, "append_run_log", lambda *a, **k: None)
    monkeypatch.setattr(
        channel_export.state, "merge_channel_export_progress", lambda *a, **k: True)
    generated = []
    monkeypatch.setattr(
        "app.channels.prom.feed.generate_feed",
        lambda **k: generated.append(1) or {"product_count": 1},
    )
    result = channel_export._execute_channel_export("prom", run_id=5)
    assert result["status"] == "FAILED"
    assert "уже виконується" in result["error"]
    assert generated == []


@pytest.mark.unit
def test_prom_publish_failure_does_not_look_like_success(monkeypatch):
    from app.tasks import channel_export

    monkeypatch.setattr(
        channel_export.state, "get_channel_by_code",
        lambda code: {"id": 2, "code": "prom", "name": "Prom.ua",
                      "is_enabled": True},
    )
    monkeypatch.setattr(channel_export.state, "export_public_base_url",
                        lambda: "https://gadgeto.com.ua")
    monkeypatch.setattr(channel_export.state, "append_run_log", lambda *a, **k: None)
    monkeypatch.setattr(channel_export.state, "touch_catalog_run", lambda *a, **k: None)
    monkeypatch.setattr(
        channel_export.state, "merge_channel_export_progress", lambda *a, **k: True)
    monkeypatch.setattr(channel_export, "_record_feed_run", lambda *a, **k: 1)
    monkeypatch.setattr(
        "app.channels.prom.feed.generate_feed",
        lambda **k: {"product_count": 9, "path": "static/exports/prom.xml",
                     "url": "https://gadgeto.com.ua/static/exports/prom.xml"},
    )
    monkeypatch.setattr(
        channel_export, "_publish_feed_channel",
        lambda *a, **k: {"status": "FAILED", "error": "Prom.ua auth failed"},
    )
    result = channel_export._execute_channel_export("prom", run_id=6)
    assert result["status"] == "FAILED"
    assert "auth failed" in result["error"]
