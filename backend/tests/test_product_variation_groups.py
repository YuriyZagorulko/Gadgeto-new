"""Tests for product variation grouping API.

Covers group CRUD and membership management:
- create / list / get / rename / delete group
- add / remove member
- set main variant
- update member order
- group status for a product

Uses transactional isolation via ``db_connection`` fixture and seeds rows
directly with psycopg2, then calls the admin API through TestClient.
"""

import hashlib

import pytest
from fastapi.testclient import TestClient

from app.main import app


class _PoolSafeClient(TestClient):
    """TestClient that drops the async connection pool between requests."""

    def request(self, *args, **kwargs):
        try:
            return super().request(*args, **kwargs)
        finally:
            _dispose_async_engine()


def _dispose_async_engine() -> None:
    try:
        from app.core.database import engine as _async_engine
    except Exception:
        return
    pool = getattr(getattr(_async_engine, "sync_engine", None), "pool", None)
    if pool is not None:
        try:
            pool.dispose()
        except Exception:
            pass


client = _PoolSafeClient(app)


# ── Fixtures ──


@pytest.fixture
def admin_user(db_cursor, db_connection):
    """Create an admin user and return its ID."""
    db_cursor.execute(
        "INSERT INTO users (email, password_hash, full_name, role, status, created_at, updated_at) "
        "VALUES ('admin@example.com', 'hash', 'Admin User', 'ADMIN', 'ACTIVE', NOW(), NOW()) RETURNING id"
    )
    uid = db_cursor.fetchone()["id"]
    db_connection.commit()
    return uid


@pytest.fixture
def admin_token(db_cursor, db_connection, admin_user):
    """Create a Bearer session token for the admin user."""
    token = "admin_token_12345"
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
    """Create 3 sample products and return their IDs."""
    ids = []
    for i in range(1, 4):
        db_cursor.execute(
            "INSERT INTO products (name, slug, price, currency, stock_qty, status, "
            "is_active, is_visible, created_at, updated_at) "
            "VALUES (%s, %s, 1000, 'UAH', 1, 'PUBLISHED', true, true, NOW(), NOW()) RETURNING id",
            (f"Product {i}", f"product-{i}"),
        )
        ids.append(db_cursor.fetchone()["id"])
    db_connection.commit()
    return ids


@pytest.fixture(autouse=True)
def cleanup(db_cursor, db_connection):
    yield
    db_cursor.execute("DELETE FROM product_variation_group_members")
    db_cursor.execute("DELETE FROM product_variation_groups")
    db_cursor.execute(
        "DELETE FROM sessions WHERE user_id IN "
        "(SELECT id FROM users WHERE email = 'admin@example.com')"
    )
    db_cursor.execute("DELETE FROM users WHERE email = 'admin@example.com'")
    db_cursor.execute("DELETE FROM products WHERE slug LIKE 'product-%'")
    db_connection.commit()


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _group_url(product_id: int, path: str = "") -> str:
    return f"/api/v1/admin/products/{product_id}/grouping{path}"


# ── Tests ──


class TestGroupStatus:
    def test_no_group_returns_null(self, db_cursor, db_connection, sample_products, admin_token):
        pid = sample_products[0]
        resp = client.get(_group_url(pid, "/status"), headers=_headers(admin_token))
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["group_id"] is None
        assert data["group_name"] is None
        assert data["main_variant_id"] is None


