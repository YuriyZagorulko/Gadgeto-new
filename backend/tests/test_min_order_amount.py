"""Tests for the minimum order amount feature.

Covers:
- pure helpers: parse/convert/validate (no DB)
- POST /checkout enforcement: below / equal to / above the minimum
- disabled restriction (value 0) and missing setting row
- guest and authorized checkouts obey the same rule
- client-supplied total cannot bypass the server-side check
- admin PUT /admin/settings/min_order_amount: invalid values rejected (422),
  valid values persisted and reflected by GET /api/shop/config
- public GET /api/shop/config exposure in kopiykas

NOTE: the checkout endpoint and admin_cursor() open their own DB connections
(TestClient), so fixtures COMMIT to make rows visible across connections and
clean up their own rows explicitly. All amounts are integers (kopiykas) or
Decimal UAH — never float.
"""
import hashlib
import uuid

import pytest
from decimal import Decimal
from fastapi.testclient import TestClient

from app.api.admin.deps import require_admin
from app.main import app
from app.services.shop_settings import (
    MIN_ORDER_AMOUNT_KEY,
    min_order_amount_to_kop,
    parse_min_order_amount_uah,
    validate_min_order_amount_value,
)

client = TestClient(app)


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


# ── Pure helper unit tests (no DB) ──────────────────────────────────────────


def test_parse_zero_disables_restriction():
    assert parse_min_order_amount_uah("0") is None
    assert parse_min_order_amount_uah("0.00") is None


def test_parse_valid_values():
    assert parse_min_order_amount_uah("500") == Decimal("500.00")
    assert parse_min_order_amount_uah("499.99") == Decimal("499.99")
    assert parse_min_order_amount_uah(" 250 ") == Decimal("250.00")


def test_parse_invalid_or_missing_values_disables_restriction():
    assert parse_min_order_amount_uah(None) is None
    assert parse_min_order_amount_uah("") is None
    assert parse_min_order_amount_uah("abc") is None
    assert parse_min_order_amount_uah("-5") is None
    assert parse_min_order_amount_uah("1.234") is None  # > 2 decimals


def test_min_order_amount_to_kop():
    assert min_order_amount_to_kop(None) == 0
    assert min_order_amount_to_kop(Decimal("500")) == 50000
    assert min_order_amount_to_kop(Decimal("499.99")) == 49999


def test_validate_accepts_zero_and_positive_amounts():
    assert validate_min_order_amount_value("0") == "0"
    assert validate_min_order_amount_value("500") == "500"
    assert validate_min_order_amount_value("499.99") == "499.99"
    assert validate_min_order_amount_value(" 250 ") == "250"


@pytest.mark.parametrize("bad", ["", "   ", None, "-5", "abc", "1.234", "1.2345", "1e3", "5,5", "1."])
def test_validate_rejects_invalid_values(bad):
    with pytest.raises(ValueError):
        validate_min_order_amount_value(bad)


# ── Integration fixtures (committed rows, visible to TestClient connections) ─


@pytest.fixture
def min_order_amount_setting(db_connection):
    """Upsert `min_order_amount`; restore the original state on teardown."""
    cur = db_connection.cursor()
    try:
        cur.execute("SELECT value FROM settings WHERE key = %s", (MIN_ORDER_AMOUNT_KEY,))
        row = cur.fetchone()
        original = row[0] if row else None
        row_existed = row is not None

        def _set(value: str):
            cur.execute(
                "INSERT INTO settings (key, value, is_secret, created_at, updated_at)"
                " VALUES (%s, %s, FALSE, NOW(), NOW())"
                " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                (MIN_ORDER_AMOUNT_KEY, value),
            )
            db_connection.commit()

        yield _set
        # Restore the pre-test state exactly.
        if row_existed:
            cur.execute(
                "UPDATE settings SET value = %s WHERE key = %s",
                (original, MIN_ORDER_AMOUNT_KEY),
            )
        else:
            cur.execute("DELETE FROM settings WHERE key = %s", (MIN_ORDER_AMOUNT_KEY,))
        db_connection.commit()
    finally:
        cur.close()


