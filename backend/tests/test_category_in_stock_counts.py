"""Integration tests for in-stock category subtree counters."""

import uuid

import pytest

from app.services.category_counts import (
    live_in_stock_subtree_count,
    live_visible_subtree_count,
)


TOKEN = "zqinstockcnt"


@pytest.fixture
def stock_tree(db_cursor):
    """Parent/child categories with mixed product eligibility."""
    cur = db_cursor
    suffix = uuid.uuid4().hex[:8]

    def _cat(name, slug, parent_id=None):
        cur.execute(
            "INSERT INTO categories (name, slug, parent_id, is_active, sort_order, "
            "created_at, updated_at) VALUES (%s, %s, %s, true, 0, NOW(), NOW()) "
            "RETURNING id",
            (name, f"{TOKEN}-{slug}-{suffix}", parent_id),
        )
        return cur.fetchone()["id"]

    parent_id = _cat("Parent", "parent")
    child_id = _cat("Child", "child", parent_id)

    cur.execute(
        "INSERT INTO brands (name, slug, is_active, created_at, updated_at) "
        "VALUES (%s, %s, true, NOW(), NOW()) RETURNING id",
        (f"Brand {suffix}", f"{TOKEN}-brand-{suffix}"),
    )
    brand_id = cur.fetchone()["id"]

    def _product(key, stock_status, category_id, is_active=True, is_visible=True):
        cur.execute(
            "INSERT INTO products (name, slug, sku, price, currency, stock_status, stock_qty,"
            " is_active, is_visible, status, brand_id, created_at, updated_at) "
            "VALUES (%s, %s, %s, 1000, 'UAH', %s, %s, %s, %s, 'PUBLISHED', %s, NOW(), NOW()) "
            "RETURNING id",
            (
                f"P {key}",
                f"{TOKEN}-{key}-{suffix}",
                f"{TOKEN}-{key}",
                stock_status,
                5 if stock_status == "in_stock" else 0,
                is_active,
                is_visible,
                brand_id,
            ),
        )
        pid = cur.fetchone()["id"]
        cur.execute(
            "INSERT INTO product_categories (product_id, category_id, created_at, updated_at) "
            "VALUES (%s, %s, NOW(), NOW())",
            (pid, category_id),
        )
        return pid

    ids = {
        "in_child": _product("in-child", "in_stock", child_id),
        "out_child": _product("out-child", "out_of_stock", child_id),
        "pre_child": _product("pre-child", "pre_order", child_id),
        "hidden": _product("hidden", "in_stock", child_id, is_visible=False),
        "inactive": _product("inactive", "in_stock", child_id, is_active=False),
        "dual": _product("dual", "in_stock", child_id),
    }
    cur.execute(
        "INSERT INTO product_categories (product_id, category_id, created_at, updated_at) "
        "VALUES (%s, %s, NOW(), NOW())",
        (ids["dual"], parent_id),
    )

    return {"parent_id": parent_id, "child_id": child_id}


def test_in_stock_counts_only_available_products(db_cursor, stock_tree):
    parent = stock_tree["parent_id"]
    child = stock_tree["child_id"]

    assert live_in_stock_subtree_count(db_cursor, child) == 2
    assert live_visible_subtree_count(db_cursor, child) == 4
    assert live_in_stock_subtree_count(db_cursor, parent) == 2
    assert live_visible_subtree_count(db_cursor, parent) == 4


def test_empty_category_reports_zero_in_stock(db_cursor):
    suffix = uuid.uuid4().hex[:8]
    db_cursor.execute(
        "INSERT INTO categories (name, slug, is_active, sort_order, created_at, updated_at) "
        "VALUES (%s, %s, true, 0, NOW(), NOW()) RETURNING id",
        (f"Empty root {suffix}", f"{TOKEN}-empty-{suffix}"),
    )
    cat_id = db_cursor.fetchone()["id"]
    assert live_in_stock_subtree_count(db_cursor, cat_id) == 0
    assert live_visible_subtree_count(db_cursor, cat_id) == 0
