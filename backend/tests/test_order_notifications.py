"""New order admin notification task and checkout integration tests."""
from __future__ import annotations

import hashlib
import json
import uuid
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.notification_settings import NOTIFICATION_SETTINGS_KEY
from app.tasks.order_notifications import run_new_order_notifications

client = TestClient(app)


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


@pytest.fixture
def checkout_notification_setup(db_connection):
    cur = db_connection.cursor()
    slug = _unique("notif-product")
    session_token = _unique("notif-cart")
    token = _unique("notif-token")
    email = _unique("notif") + "@example.com"
    try:
        cur.execute(
            "INSERT INTO products (name, slug, price, currency, stock_qty, status, is_active, is_visible,"
            " created_at, updated_at) "
            "VALUES ('Notif Product', %s, 15000, 'UAH', 10, 'PUBLISHED', true, true, NOW(), NOW()) RETURNING id",
            (slug,),
        )
        product_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO users (email, password_hash, full_name, role, status, created_at, updated_at) "
            "VALUES (%s, 'hash', 'Notif User', 'CUSTOMER', 'ACTIVE', NOW(), NOW()) RETURNING id",
            (email,),
        )
        user_id = cur.fetchone()[0]
        th = hashlib.sha256(token.encode()).hexdigest()
        cur.execute(
            "INSERT INTO sessions (user_id, token_hash, expires_at, created_at, updated_at) "
            "VALUES (%s, %s, NOW() + INTERVAL '1 day', NOW(), NOW())",
            (user_id, th),
        )
        cur.execute(
            "INSERT INTO carts (session_token, created_at, updated_at) "
            "VALUES (%s, NOW(), NOW()) RETURNING id",
            (session_token,),
        )
        cart_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO cart_items (cart_id, product_id, qty, price_at_addition, created_at, updated_at) "
            "VALUES (%s, %s, 1, 15000, NOW(), NOW())",
            (cart_id, product_id),
        )
        default_cfg = json.dumps(
            {"events": {"new_order": {"enabled": True}}, "recipients": ["admin@example.com"]},
            ensure_ascii=False,
        )
        cur.execute(
            "INSERT INTO settings (key, value, is_secret, created_at, updated_at) "
            "VALUES (%s, %s, FALSE, NOW(), NOW()) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = NOW()",
            (NOTIFICATION_SETTINGS_KEY, default_cfg),
        )
        db_connection.commit()
        yield {"session_token": session_token, "token": token, "email": email}
    finally:
        try:
            cur.execute("DELETE FROM order_notification_outbox WHERE order_id IN (SELECT id FROM orders WHERE email=%s)", (email,))
            cur.execute("DELETE FROM order_notification_deliveries WHERE order_id IN (SELECT id FROM orders WHERE email=%s)", (email,))
            cur.execute("DELETE FROM order_items WHERE order_id IN (SELECT id FROM orders WHERE email=%s)", (email,))
            cur.execute("DELETE FROM orders WHERE email=%s", (email,))
            cur.execute("DELETE FROM cart_items WHERE cart_id IN (SELECT id FROM carts WHERE session_token=%s)", (session_token,))
            cur.execute("DELETE FROM carts WHERE session_token=%s", (session_token,))
            cur.execute("DELETE FROM sessions WHERE user_id = %s", (user_id,))
            cur.execute("DELETE FROM users WHERE id = %s", (user_id,))
            cur.execute("DELETE FROM products WHERE id = %s", (product_id,))
            db_connection.commit()
        except Exception:
            db_connection.rollback()
        finally:
            cur.close()


def _checkout_payload(session_token: str, token: str) -> dict:
    return {
        "session_token": session_token,
        "auth_token": token,
        "first_name": "Ivan",
        "last_name": "Petrenko",
        "phone": "+380501112233",
        "email": "ivan@example.com",
        "city_ref": "city-ref",
        "city_name": "Kyiv",
        "warehouse_ref": "wh-ref",
        "warehouse_number": "1",
        "delivery_address": "Branch 1",
        "payment_method": "cod",
    }


