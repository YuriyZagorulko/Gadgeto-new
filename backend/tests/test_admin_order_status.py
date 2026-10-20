"""Tests for admin order status update (PATCH /api/v1/admin/orders/{order_id}/status).

Covers:
- authenticated admin can change an order's status and gets the new status back
- the status change is persisted and recorded as an order_events row
- invalid status returns 400
- unauthenticated request returns 401
- non-existent order returns 404

NOTE: endpoints run through TestClient and open their own DB connections, so the
fixture COMMITs created rows to make them visible across connections and cleans
up explicitly in teardown (see test_admin_order_delete.py convention).
"""
import hashlib
import uuid

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


@pytest.fixture
def order_status_fixture(db_connection):
    """Create product + admin user + session + a PENDING order and COMMIT."""
    cur = db_connection.cursor()
    try:
        admin_email = _unique("admin") + "@example.com"
        admin_token = _unique("admin-token")
        order_number = _unique("GDT-STAT")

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
            "INSERT INTO orders (number, buyer_name, email, phone, status, total_amount, "
            "subtotal_amount, shipping_amount, payment_status, created_at, updated_at) "
            "VALUES (%s, 'Buyer', 'buyer@example.com', '+380501112233', 'PENDING', 20000, "
            "20000, 0, 'pending', NOW(), NOW()) RETURNING id",
            (order_number,),
        )
        order_id = cur.fetchone()[0]
        db_connection.commit()

        yield {
            "order_id": order_id,
            "order_number": order_number,
            "admin_token": admin_token,
            "admin_email": admin_email,
        }
    finally:
        # Best-effort cleanup of committed rows.
        try:
            cur.execute("DELETE FROM order_events WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM order_items WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM payments WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM orders WHERE id = %s", (order_id,))
            cur.execute("DELETE FROM sessions WHERE user_id = %s", (admin_id,))
            cur.execute("DELETE FROM users WHERE id = %s", (admin_id,))
            db_connection.commit()
        except Exception:
            db_connection.rollback()
        finally:
            cur.close()


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_admin_can_change_order_status(db_connection, order_status_fixture):
    oid = order_status_fixture["order_id"]
    token = order_status_fixture["admin_token"]

    resp = client.patch(
        f"/api/v1/admin/orders/{oid}/status",
        json={"status": "PROCESSING"},
        headers=_auth(token),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["status"] == "PROCESSING"

    cur = db_connection.cursor()
    try:
        cur.execute("SELECT status FROM orders WHERE id = %s", (oid,))
        assert cur.fetchone()[0] == "PROCESSING"

        cur.execute(
            "SELECT event, actor, payload_json FROM order_events WHERE order_id = %s "
            "ORDER BY id DESC LIMIT 1",
            (oid,),
        )
        event = cur.fetchone()
        assert event is not None
        assert event[0] == "status_changed"
        assert event[1] == order_status_fixture["admin_email"]
        assert '"to": "PROCESSING"' in event[2]
    finally:
        cur.close()


def test_status_change_event_sets_updated_at(db_connection, order_status_fixture):
    """Regression: order_events.updated_at is NOT NULL, so the INSERT that
    records the status change must populate it — otherwise the endpoint
    fails with a NOT NULL violation and returns 500."""
    oid = order_status_fixture["order_id"]
    token = order_status_fixture["admin_token"]

    resp = client.patch(
        f"/api/v1/admin/orders/{oid}/status",
        json={"status": "SHIPPED"},
        headers=_auth(token),
    )
    assert resp.status_code == 200, resp.text

    cur = db_connection.cursor()
    try:
        cur.execute(
            "SELECT created_at, updated_at FROM order_events "
            "WHERE order_id = %s AND event = 'status_changed' ORDER BY id DESC LIMIT 1",
            (oid,),
        )
        row = cur.fetchone()
        assert row is not None
        assert row[0] is not None
        assert row[1] is not None
    finally:
        cur.close()


def test_invalid_status_returns_400(db_connection, order_status_fixture):
    oid = order_status_fixture["order_id"]
    token = order_status_fixture["admin_token"]

    resp = client.patch(
        f"/api/v1/admin/orders/{oid}/status",
        json={"status": "NOT_A_STATUS"},
        headers=_auth(token),
    )
    assert resp.status_code == 400, resp.text


def test_unauthenticated_returns_401(db_connection, order_status_fixture):
    oid = order_status_fixture["order_id"]

    resp = client.patch(
        f"/api/v1/admin/orders/{oid}/status",
        json={"status": "PROCESSING"},
    )
    assert resp.status_code == 401, resp.text


def test_nonexistent_order_returns_404(db_connection, order_status_fixture):
    token = order_status_fixture["admin_token"]

    resp = client.patch(
        "/api/v1/admin/orders/999999/status",
        json={"status": "PROCESSING"},
        headers=_auth(token),
    )
    assert resp.status_code == 404, resp.text
