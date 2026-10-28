"""Configurable option attribute on product variation groups."""

import hashlib
import uuid

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import product_variations as pv


class _PoolSafeClient(TestClient):
    def request(self, *args, **kwargs):
        try:
            return super().request(*args, **kwargs)
        finally:
            try:
                from app.core.database import engine as _async_engine

                pool = getattr(getattr(_async_engine, "sync_engine", None), "pool", None)
                if pool is not None:
                    pool.dispose()
            except Exception:
                pass


client = _PoolSafeClient(app)


@pytest.fixture(autouse=True)
def _require_option_column(db_cursor):
    db_cursor.execute(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'product_variation_groups' AND column_name = 'option_attribute_id'"
    )
    if not db_cursor.fetchone():
        pytest.skip("Migration 097 (option_attribute_id) not applied on test database")


@pytest.fixture
def admin_user(db_cursor, db_connection):
    db_cursor.execute(
        "INSERT INTO users (email, password_hash, full_name, role, status, created_at, updated_at) "
        "VALUES ('admin-var-opt@example.com', 'hash', 'Admin', 'ADMIN', 'ACTIVE', NOW(), NOW()) "
        "RETURNING id"
    )
    uid = db_cursor.fetchone()["id"]
    db_connection.commit()
    return uid


@pytest.fixture
def admin_token(db_cursor, db_connection, admin_user):
    token = "admin_var_opt_token"
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    db_cursor.execute(
        "INSERT INTO sessions (user_id, token_hash, expires_at, created_at, updated_at) "
        "VALUES (%s, %s, NOW() + INTERVAL '1 day', NOW(), NOW())",
        (admin_user, token_hash),
    )
    db_connection.commit()
    return token


@pytest.fixture
def sample_products(db_cursor, db_connection):
    suffix = uuid.uuid4().hex[:8]
    ids = []
    for i in range(1, 4):
        slug = f"var-product-opt-{suffix}-{i}"
        db_cursor.execute(
            "INSERT INTO products (name, slug, price, currency, stock_qty, status, sku, "
            "is_active, is_visible, created_at, updated_at) "
            "VALUES (%s, %s, %s, 'UAH', 1, 'PUBLISHED', %s, true, true, NOW(), NOW()) "
            "RETURNING id",
            (f"Var product {i}", slug, 1000 * i, f"SKU-V{suffix}-{i}"),
        )
        ids.append(db_cursor.fetchone()["id"])
    db_connection.commit()
    return ids


def _clean_var_opt_fixtures(db_cursor, db_connection):
    db_connection.rollback()
    db_cursor.execute(
        "DELETE FROM product_attributes WHERE product_id IN "
        "(SELECT id FROM products WHERE slug LIKE 'var-product-opt-%')"
    )
    db_cursor.execute("DELETE FROM product_variation_group_members")
    db_cursor.execute("DELETE FROM product_variation_groups")
    db_cursor.execute(
        "DELETE FROM sessions WHERE user_id IN "
        "(SELECT id FROM users WHERE email = 'admin-var-opt@example.com')"
    )
    db_cursor.execute("DELETE FROM users WHERE email = 'admin-var-opt@example.com'")
    db_cursor.execute(
        "DELETE FROM attribute_values WHERE attribute_id IN "
        "(SELECT id FROM attributes WHERE slug LIKE 'test-var-opt-%')"
    )
    db_cursor.execute("DELETE FROM attributes WHERE slug LIKE 'test-var-opt-%'")
    db_cursor.execute("DELETE FROM products WHERE slug LIKE 'var-product-opt-%'")
    db_connection.commit()


@pytest.fixture(autouse=True)
def cleanup(db_cursor, db_connection):
    _clean_var_opt_fixtures(db_cursor, db_connection)
    yield
    _clean_var_opt_fixtures(db_cursor, db_connection)


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _group_url(product_id: int, path: str = "") -> str:
    return f"/api/v1/admin/products/{product_id}/grouping{path}"