@patch("app.services.notification_outbox.enqueue_new_order_notification", return_value=True)
def test_checkout_queues_notification_after_success(_mock_enqueue, checkout_notification_setup):
    resp = client.post(
        "/api/v1/checkout",
        json=_checkout_payload(
            checkout_notification_setup["session_token"],
            checkout_notification_setup["token"],
        ),
    )
    assert resp.status_code == 200, resp.text
    _mock_enqueue.assert_called_once()
    order_id = resp.json()["order_id"]
    assert _mock_enqueue.call_args.args[0] == order_id


@patch("app.services.notification_outbox.enqueue_new_order_notification", return_value=False)
def test_checkout_succeeds_when_queue_fails(_mock_enqueue, checkout_notification_setup):
    resp = client.post(
        "/api/v1/checkout",
        json=_checkout_payload(
            checkout_notification_setup["session_token"],
            checkout_notification_setup["token"],
        ),
    )
    assert resp.status_code == 200, resp.text
    assert "order_id" in resp.json()


def test_task_skips_when_disabled(db_connection, checkout_notification_setup):
    cur = db_connection.cursor()
    try:
        cfg = json.dumps({"events": {"new_order": {"enabled": False}}, "recipients": ["a@example.com"]})
        cur.execute(
            "UPDATE settings SET value = %s WHERE key = %s",
            (cfg, NOTIFICATION_SETTINGS_KEY),
        )
        db_connection.commit()
        cur.execute(
            "INSERT INTO orders (number, buyer_name, email, phone, status, total_amount, "
            "subtotal_amount, shipping_amount, payment_method, payment_status, created_at, updated_at) "
            "VALUES (%s, 'B', 'b@example.com', '+380', 'PENDING', 1000, 1000, 0, 'cod', 'pending', NOW(), NOW()) "
            "RETURNING id",
            (_unique("GDT-NO"),),
        )
        order_id = cur.fetchone()[0]
        db_connection.commit()
        with patch("app.tasks.order_notifications.send_new_order_admin_email") as mock_send:
            result = run_new_order_notifications(order_id)
        assert result["reason"] == "disabled"
        mock_send.assert_not_called()
    finally:
        cur.close()


def test_task_skips_empty_recipients(db_connection):
    cur = db_connection.cursor()
    try:
        cfg = json.dumps({"events": {"new_order": {"enabled": True}}, "recipients": []})
        cur.execute(
            "INSERT INTO settings (key, value, is_secret, created_at, updated_at) "
            "VALUES (%s, %s, FALSE, NOW(), NOW()) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
            (NOTIFICATION_SETTINGS_KEY, cfg),
        )
        cur.execute(
            "INSERT INTO orders (number, buyer_name, email, phone, status, total_amount, "
            "subtotal_amount, shipping_amount, payment_method, payment_status, created_at, updated_at) "
            "VALUES (%s, 'B', 'b@example.com', '+380', 'PENDING', 1000, 1000, 0, 'cod', 'pending', NOW(), NOW()) "
            "RETURNING id",
            (_unique("GDT-EMPTY"),),
        )
        order_id = cur.fetchone()[0]
        db_connection.commit()
        with patch("app.tasks.order_notifications.send_new_order_admin_email") as mock_send:
            result = run_new_order_notifications(order_id)
        assert result["reason"] == "no_recipients"
        mock_send.assert_not_called()
    finally:
        cur.close()