@pytest.fixture
def checkout_factory(db_connection):
    """Create product+cart(+user/session); cleans up its own rows."""
    created = []

    def _make(price: int = 15000, qty: int = 2, authorized: bool = False):
        cur = db_connection.cursor()
        try:
            slug = _unique("minord-product")
            session_token = _unique("minord-cart")
            token = _unique("minord-token")
            email = _unique("minord") + "@example.com"
            cur.execute(
                "INSERT INTO products (name, slug, price, currency, stock_qty, status, is_active, is_visible,"
                " created_at, updated_at) "
                "VALUES ('Min Ord Product', %s, %s, 'UAH', 10, 'PUBLISHED', true, true, NOW(), NOW()) RETURNING id",
                (slug, price),
            )
            product_id = cur.fetchone()[0]
            user_id = None
            if authorized:
                cur.execute(
                    "INSERT INTO users (email, password_hash, full_name, role, status, created_at, updated_at)"
                    " VALUES (%s, 'hash', 'Min Ord User', 'CUSTOMER', 'ACTIVE', NOW(), NOW()) RETURNING id",
                    (email,),
                )
                user_id = cur.fetchone()[0]
                th = hashlib.sha256(token.encode()).hexdigest()
                cur.execute(
                    "INSERT INTO sessions (user_id, token_hash, expires_at, created_at, updated_at)"
                    " VALUES (%s, %s, NOW() + INTERVAL '1 day', NOW(), NOW())",
                    (user_id, th),
                )
            cur.execute(
                "INSERT INTO carts (session_token, created_at, updated_at)"
                " VALUES (%s, NOW(), NOW()) RETURNING id",
                (session_token,),
            )
            cart_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO cart_items (cart_id, product_id, qty, price_at_addition, created_at, updated_at)"
                " VALUES (%s, %s, %s, %s, NOW(), NOW())",
                (cart_id, product_id, qty, price),
            )
            db_connection.commit()
            created.append({"cart_id": cart_id, "product_id": product_id,
                            "user_id": user_id, "email": email})
            return {"session_token": session_token, "token": token, "email": email}
        finally:
            cur.close()

    yield _make

    cur = db_connection.cursor()
    try:
        for c in created:
            cur.execute(
                "DELETE FROM order_items WHERE order_id IN (SELECT id FROM orders WHERE email = %s)",
                (c["email"],),
            )
            cur.execute("DELETE FROM orders WHERE email = %s", (c["email"],))
            cur.execute("DELETE FROM cart_items WHERE cart_id = %s", (c["cart_id"],))
            cur.execute("DELETE FROM carts WHERE id = %s", (c["cart_id"],))
            if c["user_id"]:
                cur.execute("DELETE FROM sessions WHERE user_id = %s", (c["user_id"],))
                cur.execute("DELETE FROM users WHERE id = %s", (c["user_id"],))
            cur.execute("DELETE FROM products WHERE id = %s", (c["product_id"],))
        db_connection.commit()
    except Exception:
        db_connection.rollback()
    finally:
        cur.close()


def _checkout_payload(env, authorized: bool = False):
    payload = {
        "session_token": env["session_token"],
        "first_name": "Min", "last_name": "Order",
        "phone": "+380501234567", "email": env["email"],
        "city_ref": "city-ref", "city_name": "Kyiv",
        "delivery_method": "warehouse", "payment_method": "cod",
    }
    if authorized:
        payload["auth_token"] = env["token"]
    return payload


def _count_orders(db_connection, email: str) -> int:
    cur = db_connection.cursor()
    try:
        cur.execute("SELECT COUNT(*) FROM orders WHERE email = %s", (email,))
        return cur.fetchone()[0]
    finally:
        cur.close()



# ── Checkout enforcement ────────────────────────────────────────────────────


def test_checkout_below_minimum_rejected(
    db_connection, min_order_amount_setting, checkout_factory
):
    # Cart total: 2 × 150.00 UAH = 30000 kop; minimum 500 UAH.
    min_order_amount_setting("500")
    env = checkout_factory()
    res = client.post("/api/v1/checkout", json=_checkout_payload(env))
    assert res.status_code == 400
    detail = res.json()["detail"]
    assert "Мінімальна сума замовлення" in detail
    assert "500.00" in detail
    # No order row was created.
    assert _count_orders(db_connection, env["email"]) == 0


def test_checkout_equal_to_minimum_allowed(
    db_connection, min_order_amount_setting, checkout_factory
):
    # Cart total 30000 kop = 300 UAH; minimum exactly 300 UAH.
    min_order_amount_setting("300")
    env = checkout_factory()
    res = client.post("/api/v1/checkout", json=_checkout_payload(env))
    assert res.status_code == 200, res.text
    assert _count_orders(db_connection, env["email"]) == 1


def test_checkout_above_minimum_allowed(
    db_connection, min_order_amount_setting, checkout_factory
):
    min_order_amount_setting("299.99")
    env = checkout_factory()
    res = client.post("/api/v1/checkout", json=_checkout_payload(env))
    assert res.status_code == 200, res.text
    assert _count_orders(db_connection, env["email"]) == 1


