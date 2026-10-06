"""Tests for the Prom.ua export latest/exported-products endpoints.

These are structural unit tests that verify the endpoint contracts, status codes
and response shapes without a real database -- the database layer is mocked.
"""

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture
def client():
    return TestClient(app)


def _override_admin():
    from app.api.admin.deps import require_admin
    app.dependency_overrides[require_admin] = lambda: {"id": 1, "role": "admin"}


def _clear_overrides():
    app.dependency_overrides.clear()


def _fake_channel_cur(channel_id=2):
    """Mock cursor with channel row as first fetch, then None elsewhere."""
    cur = MagicMock(spec_set=["fetchone", "fetchall", "execute", "close",
                              "__enter__", "__exit__"])
    cur.fetchone.side_effect = [
        {"id": channel_id, "code": "prom", "name": "Prom.ua", "is_enabled": True},
        None,  # sync_runs row (no export)
    ]
    cur.fetchall.return_value = []
    conn = MagicMock()
    return conn, cur


# ── latest export ─────────────────────────────────────────────────────


def test_latest_export_no_runs(client):
    """No successful export -> last_export: null."""
    _override_admin()
    try:
        conn, cur = _fake_channel_cur()
        with patch("app.api.admin.export.admin_cursor",
                   return_value=(conn, cur)):
            resp = client.get(
                "/api/v1/admin/export/channels/prom/export/latest")
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["last_export"] is None
    finally:
        _clear_overrides()


def test_latest_export_with_run(client):
    """Successful export run -> last_export populated."""
    _override_admin()
    try:
        cur = MagicMock(spec_set=["fetchone", "fetchall", "execute", "close",
                                  "__enter__", "__exit__"])
        cur.fetchone.side_effect = [
            {"id": 2, "code": "prom", "name": "Prom.ua", "is_enabled": True},
            {  # sync_runs row
                "id": 42, "run_type": "EXPORT", "status": "SUCCEEDED",
                "total_count": 5424, "processed_count": 5424,
                "created_count": 5400, "failed_count": 0, "skipped_count": 400,
                "progress_json": None,
                "started_at": "2026-10-06T10:00:00",
                "finished_at": "2026-10-06T10:42:00",
                "created_at": "2026-10-06T09:59:00",
            },
        ]
        conn = MagicMock()
        with patch("app.api.admin.export.admin_cursor",
                   return_value=(conn, cur)):
            resp = client.get(
                "/api/v1/admin/export/channels/prom/export/latest")
        assert resp.status_code == 200
        data = resp.json()
        last = data["last_export"]
        assert last is not None
        assert last["run_id"] == 42
        assert last["product_count"] == 5424
        assert last["status"] == "SUCCEEDED"
        assert last["duration_seconds"] == 2520
        assert "feed_exists" in data
        assert isinstance(data["feed_exists"], bool)
        # feed_url is either a string or None depending on the test environment
        assert isinstance(data.get("feed_url"), (str, type(None)))
    finally:
        _clear_overrides()


# ── exported-products ─────────────────────────────────────────────────


def test_exported_products_empty(client):
    """No exportable products -> empty items list."""
    _override_admin()
    try:
        cur = MagicMock(spec_set=["fetchone", "fetchall", "execute", "close",
                                  "__enter__", "__exit__"])
        cur.fetchone.side_effect = [
            {"id": 2, "code": "prom", "name": "Prom.ua"},
            {"c": 0},
        ]
        cur.fetchall.return_value = []
        conn = MagicMock()
        with patch("app.api.admin.export.admin_cursor",
                   return_value=(conn, cur)):
            resp = client.get(
                "/api/v1/admin/export/channels/prom/export/exported-products")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 0
        assert data["items"] == []
    finally:
        _clear_overrides()


def test_exported_products_requires_auth(client):
    """Unauthenticated request -> 401."""
    resp = client.get(
        "/api/v1/admin/export/channels/prom/export/exported-products")
    assert resp.status_code == 401


# ── Edge cases (tested against real DB) ───────────────────────────────


