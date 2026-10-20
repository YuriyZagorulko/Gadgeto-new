"""Reliability tests for new-order notification outbox and delivery claims."""
from __future__ import annotations

import hashlib
import json
import threading
import uuid
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.notification_outbox import (
    DELIVERY_PENDING,
    DELIVERY_SENT,
    OUTBOX_COMPLETED,
    OUTBOX_PENDING,
    enqueue_new_order_notification,
    reconcile_pending_outbox,
    register_new_order_outbox,
    try_claim_delivery,
)
from app.services.notification_settings import EVENT_NEW_ORDER, NOTIFICATION_SETTINGS_KEY
from app.tasks.order_notifications import run_new_order_notifications

client = TestClient(app)


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _seed_order_with_items(cur, number: str) -> int:
    cur.execute(
        "INSERT INTO orders (number, buyer_name, email, phone, status, total_amount, "
        "subtotal_amount, shipping_amount, payment_method, payment_status, created_at, updated_at) "
        "VALUES (%s, 'Buyer', 'c@example.com', '+380501112233', 'PENDING', 15000, 15000, 0, "
        "'cod', 'pending', NOW(), NOW()) RETURNING id",
        (number,),
    )
    order_id = cur.fetchone()[0]
    cur.execute(
        "INSERT INTO order_items (order_id, product_name, product_sku, qty, price, total, created_at, updated_at) "
        "VALUES (%s, 'Item', 'SKU-1', 1, 15000, 15000, NOW(), NOW())",
        (order_id,),
    )
    return order_id


def _enable_notifications(cur, recipients: list[str]) -> None:
    cfg = json.dumps(
        {"events": {"new_order": {"enabled": True}}, "recipients": recipients},
        ensure_ascii=False,
    )
    cur.execute(
        "INSERT INTO settings (key, value, is_secret, created_at, updated_at) "
        "VALUES (%s, %s, FALSE, NOW(), NOW()) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
        (NOTIFICATION_SETTINGS_KEY, cfg),
    )


@pytest.fixture
def checkout_notification_setup(db_connection):
    cur = db_connection.cursor()
    slug = _unique("rel-product")
    session_token = _unique("rel-cart")
    token = _unique("rel-token")
    email = _unique("rel") + "@example.com"
    product_id = user_id = cart_id = None
    try:
        cur.execute(
            "INSERT INTO products (name, slug, price, currency, stock_qty, status, is_active, is_visible,"
            " created_at, updated_at) "
            "VALUES ('Rel Product', %s, 15000, 'UAH', 10, 'PUBLISHED', true, true, NOW(), NOW()) RETURNING id",
            (slug,),
        )
        product_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO users (email, password_hash, full_name, role, status, created_at, updated_at) "
            "VALUES (%s, 'hash', 'Rel User', 'CUSTOMER', 'ACTIVE', NOW(), NOW()) RETURNING id",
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
        _enable_notifications(cur, ["admin@example.com"])
        db_connection.commit()
        yield {"session_token": session_token, "token": token, "email": email}
    finally:
        try:
            cur.execute("DELETE FROM order_notification_outbox WHERE order_id IN (SELECT id FROM orders WHERE email=%s)", (email,))
            cur.execute("DELETE FROM order_notification_deliveries WHERE order_id IN (SELECT id FROM orders WHERE email=%s)", (email,))
            cur.execute("DELETE FROM order_items WHERE order_id IN (SELECT id FROM orders WHERE email=%s)", (email,))
            cur.execute("DELETE FROM orders WHERE email=%s", (email,))
            cur.execute("DELETE FROM cart_items WHERE cart_id = %s", (cart_id,))
            cur.execute("DELETE FROM carts WHERE id = %s", (cart_id,))
            cur.execute("DELETE FROM sessions WHERE user_id = %s", (user_id,))
            cur.execute("DELETE FROM users WHERE id = %s", (user_id,))
            cur.execute("DELETE FROM products WHERE id = %s", (product_id,))
            db_connection.commit()
        except Exception:
            db_connection.rollback()
        finally:
            cur.close()