def test_checkout_minimum_zero_disables_restriction(
    db_connection, min_order_amount_setting, checkout_factory
):
    min_order_amount_setting("0")
    env = checkout_factory()
    res = client.post("/api/v1/checkout", json=_checkout_payload(env))
    assert res.status_code == 200, res.text


def test_checkout_missing_setting_row_disables_restriction(
    db_connection, min_order_amount_setting, checkout_factory
):
    # Ensure the row is absent (fixture restores the pre-test state afterwards).
    cur = db_connection.cursor()
    try:
        cur.execute("DELETE FROM settings WHERE key = %s", (MIN_ORDER_AMOUNT_KEY,))
        db_connection.commit()
    finally:
        cur.close()
    env = checkout_factory()
    res = client.post("/api/v1/checkout", json=_checkout_payload(env))
    assert res.status_code == 200, res.text


def test_guest_and_authorized_checkouts_share_the_same_rule(
    min_order_amount_setting, checkout_factory
):
    min_order_amount_setting("500")
    guest_env = checkout_factory(authorized=False)
    res = client.post("/api/v1/checkout", json=_checkout_payload(guest_env))
    assert res.status_code == 400

    auth_env = checkout_factory(authorized=True)
    res = client.post("/api/v1/checkout", json=_checkout_payload(auth_env, authorized=True))
    assert res.status_code == 400


def test_client_supplied_total_cannot_bypass_check(
    min_order_amount_setting, checkout_factory
):
    # CheckoutRequest has no amount fields; extra JSON fields are ignored by
    # pydantic, and the server always uses its own cart-derived total.
    min_order_amount_setting("500")
    env = checkout_factory()
    payload = _checkout_payload(env)
    payload["total"] = 999999999
    payload["subtotal"] = 999999999
    payload["min_order_amount"] = 0
    res = client.post("/api/v1/checkout", json=payload)
    assert res.status_code == 400


# ── Public config endpoint ──────────────────────────────────────────────────


def test_shop_config_returns_minimum_in_kopiykas(min_order_amount_setting):
    min_order_amount_setting("500")
    res = client.get("/api/v1/shop/config")
    assert res.status_code == 200
    assert res.json() == {"min_order_amount_kop": 50000}


def test_shop_config_disabled_returns_zero(min_order_amount_setting):
    min_order_amount_setting("0")
    res = client.get("/api/v1/shop/config")
    assert res.status_code == 200
    assert res.json()["min_order_amount_kop"] == 0


def test_shop_config_fractional_uah(min_order_amount_setting):
    min_order_amount_setting("499.99")
    res = client.get("/api/v1/shop/config")
    assert res.json()["min_order_amount_kop"] == 49999


# ── Admin settings validation & persistence ─────────────────────────────────


@pytest.fixture
def admin_auth():
    app.dependency_overrides[require_admin] = lambda: {
        "id": 0, "email": "test-admin@example.com",
        "role": "ADMIN", "status": "ACTIVE",
    }
    yield
    app.dependency_overrides.pop(require_admin, None)


@pytest.mark.parametrize("bad", ["", "-5", "abc", "1.234", "1.2345"])
def test_admin_put_rejects_invalid_values(admin_auth, min_order_amount_setting, bad):
    min_order_amount_setting("0")
    res = client.put(
        f"/api/v1/admin/settings/{MIN_ORDER_AMOUNT_KEY}", json={"value": bad}
    )
    assert res.status_code == 422


def test_admin_put_rejects_missing_value(admin_auth, min_order_amount_setting):
    min_order_amount_setting("0")
    res = client.put(
        f"/api/v1/admin/settings/{MIN_ORDER_AMOUNT_KEY}", json={"value": None}
    )
    assert res.status_code == 422


def test_admin_put_persists_valid_value_and_feeds_public_endpoint(
    admin_auth, min_order_amount_setting
):
    min_order_amount_setting("0")
    res = client.put(
        f"/api/v1/admin/settings/{MIN_ORDER_AMOUNT_KEY}", json={"value": "250.50"}
    )
    assert res.status_code == 200
    assert res.json() == {"key": MIN_ORDER_AMOUNT_KEY, "value": "250.50"}

    # Saved value is listed…
    res = client.get("/api/v1/admin/settings")
    assert res.status_code == 200
    item = next(i for i in res.json()["items"] if i["key"] == MIN_ORDER_AMOUNT_KEY)
    assert item["value"] == "250.50"

    # …and exposed publicly in kopiykas.
    res = client.get("/api/v1/shop/config")
    assert res.json()["min_order_amount_kop"] == 25050


def test_admin_put_unknown_key_still_404(admin_auth):
    res = client.put("/api/v1/admin/settings/no_such_key_xyz", json={"value": "1"})
    assert res.status_code == 404
