"""Tests for the admin order detail endpoint (GET /api/v1/admin/orders/{order_id}).

Covers:
- an authenticated admin receives the order with the delivery snapshot
  (``city_name`` + ``city_ref``) and the stored payment method
- ``city_name`` is NULL-safe for legacy orders created before the column existed
- unauthenticated requests are rejected (401)
- a non-existent order returns 404

NOTE: the endpoint runs through TestClient and opens its own DB connection, so
the fixture COMMITs created rows to make them visible across connections and
cleans up explicitly in teardown (see test_admin_order_delete.py convention).
"""
import hashlib
import uuid

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _create_admin(cur, email: str, token: str) -> int:
    cur.execute(
        "INSERT INTO users (email, password_hash, full_name, role, status, created_at, updated_at) "
        "VALUES (%s, 'hash', 'Admin', 'ADMIN', 'ACTIVE', NOW(), NOW()) RETURNING id",
        (email,),
    )
    admin_id = cur.fetchone()[0]
    th = hashlib.sha256(token.encode()).hexdigest()
    cur.execute(
        "INSERT INTO sessions (user_id, token_hash, expires_at, created_at, updated_at) "
        "VALUES (%s, %s, NOW() + INTERVAL '1 day', NOW(), NOW())",
        (admin_id, th),
    )
    return admin_id


def _create_order(cur, number: str, **extra) -> int:
    """Insert one order. ``extra`` may override any of the optional columns."""
    cols = {
        "buyer_name": "Buyer",
        "email": "buyer@example.com",
        "phone": "+380501112233",
        "status": "PENDING",
        "total_amount": 20000,
        "subtotal_amount": 20000,
        "shipping_amount": 0,
        "payment_status": "pending",
    }
    cols.update(extra)
    names = ["number"] + list(cols)
    values = [number] + list(cols.values())
    placeholders = ", ".join(["%s"] * len(names))
    cur.execute(
        f"INSERT INTO orders ({', '.join(names)}, created_at, updated_at) "
        f"VALUES ({placeholders}, NOW(), NOW()) RETURNING id",
        values,
    )
    return cur.fetchone()[0]


@pytest.fixture
def order_detail_fixture(db_connection):
    """Admin user + session + one order with a delivery snapshot and COMMIT."""
    cur = db_connection.cursor()
    admin_email = _unique("admin") + "@example.com"
    admin_token = _unique("detail-admin-token")
    order_number = _unique("GDT-DETAIL")
    admin_id = None
    order_id = None
    try:
        admin_id = _create_admin(cur, admin_email, admin_token)
        order_id = _create_order(
            cur,
            order_number,
            city_ref="cities-123",
            city_name="Київ",
            warehouse_ref="branches-456",
            warehouse_number="Відділення №1",
            delivery_address="№1, вул. Хрещатик",
            payment_method="cod",
        )
        db_connection.commit()
        yield {
            "order_id": order_id,
            "order_number": order_number,
            "admin_token": admin_token,
            "admin_email": admin_email,
        }
    finally:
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


def test_admin_order_detail_includes_delivery_and_payment_method(order_detail_fixture):
    oid = order_detail_fixture["order_id"]
    resp = client.get(f"/api/v1/admin/orders/{oid}", headers=_auth(order_detail_fixture["admin_token"]))
    assert resp.status_code == 200, resp.text
    order = resp.json()["order"]
    assert order["city_name"] == "Київ"
    assert order["city_ref"] == "cities-123"
    assert order["warehouse_number"] == "Відділення №1"
    assert order["payment_method"] == "cod"


def test_admin_order_detail_tolerates_missing_city_name(db_connection, order_detail_fixture):
    """Legacy orders created before the city_name column existed must not break."""
    oid = order_detail_fixture["order_id"]
    cur = db_connection.cursor()
    try:
        cur.execute("UPDATE orders SET city_name = NULL WHERE id = %s", (oid,))
        db_connection.commit()

        resp = client.get(f"/api/v1/admin/orders/{oid}", headers=_auth(order_detail_fixture["admin_token"]))
        assert resp.status_code == 200, resp.text
        assert resp.json()["order"]["city_name"] is None
    finally:
        cur.close()


def test_admin_order_detail_requires_authentication(order_detail_fixture):
    oid = order_detail_fixture["order_id"]
    resp = client.get(f"/api/v1/admin/orders/{oid}")
    assert resp.status_code == 401, resp.text


def test_admin_order_detail_unknown_order_returns_404(order_detail_fixture):
    resp = client.get("/api/v1/admin/orders/999999", headers=_auth(order_detail_fixture["admin_token"]))
    assert resp.status_code == 404, resp.text