@patch("app.services.notification_outbox.enqueue_new_order_notification", return_value=False)
def test_checkout_leaves_outbox_pending_when_enqueue_fails(_mock_enqueue, db_connection, checkout_notification_setup):
    resp = client.post(
        "/api/v1/checkout",
        json={
            "session_token": checkout_notification_setup["session_token"],
            "auth_token": checkout_notification_setup["token"],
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
        },
    )
    assert resp.status_code == 200, resp.text
    order_id = resp.json()["order_id"]
    cur = db_connection.cursor()
    try:
        cur.execute(
            "SELECT status FROM order_notification_outbox WHERE order_id = %s AND event_type = %s",
            (order_id, EVENT_NEW_ORDER),
        )
        row = cur.fetchone()
        assert row is not None
        assert row[0] == OUTBOX_PENDING
    finally:
        cur.close()


def test_reconcile_re_enqueues_pending_outbox(db_connection):
    cur = db_connection.cursor()
    order_id = None
    try:
        _enable_notifications(cur, ["a@example.com"])
        order_id = _seed_order_with_items(cur, _unique("GDT-REC"))
        register_new_order_outbox(cur, order_id)
        db_connection.commit()

        with patch(
            "app.services.notification_outbox.enqueue_new_order_notification",
            return_value=True,
        ) as mock_enqueue:
            result = reconcile_pending_outbox()
        assert result["enqueued"] >= 1
        mock_enqueue.assert_called()
        assert mock_enqueue.call_args.args[0] == order_id
    finally:
        if order_id:
            cur.execute("DELETE FROM order_notification_outbox WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM order_notification_deliveries WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM order_items WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM orders WHERE id = %s", (order_id,))
            db_connection.commit()
        cur.close()


def test_concurrent_claims_allow_at_most_one_active_send(db_connection):
    from app.core.db_connect import managed_cursor

    cur = db_connection.cursor()
    order_id = None
    try:
        order_id = _seed_order_with_items(cur, _unique("GDT-RACE"))
        db_connection.commit()
        barrier = threading.Barrier(2)
        results: list[bool] = []

        def worker():
            barrier.wait()
            with managed_cursor() as worker_cur:
                results.append(
                    try_claim_delivery(
                        worker_cur, order_id, EVENT_NEW_ORDER, "race@example.com", lease_seconds=900,
                    )
                )

        t1 = threading.Thread(target=worker)
        t2 = threading.Thread(target=worker)
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        assert sum(results) == 1
    finally:
        if order_id:
            cur.execute("DELETE FROM order_notification_deliveries WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM order_items WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM orders WHERE id = %s", (order_id,))
            db_connection.commit()
        cur.close()


def test_stale_lease_can_be_reclaimed(db_connection):
    from app.core.db_connect import managed_cursor

    cur = db_connection.cursor()
    order_id = None
    try:
        order_id = _seed_order_with_items(cur, _unique("GDT-LEASE"))
        db_connection.commit()
        with managed_cursor() as mcur:
            assert try_claim_delivery(mcur, order_id, EVENT_NEW_ORDER, "lease@example.com", lease_seconds=900)
        with managed_cursor() as mcur:
            mcur.execute(
                """
                UPDATE order_notification_deliveries
                SET lease_expires_at = NOW() - INTERVAL '1 minute', status = %s
                WHERE order_id = %s AND recipient_email = %s
                """,
                (DELIVERY_PENDING, order_id, "lease@example.com"),
            )
        with managed_cursor() as mcur:
            assert try_claim_delivery(mcur, order_id, EVENT_NEW_ORDER, "lease@example.com", lease_seconds=900)
    finally:
        if order_id:
            cur.execute("DELETE FROM order_notification_deliveries WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM order_items WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM orders WHERE id = %s", (order_id,))
            db_connection.commit()
        cur.close()


def test_partial_delivery_retries_failed_recipient_only(db_connection):
    cur = db_connection.cursor()
    order_id = None
    try:
        _enable_notifications(cur, ["ok@example.com", "fail@example.com"])
        order_id = _seed_order_with_items(cur, _unique("GDT-PART"))
        register_new_order_outbox(cur, order_id)
        db_connection.commit()

        def send_side_effect(*, to_email, **kwargs):
            return to_email == "ok@example.com"

        with patch(
            "app.tasks.order_notifications.send_new_order_admin_email",
            side_effect=send_side_effect,
        ):
            with pytest.raises(RuntimeError):
                run_new_order_notifications(order_id)
            with patch(
                "app.tasks.order_notifications.send_new_order_admin_email",
                return_value=True,
            ) as mock_send:
                result = run_new_order_notifications(order_id)
        assert result["sent"] == 1
        assert mock_send.call_count == 1
        assert mock_send.call_args.kwargs["to_email"] == "fail@example.com"
        cur.execute(
            "SELECT status FROM order_notification_deliveries WHERE order_id = %s AND recipient_email = %s",
            (order_id, "ok@example.com"),
        )
        assert cur.fetchone()[0] == DELIVERY_SENT
    finally:
        if order_id:
            cur.execute("DELETE FROM order_notification_outbox WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM order_notification_deliveries WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM order_items WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM orders WHERE id = %s", (order_id,))
            db_connection.commit()
        cur.close()