def _make_group(db_cursor, db_connection, pids, *, option_attribute_id=None):
    db_cursor.execute(
        "INSERT INTO product_variation_groups (group_name, main_variant_id, option_attribute_id) "
        "VALUES ('Test group', %s, %s) RETURNING id",
        (pids[0], option_attribute_id),
    )
    gid = db_cursor.fetchone()["id"]
    for idx, pid in enumerate(pids):
        db_cursor.execute(
            "INSERT INTO product_variation_group_members (group_id, product_id, sort_order) "
            "VALUES (%s, %s, %s)",
            (gid, pid, idx),
        )
    db_connection.commit()
    return gid


def _ensure_catalog_attribute(db_cursor, db_connection, slug: str, display_name: str) -> int:
    db_cursor.execute(
        "INSERT INTO attributes (name, slug, type, is_filterable, sort_order, created_at, updated_at) "
        "VALUES (%s, %s, 'select', TRUE, 0, NOW(), NOW()) "
        "ON CONFLICT (slug) DO UPDATE SET name = EXCLUDED.name RETURNING id",
        (display_name, slug),
    )
    aid = db_cursor.fetchone()["id"]
    db_connection.commit()
    return aid


def _set_product_attr_enum(db_cursor, db_connection, product_id: int, attribute_id: int, value: str):
    db_cursor.execute(
        "SELECT id FROM attribute_values WHERE attribute_id = %s AND value = %s",
        (attribute_id, value),
    )
    row = db_cursor.fetchone()
    if row:
        vid = row["id"]
    else:
        db_cursor.execute(
            "INSERT INTO attribute_values (attribute_id, value, slug, sort, is_active, created_at, updated_at) "
            "VALUES (%s, %s, %s, 0, TRUE, NOW(), NOW()) RETURNING id",
            (attribute_id, value, f"{attribute_id}-{value}"[:120]),
        )
        vid = db_cursor.fetchone()["id"]
    db_cursor.execute(
        "DELETE FROM product_attributes WHERE product_id = %s AND attribute_id = %s",
        (product_id, attribute_id),
    )
    db_cursor.execute(
        "INSERT INTO product_attributes (product_id, attribute_id, attribute_value_id) "
        "VALUES (%s, %s, %s)",
        (product_id, attribute_id, vid),
    )
    db_connection.commit()


