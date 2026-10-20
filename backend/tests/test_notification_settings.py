"""Admin notification settings API tests."""
import hashlib
import json
import uuid

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.notification_settings import NOTIFICATION_SETTINGS_KEY

client = TestClient(app)


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


@pytest.fixture
def admin_notification_fixture(db_connection):
    cur = db_connection.cursor()
    admin_email = _unique("admin") + "@example.com"
    admin_token = _unique("notif-admin-token")
    admin_id = None
    try:
        cur.execute(
            "INSERT INTO users (email, password_hash, full_name, role, status, created_at, updated_at) "
            "VALUES (%s, 'hash', 'Admin', 'ADMIN', 'ACTIVE', NOW(), NOW()) RETURNING id",
            (admin_email,),
        )
        admin_id = cur.fetchone()[0]
        th = hashlib.sha256(admin_token.encode()).hexdigest()
        cur.execute(
            "INSERT INTO sessions (user_id, token_hash, expires_at, created_at, updated_at) "
            "VALUES (%s, %s, NOW() + INTERVAL '1 day', NOW(), NOW())",
            (admin_id, th),
        )
        cur.execute(
            "DELETE FROM settings WHERE key = %s",
            (NOTIFICATION_SETTINGS_KEY,),
        )
        db_connection.commit()
        yield {"admin_token": admin_token, "admin_email": admin_email}
    finally:
        try:
            cur.execute("DELETE FROM settings WHERE key = %s", (NOTIFICATION_SETTINGS_KEY,))
            cur.execute("DELETE FROM sessions WHERE user_id = %s", (admin_id,))
            cur.execute("DELETE FROM users WHERE id = %s", (admin_id,))
            db_connection.commit()
        except Exception:
            db_connection.rollback()
        finally:
            cur.close()


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_get_notification_settings_defaults(admin_notification_fixture):
    resp = client.get(
        "/api/v1/admin/notifications/settings",
        headers=_auth(admin_notification_fixture["admin_token"]),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["events"]["new_order"]["enabled"] is False
    assert body["recipients"] == []


def test_update_notification_settings_persists(admin_notification_fixture, db_connection):
    token = admin_notification_fixture["admin_token"]
    payload = {
        "events": {"new_order": {"enabled": True}},
        "recipients": ["Ops@Example.COM", "ops2@example.com"],
    }
    resp = client.put(
        "/api/v1/admin/notifications/settings",
        json=payload,
        headers=_auth(token),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["events"]["new_order"]["enabled"] is True
    assert body["recipients"] == ["ops@example.com", "ops2@example.com"]

    cur = db_connection.cursor()
    try:
        cur.execute("SELECT value FROM settings WHERE key = %s", (NOTIFICATION_SETTINGS_KEY,))
        row = cur.fetchone()
        stored = json.loads(row[0])
        assert stored["recipients"] == ["ops@example.com", "ops2@example.com"]
    finally:
        cur.close()


def test_duplicate_recipient_rejected(admin_notification_fixture):
    resp = client.put(
        "/api/v1/admin/notifications/settings",
        json={
            "events": {"new_order": {"enabled": True}},
            "recipients": ["a@example.com", "A@example.com"],
        },
        headers=_auth(admin_notification_fixture["admin_token"]),
    )
    assert resp.status_code == 422, resp.text


def test_invalid_email_rejected(admin_notification_fixture):
    resp = client.put(
        "/api/v1/admin/notifications/settings",
        json={
            "events": {"new_order": {"enabled": True}},
            "recipients": ["not-an-email"],
        },
        headers=_auth(admin_notification_fixture["admin_token"]),
    )
    assert resp.status_code == 422, resp.text


def test_notification_settings_requires_auth():
    resp = client.get("/api/v1/admin/notifications/settings")
    assert resp.status_code == 401, resp.text