def test_task_sends_once_per_recipient_and_idempotent(db_connection):
    cur = db_connection.cursor()
    order_id = None
    try:
        cfg = json.dumps(
            {"events": {"new_order": {"enabled": True}}, "recipients": ["a@example.com", "b@example.com"]},
        )
        cur.execute(
            "INSERT INTO settings (key, value, is_secret, created_at, updated_at) "
            "VALUES (%s, %s, FALSE, NOW(), NOW()) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
            (NOTIFICATION_SETTINGS_KEY, cfg),
        )
        cur.execute(
            "INSERT INTO orders (number, buyer_name, email, phone, status, total_amount, "
            "subtotal_amount, shipping_amount, payment_method, payment_status, created_at, updated_at) "
            "VALUES (%s, 'Buyer', 'c@example.com', '+380501112233', 'PENDING', 15000, 15000, 0, "
            "'cod', 'pending', NOW(), NOW()) RETURNING id",
            (_unique("GDT-IDEM"),),
        )
        order_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO order_items (order_id, product_name, product_sku, qty, price, total, created_at, updated_at) "
            "VALUES (%s, 'Item', 'SKU-1', 1, 15000, 15000, NOW(), NOW())",
            (order_id,),
        )
        db_connection.commit()
        with patch(
            "app.tasks.order_notifications.send_new_order_admin_email",
            return_value=True,
        ) as mock_send:
            first = run_new_order_notifications(order_id)
            second = run_new_order_notifications(order_id)
        assert first["status"] == "ok"
        assert first["sent"] == 2
        assert second["status"] == "ok"
        assert second["sent"] == 0
        assert mock_send.call_count == 2
    finally:
        if order_id:
            cur.execute("DELETE FROM order_notification_deliveries WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM order_items WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM orders WHERE id = %s", (order_id,))
            db_connection.commit()
        cur.close()


@patch("app.tasks.order_notifications.send_new_order_notifications")
def test_status_update_does_not_queue_notification(mock_task, db_connection):
    """Only checkout queues new-order notifications."""
    mock_task.delay = MagicMock()
    cur = db_connection.cursor()
    admin_email = _unique("admin") + "@example.com"
    admin_token = _unique("admin-token")
    order_number = _unique("GDT-STAT")
    admin_id = None
    order_id = None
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
            "INSERT INTO orders (number, buyer_name, email, phone, status, total_amount, "
            "subtotal_amount, shipping_amount, payment_status, created_at, updated_at) "
            "VALUES (%s, 'Buyer', 'buyer@example.com', '+380501112233', 'PENDING', 20000, "
            "20000, 0, 'pending', NOW(), NOW()) RETURNING id",
            (order_number,),
        )
        order_id = cur.fetchone()[0]
        db_connection.commit()

        resp = client.patch(
            f"/api/v1/admin/orders/{order_id}/status",
            json={"status": "PROCESSING"},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert resp.status_code == 200, resp.text
        mock_task.delay.assert_not_called()
    finally:
        try:
            cur.execute("DELETE FROM order_events WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM orders WHERE id = %s", (order_id,))
            cur.execute("DELETE FROM sessions WHERE user_id = %s", (admin_id,))
            cur.execute("DELETE FROM users WHERE id = %s", (admin_id,))
            db_connection.commit()
        except Exception:
            db_connection.rollback()
        finally:
            cur.close()


def test_send_new_order_admin_email_mocked(monkeypatch):
    from app.services.email import send_new_order_admin_email

    monkeypatch.setattr("app.services.email.settings.BREVO_API_KEY", "test-key")
    monkeypatch.setattr("app.services.email.settings.ENVIRONMENT", "test")
    with patch("app.services.email.httpx.Client") as mock_client:
        response = MagicMock()
        response.is_success = True
        response.json.return_value = {"messageId": "m1"}
        ctx = MagicMock()
        ctx.__enter__.return_value.post.return_value = response
        ctx.__exit__.return_value = False
        mock_client.return_value = ctx
        ok = send_new_order_admin_email(
            to_email="admin@example.com",
            order={"number": "GDT-1", "total_amount": 15000, "payment_method": "cod",
                   "buyer_name": "Ivan", "phone": "+380", "created_at": None},
            items=[{"product_name": "P", "qty": 1, "total": 15000}],
            admin_order_url="http://localhost:3001/orders/1",
        )
    assert ok is True
    payload = ctx.__enter__.return_value.post.call_args.kwargs["json"]
    assert payload["to"] == [{"email": "admin@example.com"}]
    assert "GDT-1" in payload["subject"]

