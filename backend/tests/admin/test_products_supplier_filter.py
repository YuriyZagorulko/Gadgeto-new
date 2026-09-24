"""Tests for supplier filtering in the admin products list endpoint."""

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.api.admin.deps import require_admin
from app.main import app


class FakeCursor:
    def __init__(self, rows):
        self._pending = []
        self._rows = rows
        self.queries = []
        self.params = []

    def execute(self, sql, params=()):
        self.queries.append(" ".join(sql.split()))
        self.params.append(list(params))
        if "SELECT count(*)" in sql:
            self._pending = [{"count": len(self._rows)}]
        else:
            self._pending = self._rows

    def fetchone(self):
        return self._pending[0] if self._pending else None

    def fetchall(self):
        return self._pending


class FakeConnection:
    def __init__(self, cursor):
        self._cursor = cursor
        self.closed = False

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def override_admin_auth():
    app.dependency_overrides[require_admin] = lambda: {
        "id": 1,
        "email": "admin@test.com",
        "role": "admin",
    }
    yield
    app.dependency_overrides.pop(require_admin, None)


@pytest.fixture
def client():
    # No lifespan context: these are isolated endpoint tests and must not run
    # application startup jobs.
    return TestClient(app)


def _request(client, params):
    row = {
        "id": 42,
        "sku": "SKU-42",
        "name": "Test product",
        "slug": "test-product",
        "price": 1000,
        "old_price": None,
        "stock_status": "in_stock",
        "stock_qty": 5,
        "status": "PUBLISHED",
        "is_active": True,
        "updated_at": "2026-01-01T00:00:00",
        "brand_name": None,
        "image": None,
        "categories": None,
    }
    cursor = FakeCursor([row])
    connection = FakeConnection(cursor)
    with patch(
        "app.api.admin.products.admin_cursor",
        return_value=(connection, cursor),
    ):
        response = client.get("/api/v1/admin/products", params=params)

    assert response.status_code == 200
    assert response.json()["items"] == [row]
    assert connection.closed is True
    return cursor


def test_supplier_filter_is_applied_to_count_and_product_queries(client):
    cursor = _request(client, {"supplier_id": 7})

    assert len(cursor.queries) == 2
    assert all("p.supplier_id=%s" in query for query in cursor.queries)
    assert cursor.params == [[7], [7, 20, 0]]


def test_supplier_combines_with_category_status_availability_sort_and_pagination(client):
    cursor = _request(
        client,
        {
            "page": 2,
            "per_page": 25,
            "search": "ноутбук",
            "category_id": 12,
            "brand_id": 4,
            "supplier_id": 7,
            "status": "PUBLISHED",
            "stock": "in_stock",
            "sort": "name",
            "order": "asc",
        },
    )

    count_sql, products_sql = cursor.queries
    for condition in (
        "(p.name ILIKE %s OR p.sku ILIKE %s)",
        "pc.category_id=%s",
        "p.brand_id=%s",
        "p.supplier_id=%s",
        "p.status=%s",
        "p.stock_status='in_stock'",
    ):
        assert condition in count_sql
        assert condition in products_sql

    expected_filter_params = ["%ноутбук%", "%ноутбук%", 12, 4, 7, "PUBLISHED"]
    assert cursor.params[0] == expected_filter_params
    assert cursor.params[1] == expected_filter_params + [25, 25]
    assert "ORDER BY p.name ASC NULLS LAST, p.id ASC" in products_sql
    assert "LIMIT %s OFFSET %s" in products_sql


def test_omitting_supplier_keeps_products_without_supplier_in_results(client):
    cursor = _request(client, {"status": "DRAFT"})

    assert all("p.supplier_id=%s" not in query for query in cursor.queries)
    assert cursor.params == [["DRAFT"], ["DRAFT", 20, 0]]


def test_supplier_id_must_be_positive(client):
    response = client.get("/api/v1/admin/products", params={"supplier_id": 0})

    assert response.status_code == 422