class TestCreateGroup:
    def test_create_group_success(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        pid = sample_products[0]
        payload = {
            "group_name": "Summer variants",
            "member_ids": [sample_products[0], sample_products[1]],
            "main_variant_id": sample_products[0],
        }
        resp = client.post(
            _group_url(pid, "/groups"), json=payload, headers=_headers(admin_token)
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert "group_id" in data

        db_cursor.execute(
            "SELECT COUNT(*) FROM product_variation_group_members WHERE group_id = %s",
            (data["group_id"],),
        )
        assert db_cursor.fetchone()["count"] == 2

    def test_create_group_empty_name(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        pid = sample_products[0]
        payload = {
            "group_name": "",
            "member_ids": [sample_products[0], sample_products[1]],
            "main_variant_id": sample_products[0],
        }
        resp = client.post(
            _group_url(pid, "/groups"), json=payload, headers=_headers(admin_token)
        )
        assert resp.status_code == 400, resp.text
        assert "назва групи" in resp.json()["detail"]

    def test_create_group_main_not_in_members(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        pid = sample_products[0]
        payload = {
            "group_name": "Summer variants",
            "member_ids": [sample_products[0], sample_products[1]],
            "main_variant_id": sample_products[2],
        }
        resp = client.post(
            _group_url(pid, "/groups"), json=payload, headers=_headers(admin_token)
        )
        assert resp.status_code == 400, resp.text
        assert "Головний товар має бути одним з вибраних" in resp.json()["detail"]

    def test_create_group_nonexistent_member(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        pid = sample_products[0]
        payload = {
            "group_name": "Summer variants",
            "member_ids": [sample_products[0], 99999],
            "main_variant_id": sample_products[0],
        }
        resp = client.post(
            _group_url(pid, "/groups"), json=payload, headers=_headers(admin_token)
        )
        assert resp.status_code == 400, resp.text

    def test_create_group_unauthorized(self, sample_products):
        pid = sample_products[0]
        payload = {
            "group_name": "Summer variants",
            "member_ids": [pid],
            "main_variant_id": pid,
        }
        resp = client.post(
            _group_url(pid, "/groups"), json=payload, headers={"Authorization": "Bearer wrong"}
        )
        assert resp.status_code == 401, resp.text


class TestListGroups:
    def test_empty_list(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        pid = sample_products[0]
        resp = client.get(_group_url(pid, "/groups"), headers=_headers(admin_token))
        assert resp.status_code == 200, resp.text
        assert resp.json()["items"] == []

    def test_list_groups_with_membership(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        db_cursor.execute(
            "INSERT INTO product_variation_groups (group_name, main_variant_id) "
            "VALUES ('G1', %s) RETURNING id",
            (sample_products[0],),
        )
        gid = db_cursor.fetchone()["id"]
        db_cursor.execute(
            "INSERT INTO product_variation_group_members (group_id, product_id, sort_order) "
            "VALUES (%s, %s, 0), (%s, %s, 1)",
            (gid, sample_products[0], gid, sample_products[1]),
        )
        db_connection.commit()

        pid = sample_products[0]
        resp = client.get(_group_url(pid, "/groups"), headers=_headers(admin_token))
        assert resp.status_code == 200, resp.text
        items = resp.json()["items"]
        assert len(items) == 1
        assert items[0]["group_name"] == "G1"
        assert items[0]["main_variant_id"] == sample_products[0]
        assert len(items[0]["products"]) == 1  # product-centric list


class TestGetGroup:
    def test_get_group_success(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        db_cursor.execute(
            "INSERT INTO product_variation_groups (group_name, main_variant_id) "
            "VALUES ('G1', %s) RETURNING id",
            (sample_products[0],),
        )
        gid = db_cursor.fetchone()["id"]
        db_cursor.execute(
            "INSERT INTO product_variation_group_members (group_id, product_id, sort_order) "
            "VALUES (%s, %s, 0)",
            (gid, sample_products[0]),
        )
        db_connection.commit()

        pid = sample_products[0]
        resp = client.get(
            _group_url(pid, f"/groups/{gid}"), headers=_headers(admin_token)
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["group"]["id"] == gid
        assert data["group"]["group_name"] == "G1"
        assert len(data["members"]) == 1
        assert data["members"][0]["is_main"] is True

    def test_get_group_not_found(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        pid = sample_products[0]
        resp = client.get(
            _group_url(pid, "/groups/99999"), headers=_headers(admin_token)
        )
        assert resp.status_code == 404, resp.text


class TestRenameGroup:
    def test_rename_group_success(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        db_cursor.execute(
            "INSERT INTO product_variation_groups (group_name, main_variant_id) "
            "VALUES ('Old', %s) RETURNING id",
            (sample_products[0],),
        )
        gid = db_cursor.fetchone()["id"]
        db_connection.commit()

        pid = sample_products[0]
        resp = client.put(
            _group_url(pid, f"/groups/{gid}/name"),
            json={"group_name": "New Name"},
            headers=_headers(admin_token),
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["ok"] is True

        db_cursor.execute(
            "SELECT group_name FROM product_variation_groups WHERE id = %s", (gid,)
        )
        assert db_cursor.fetchone()["group_name"] == "New Name"

    def test_rename_group_empty_name(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        db_cursor.execute(
            "INSERT INTO product_variation_groups (group_name, main_variant_id) "
            "VALUES ('Old', %s) RETURNING id",
            (sample_products[0],),
        )
        gid = db_cursor.fetchone()["id"]
        db_connection.commit()

        pid = sample_products[0]
        resp = client.put(
            _group_url(pid, f"/groups/{gid}/name"),
            json={"group_name": "   "},
            headers=_headers(admin_token),
        )
        assert resp.status_code == 400, resp.text

    def test_rename_group_not_found(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        pid = sample_products[0]
        resp = client.put(
            _group_url(pid, "/groups/99999/name"),
            json={"group_name": "X"},
            headers=_headers(admin_token),
        )
        assert resp.status_code == 404, resp.text


class TestAddProductToGroup:
    def test_add_product_success(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        db_cursor.execute(
            "INSERT INTO product_variation_groups (group_name, main_variant_id) "
            "VALUES ('G1', %s) RETURNING id",
            (sample_products[0],),
        )
        gid = db_cursor.fetchone()["id"]
        db_connection.commit()

        pid = sample_products[0]
        resp = client.post(
            _group_url(pid, f"/groups/{gid}/add-product"),
            json={"product_id": sample_products[1], "sort_order": 1},
            headers=_headers(admin_token),
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["ok"] is True

        db_cursor.execute(
            "SELECT sort_order FROM product_variation_group_members "
            "WHERE group_id = %s AND product_id = %s",
            (gid, sample_products[1]),
        )
        row = db_cursor.fetchone()
        assert row is not None
        assert row["sort_order"] == 1

    def test_add_product_duplicate(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        db_cursor.execute(
            "INSERT INTO product_variation_groups (group_name, main_variant_id) "
            "VALUES ('G1', %s) RETURNING id",
            (sample_products[0],),
        )
        gid = db_cursor.fetchone()["id"]
        db_cursor.execute(
            "INSERT INTO product_variation_group_members (group_id, product_id, sort_order) "
            "VALUES (%s, %s, 0)",
            (gid, sample_products[1]),
        )
        db_connection.commit()

        pid = sample_products[0]
        resp = client.post(
            _group_url(pid, f"/groups/{gid}/add-product"),
            json={"product_id": sample_products[1]},
            headers=_headers(admin_token),
        )
        assert resp.status_code == 400, resp.text
        assert "вже додано до групи" in resp.json()["detail"]

    def test_add_product_group_not_found(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        pid = sample_products[0]
        resp = client.post(
            _group_url(pid, "/groups/99999/add-product"),
            json={"product_id": sample_products[1]},
            headers=_headers(admin_token),
        )
        assert resp.status_code == 404, resp.text


class TestRemoveProductFromGroup:
    def test_remove_product_success(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        db_cursor.execute(
            "INSERT INTO product_variation_groups (group_name, main_variant_id) "
            "VALUES ('G1', %s) RETURNING id",
            (sample_products[0],),
        )
        gid = db_cursor.fetchone()["id"]
        db_cursor.execute(
            "INSERT INTO product_variation_group_members (group_id, product_id, sort_order) "
            "VALUES (%s, %s, 0), (%s, %s, 1)",
            (gid, sample_products[0], gid, sample_products[1]),
        )
        db_connection.commit()

        pid = sample_products[0]
        resp = client.request("DELETE",
            _group_url(pid, f"/groups/{gid}/remove-product"),
            json={"product_id": sample_products[1]},
            headers=_headers(admin_token),
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["ok"] is True

        db_cursor.execute(
            "SELECT COUNT(*) FROM product_variation_group_members WHERE group_id = %s",
            (gid,),
        )
        assert db_cursor.fetchone()["count"] == 1

    def test_remove_product_not_member(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        db_cursor.execute(
            "INSERT INTO product_variation_groups (group_name, main_variant_id) "
            "VALUES ('G1', %s) RETURNING id",
            (sample_products[0],),
        )
        gid = db_cursor.fetchone()["id"]
        db_connection.commit()

        pid = sample_products[0]
        resp = client.request("DELETE",
            _group_url(pid, f"/groups/{gid}/remove-product"),
            json={"product_id": sample_products[1]},
            headers=_headers(admin_token),
        )
        assert resp.status_code == 400, resp.text
        assert "не входить до групи" in resp.json()["detail"]


class TestSetMainVariant:
    def test_set_main_variant_success(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        db_cursor.execute(
            "INSERT INTO product_variation_groups (group_name, main_variant_id) "
            "VALUES ('G1', NULL) RETURNING id",
            (sample_products[0],),
        )
        gid = db_cursor.fetchone()["id"]
        db_cursor.execute(
            "INSERT INTO product_variation_group_members (group_id, product_id, sort_order) "
            "VALUES (%s, %s, 0), (%s, %s, 1)",
            (gid, sample_products[0], gid, sample_products[1]),
        )
        db_connection.commit()

        pid = sample_products[1]
        resp = client.put(
            _group_url(pid, f"/groups/{gid}/main"),
            headers=_headers(admin_token),
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["ok"] is True
        assert resp.json()["main_variant_id"] == sample_products[1]

        db_cursor.execute(
            "SELECT sort_order FROM product_variation_group_members WHERE group_id=%s AND product_id=%s",
            (gid, sample_products[1]),
        )
        assert db_cursor.fetchone()["sort_order"] == 1  # was set during insert

    def test_set_main_variant_not_member(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        db_cursor.execute(
            "INSERT INTO product_variation_groups (group_name, main_variant_id) "
            "VALUES ('G1', %s) RETURNING id",
            (sample_products[0],),
        )
        gid = db_cursor.fetchone()["id"]
        db_connection.commit()

        pid = sample_products[2]
        resp = client.put(
            _group_url(pid, f"/groups/{gid}/main"),
            headers=_headers(admin_token),
        )
        assert resp.status_code == 400, resp.text
        assert "не входить до групи" in resp.json()["detail"]


class TestUpdateMemberOrder:
    def test_update_member_order_success(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        db_cursor.execute(
            "INSERT INTO product_variation_groups (group_name, main_variant_id) "
            "VALUES ('G1', %s) RETURNING id",
            (sample_products[0],),
        )
        gid = db_cursor.fetchone()["id"]
        db_cursor.execute(
            "INSERT INTO product_variation_group_members (group_id, product_id, sort_order) "
            "VALUES (%s, %s, 0), (%s, %s, 1), (%s, %s, 2)",
            (gid, sample_products[0], gid, sample_products[1], gid, sample_products[2]),
        )
        db_connection.commit()

        pid = sample_products[0]
        resp = client.put(
            _group_url(pid, f"/groups/{gid}/members/order"),
            json={"product_id": sample_products[2], "sort_order": 0},
            headers=_headers(admin_token),
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["ok"] is True

        db_cursor.execute(
            "SELECT product_id, sort_order FROM product_variation_group_members "
            "WHERE group_id = %s ORDER BY sort_order",
            (gid,),
        )
        rows = db_cursor.fetchall()
        # Deterministic reindex: the moved member lands at the requested
        # position and the whole list is rewritten to contiguous 0..n-1.
        assert [r["product_id"] for r in rows] == [
            sample_products[2],
            sample_products[0],
            sample_products[1],
        ]
        assert [r["sort_order"] for r in rows] == [0, 1, 2]


class TestDeleteGroup:
    def test_delete_group_success(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        db_cursor.execute(
            "INSERT INTO product_variation_groups (group_name, main_variant_id) "
            "VALUES ('G1', %s) RETURNING id",
            (sample_products[0],),
        )
        gid = db_cursor.fetchone()["id"]
        db_cursor.execute(
            "INSERT INTO product_variation_group_members (group_id, product_id, sort_order) "
            "VALUES (%s, %s, 0), (%s, %s, 1)",
            (gid, sample_products[0], gid, sample_products[1]),
        )
        db_connection.commit()

        pid = sample_products[0]
        resp = client.request("DELETE",
            _group_url(pid, f"/groups/{gid}"), json={}, headers=_headers(admin_token)
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["ok"] is True

        db_cursor.execute(
            "SELECT COUNT(*) FROM product_variation_groups WHERE id = %s", (gid,)
        )
        assert db_cursor.fetchone()["count"] == 0
        db_cursor.execute(
            "SELECT COUNT(*) FROM product_variation_group_members WHERE group_id = %s",
            (gid,),
        )
        assert db_cursor.fetchone()["count"] == 0

    def test_delete_group_not_found(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        pid = sample_products[0]
        resp = client.request("DELETE",
            _group_url(pid, "/groups/99999"), json={}, headers=_headers(admin_token)
        )
        assert resp.status_code == 404, resp.text


class TestUniqueConstraint:
    """Один товар може належати максимум до однієї групи (UNIQUE на product_id)."""

    def test_product_already_in_group_cannot_join_another(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        db_cursor.execute(
            "INSERT INTO product_variation_groups (group_name, main_variant_id) "
            "VALUES ('G1', %s) RETURNING id",
            (sample_products[0],),
        )
        gid1 = db_cursor.fetchone()["id"]
        db_cursor.execute(
            "INSERT INTO product_variation_group_members (group_id, product_id, sort_order) "
            "VALUES (%s, %s, 0)",
            (gid1, sample_products[0]),
        )
        db_connection.commit()

        db_cursor.execute(
            "INSERT INTO product_variation_groups (group_name, main_variant_id) "
            "VALUES ('G2', %s) RETURNING id",
            (sample_products[1],),
        )
        gid2 = db_cursor.fetchone()["id"]
        db_connection.commit()

        pid = sample_products[1]
        resp = client.post(
            _group_url(pid, f"/groups/{gid2}/add-product"),
            json={"product_id": sample_products[0]},
            headers=_headers(admin_token),
        )
        assert resp.status_code == 400, resp.text
        assert "вже належить до групи" in resp.json()["detail"]

    def test_create_group_with_product_already_in_group(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        db_cursor.execute(
            "INSERT INTO product_variation_groups (group_name, main_variant_id) "
            "VALUES ('G1', %s) RETURNING id",
            (sample_products[0],),
        )
        gid1 = db_cursor.fetchone()["id"]
        db_cursor.execute(
            "INSERT INTO product_variation_group_members (group_id, product_id, sort_order) "
            "VALUES (%s, %s, 0)",
            (gid1, sample_products[0]),
        )
        db_connection.commit()

        pid = sample_products[1]
        resp = client.post(
            _group_url(pid, "/groups"),
            json={
                "group_name": "G2",
                "member_ids": [sample_products[0], sample_products[1]],
                "main_variant_id": sample_products[1],
            },
            headers=_headers(admin_token),
        )
        assert resp.status_code == 400, resp.text
        assert "вже належить до групи" in resp.json()["detail"]

        db_cursor.execute(
            "SELECT COUNT(*) FROM product_variation_groups WHERE group_name = 'G2'"
        )
        assert db_cursor.fetchone()["count"] == 0


class TestMainVariantReset:
    """Скидання головного варіанту при видаленні учасника."""

    def test_main_variant_reset_on_member_removal(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        db_cursor.execute(
            "INSERT INTO product_variation_groups (group_name, main_variant_id) "
            "VALUES ('G1', %s) RETURNING id",
            (sample_products[0],),
        )
        gid = db_cursor.fetchone()["id"]
        db_cursor.execute(
            "INSERT INTO product_variation_group_members (group_id, product_id, sort_order) "
            "VALUES (%s, %s, 0), (%s, %s, 1)",
            (gid, sample_products[0], gid, sample_products[1]),
        )
        db_connection.commit()

        db_cursor.execute(
            "SELECT main_variant_id FROM product_variation_groups WHERE id = %s",
            (gid,),
        )
        assert db_cursor.fetchone()["main_variant_id"] == sample_products[0]

        pid = sample_products[0]
        resp = client.request("DELETE",
            _group_url(pid, f"/groups/{gid}/remove-product"),
            json={"product_id": sample_products[0]},
            headers=_headers(admin_token),
        )
        assert resp.status_code == 200, resp.text

        db_cursor.execute(
            "SELECT main_variant_id FROM product_variation_groups WHERE id = %s",
            (gid,),
        )
        assert db_cursor.fetchone()["main_variant_id"] is None

    def test_group_deleted_with_all_members(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        db_cursor.execute(
            "INSERT INTO product_variation_groups (group_name, main_variant_id) "
            "VALUES ('G1', %s) RETURNING id",
            (sample_products[0],),
        )
        gid = db_cursor.fetchone()["id"]
        db_cursor.execute(
            "INSERT INTO product_variation_group_members (group_id, product_id, sort_order) "
            "VALUES (%s, %s, 0), (%s, %s, 1)",
            (gid, sample_products[0], gid, sample_products[1]),
        )
        db_connection.commit()

        pid = sample_products[0]
        resp = client.request("DELETE",
            _group_url(pid, f"/groups/{gid}"), json={}, headers=_headers(admin_token)
        )
        assert resp.status_code == 200, resp.text

        db_cursor.execute(
            "SELECT COUNT(*) FROM product_variation_groups WHERE id = %s", (gid,)
        )
        assert db_cursor.fetchone()["count"] == 0

        # The catalogue products must survive group deletion.
        db_cursor.execute(
            "SELECT COUNT(*) FROM products WHERE id = ANY(%s)",
            (list(sample_products),),
        )
        assert db_cursor.fetchone()["count"] == len(sample_products)
        db_cursor.execute(
            "SELECT COUNT(*) FROM product_variation_group_members WHERE group_id = %s",
            (gid,),
        )
        assert db_cursor.fetchone()["count"] == 0


class TestTransactionRollback:
    """Відкат транзакції при помилці створення групи."""

    def test_create_group_rollback_on_conflict(
        self, db_cursor, db_connection, sample_products, admin_token
    ):
        db_cursor.execute(
            "INSERT INTO product_variation_groups (group_name, main_variant_id) "
            "VALUES ('G1', %s) RETURNING id",
            (sample_products[0],),
        )
        gid1 = db_cursor.fetchone()["id"]
        db_cursor.execute(
            "INSERT INTO product_variation_group_members (group_id, product_id, sort_order) "
            "VALUES (%s, %s, 0)",
            (gid1, sample_products[0]),
        )
        db_connection.commit()

        pid = sample_products[1]
        resp = client.post(
            _group_url(pid, "/groups"),
            json={
                "group_name": "G2",
                "member_ids": [sample_products[0], sample_products[1]],
                "main_variant_id": sample_products[1],
            },
            headers=_headers(admin_token),
        )
        assert resp.status_code == 400, resp.text

        db_cursor.execute(
            "SELECT COUNT(*) FROM product_variation_groups WHERE group_name = 'G2'"
        )
        assert db_cursor.fetchone()["count"] == 0
        db_cursor.execute(
            "SELECT COUNT(*) FROM product_variation_group_members gm "
            "JOIN product_variation_groups g ON gm.group_id = g.id "
            "WHERE g.group_name = 'G2'"
        )
        assert db_cursor.fetchone()["count"] == 0