class TestOptionAttributeApi:
    def test_create_group_with_option_attribute(
        self, sample_products, admin_token, db_cursor, db_connection
    ):
        color_id = _ensure_catalog_attribute(
            db_cursor, db_connection, "test-var-opt-color", "Колір test-var-opt-color"
        )
        pid = sample_products[0]
        resp = client.post(
            _group_url(pid, "/groups"),
            json={
                "group_name": "Colors",
                "member_ids": sample_products[:2],
                "main_variant_id": sample_products[0],
                "option_attribute_id": color_id,
            },
            headers=_headers(admin_token),
        )
        assert resp.status_code == 200, resp.text
        gid = resp.json()["group_id"]
        db_cursor.execute(
            "SELECT option_attribute_id FROM product_variation_groups WHERE id = %s",
            (gid,),
        )
        assert db_cursor.fetchone()["option_attribute_id"] == color_id

    def test_save_and_reload_option_attribute(
        self, sample_products, admin_token, db_cursor, db_connection
    ):
        gid = _make_group(db_cursor, db_connection, sample_products[:2])
        size_id = _ensure_catalog_attribute(
            db_cursor, db_connection, "test-var-opt-size", "Розмір test-var-opt-size"
        )
        pid = sample_products[0]
        put = client.put(
            _group_url(pid, f"/groups/{gid}/option-attribute"),
            json={"attribute_id": size_id},
            headers=_headers(admin_token),
        )
        assert put.status_code == 200, put.text
        get = client.get(
            _group_url(pid, f"/groups/{gid}"),
            headers=_headers(admin_token),
        )
        assert get.status_code == 200, get.text
        body = get.json()
        assert body["group"]["option_attribute_id"] == size_id
        assert body["effective_option_attribute_id"] == size_id
        assert body["effective_option_attribute_name"] == "Розмір test-var-opt-size"

    def test_legacy_group_defaults_to_length(
        self, db_cursor, db_connection, sample_products
    ):
        gid = _make_group(db_cursor, db_connection, sample_products[:2], option_attribute_id=None)
        db_cursor.execute(
            "SELECT id FROM attributes WHERE id = %s",
            (pv.LENGTH_ATTRIBUTE_ID,),
        )
        if not db_cursor.fetchone():
            pytest.skip("Length attribute 179 not in test DB")
        for pid, length in zip(sample_products[:2], ("1.5 м", "3 м")):
            db_cursor.execute(
                "DELETE FROM product_attributes WHERE product_id = %s AND attribute_id = %s",
                (pid, pv.LENGTH_ATTRIBUTE_ID),
            )
            db_cursor.execute(
                "INSERT INTO product_attributes (product_id, attribute_id, value_text) "
                "VALUES (%s, %s, %s)",
                (pid, pv.LENGTH_ATTRIBUTE_ID, length),
            )
        db_connection.commit()
        payload = pv.load_variation_group_for_product(db_cursor, sample_products[0])
        assert payload is not None
        assert payload["option_attribute_id"] == pv.LENGTH_ATTRIBUTE_ID
        labels = {m["label"] for m in payload["members"]}
        assert labels == {"1.5 м", "3 м"}

    def test_color_group_labels_and_prices(
        self, db_cursor, db_connection, sample_products
    ):
        color_id = _ensure_catalog_attribute(
            db_cursor, db_connection, "test-var-opt-color2", "Колір test-var-opt-color2"
        )
        _set_product_attr_enum(db_cursor, db_connection, sample_products[0], color_id, "Чорний")
        _set_product_attr_enum(db_cursor, db_connection, sample_products[1], color_id, "Білий")
        _make_group(
            db_cursor,
            db_connection,
            sample_products[:2],
            option_attribute_id=color_id,
        )
        payload = pv.load_variation_group_for_product(db_cursor, sample_products[0])
        assert payload["option_name"] == "Колір test-var-opt-color2"
        by_label = {m["label"]: m for m in payload["members"]}
        assert by_label["Чорний"]["price"] == 1000
        assert by_label["Білий"]["price"] == 2000
        assert "SKU-V" in (by_label["Чорний"]["sku"] or "")
        assert "SKU-V" in (by_label["Білий"]["sku"] or "")

    def test_missing_value_warning(
        self, sample_products, admin_token, db_cursor, db_connection
    ):
        color_id = _ensure_catalog_attribute(
            db_cursor, db_connection, "test-var-opt-color3", "Колір test-var-opt-color3"
        )
        _set_product_attr_enum(db_cursor, db_connection, sample_products[0], color_id, "Чорний")
        gid = _make_group(
            db_cursor,
            db_connection,
            sample_products[:2],
            option_attribute_id=color_id,
        )
        resp = client.get(
            _group_url(sample_products[0], f"/groups/{gid}"),
            headers=_headers(admin_token),
        )
        validation = resp.json()["option_validation"]
        assert any(m["product_id"] == sample_products[1] for m in validation["missing_values"])

    def test_duplicate_label_warning(
        self, sample_products, admin_token, db_cursor, db_connection
    ):
        color_id = _ensure_catalog_attribute(
            db_cursor, db_connection, "test-var-opt-color4", "Колір test-var-opt-color4"
        )
        _set_product_attr_enum(db_cursor, db_connection, sample_products[0], color_id, "Синій")
        _set_product_attr_enum(db_cursor, db_connection, sample_products[1], color_id, "Синій")
        gid = _make_group(
            db_cursor,
            db_connection,
            sample_products[:2],
            option_attribute_id=color_id,
        )
        resp = client.get(
            _group_url(sample_products[0], f"/groups/{gid}"),
            headers=_headers(admin_token),
        )
        dups = resp.json()["option_validation"]["duplicate_labels"]
        assert len(dups) == 1
        assert dups[0]["label"] == "Синій"