def test_recipient_list_change_adds_new_address(db_connection):
    cur = db_connection.cursor()
    order_id = None
    try:
        _enable_notifications(cur, ["first@example.com"])
        order_id = _seed_order_with_items(cur, _unique("GDT-LIST"))
        register_new_order_outbox(cur, order_id)
        db_connection.commit()
        with patch(
            "app.tasks.order_notifications.send_new_order_admin_email",
            return_value=True,
        ) as mock_send:
            run_new_order_notifications(order_id)
        assert mock_send.call_count == 1

        _enable_notifications(cur, ["first@example.com", "second@example.com"])
        db_connection.commit()
        with patch(
            "app.tasks.order_notifications.send_new_order_admin_email",
            return_value=True,
        ) as mock_send:
            result = run_new_order_notifications(order_id)
        assert result["sent"] == 1
        assert mock_send.call_args.kwargs["to_email"] == "second@example.com"
    finally:
        if order_id:
            cur.execute("DELETE FROM order_notification_outbox WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM order_notification_deliveries WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM order_items WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM orders WHERE id = %s", (order_id,))
            db_connection.commit()
        cur.close()


def test_production_without_brevo_key_does_not_mark_sent(db_connection, monkeypatch):
    from app.services.email import send_new_order_admin_email

    monkeypatch.setattr("app.services.email.settings.BREVO_API_KEY", "")
    monkeypatch.setattr("app.services.email.settings.ENVIRONMENT", "production")

    cur = db_connection.cursor()
    order_id = None
    try:
        _enable_notifications(cur, ["prod@example.com"])
        order_id = _seed_order_with_items(cur, _unique("GDT-PROD"))
        db_connection.commit()
        ok = send_new_order_admin_email(
            to_email="prod@example.com",
            order={"number": "GDT-X", "total_amount": 100, "payment_method": "cod",
                   "buyer_name": "A", "phone": "+380", "created_at": None},
            items=[],
            admin_order_url="http://admin.example/orders/1",
        )
        assert ok is False
        cur.execute(
            "SELECT COUNT(*) FROM order_notification_deliveries "
            "WHERE order_id = %s AND status = %s",
            (order_id, DELIVERY_SENT),
        )
        assert cur.fetchone()[0] == 0
    finally:
        if order_id:
            cur.execute("DELETE FROM order_items WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM orders WHERE id = %s", (order_id,))
            db_connection.commit()
        cur.close()


def test_exhausted_celery_retries_leaves_outbox_pending_for_reconcile(db_connection):
    cur = db_connection.cursor()
    order_id = None
    try:
        _enable_notifications(cur, ["retry@example.com"])
        order_id = _seed_order_with_items(cur, _unique("GDT-RETRY"))
        register_new_order_outbox(cur, order_id)
        db_connection.commit()
        with patch(
            "app.tasks.order_notifications.send_new_order_admin_email",
            return_value=False,
        ):
            with pytest.raises(RuntimeError):
                run_new_order_notifications(order_id)
        cur.execute(
            "SELECT status FROM order_notification_outbox WHERE order_id = %s",
            (order_id,),
        )
        assert cur.fetchone()[0] == OUTBOX_PENDING
    finally:
        if order_id:
            cur.execute("DELETE FROM order_notification_outbox WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM order_notification_deliveries WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM order_items WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM orders WHERE id = %s", (order_id,))
            db_connection.commit()
        cur.close()


def test_admin_url_whitespace_normalized_in_task(db_connection, monkeypatch):
    monkeypatch.setattr("app.core.config.settings.ADMIN_URL", "  https://admin.example.com/  ")
    from app.tasks.order_notifications import _admin_order_url

    assert _admin_order_url(42) == "https://admin.example.com/orders/42"
