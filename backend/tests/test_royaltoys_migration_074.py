"""Migration 074: Royal Toys catalog mappings (isolated test DB, transactional)."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest
import sqlalchemy as sa

from royaltoys_migration_isolation import prepare_royaltoys_migration_test_state

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]
MIGRATIONS = REPO / "migrations" / "versions"
DATA = REPO / "migrations" / "data" / "royaltoys"


def _load_migration(name: str):
    spec = importlib.util.spec_from_file_location(name, MIGRATIONS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


META = json.loads((DATA / "meta.json").read_text(encoding="utf-8"))

_apply_spec = importlib.util.spec_from_file_location(
    "apply_074", REPO / "migrations" / "royaltoys" / "apply_074.py"
)
APPLY = importlib.util.module_from_spec(_apply_spec)
_apply_spec.loader.exec_module(APPLY)


@pytest.fixture()
def db_conn():
    dsn = os.environ["TEST_DATABASE_URL"].replace("+asyncpg", "")
    engine = sa.create_engine(dsn)
    conn = engine.connect()
    trans = conn.begin()
    prepare_royaltoys_migration_test_state(conn)
    try:
        yield conn
    finally:
        trans.rollback()
        conn.close()
        engine.dispose()


def _ensure_supplier(conn):
    conn.execute(
        sa.text(
            "INSERT INTO suppliers (id, code, name, enabled, created_at, updated_at) "
            "VALUES (6, 'royaltoys', 'Royal Toys', FALSE, NOW(), NOW()) "
            "ON CONFLICT (code) DO NOTHING"
        )
    )


def test_payload_meta_counts():
    assert META["stage0_categories"] == 386
    assert META["stage0_attributes"] == 175
    assert META["category_mappings"] == 346
    assert META["attribute_mappings"] == 47
    assert META["value_mappings_total"] == 2066
    assert META["normalization_rules"] == 39
    assert META["new_categories"] == 287
    assert META["new_attributes"] == 26
    assert META["checksum_offers"] == 17985


def test_upgrade_and_idempotent(db_conn):
    _ensure_supplier(db_conn)
    APPLY.upgrade(db_conn)
    APPLY.upgrade(db_conn)
    sid = db_conn.execute(sa.text("SELECT id FROM suppliers WHERE code='royaltoys'")).scalar()
    sc = db_conn.execute(
        sa.text("SELECT COUNT(*) FROM supplier_categories WHERE supplier_id=:s"),
        {"s": sid},
    ).scalar()
    sa_c = db_conn.execute(
        sa.text("SELECT COUNT(*) FROM supplier_attributes WHERE supplier_id=:s"),
        {"s": sid},
    ).scalar()
    cm = db_conn.execute(
        sa.text(
            "SELECT COUNT(*) FROM category_mappings cm "
            "JOIN supplier_categories sc ON sc.id=cm.supplier_category_id "
            "WHERE sc.supplier_id=:s"
        ),
        {"s": sid},
    ).scalar()
    am = db_conn.execute(
        sa.text(
            "SELECT COUNT(*) FROM attribute_mappings am "
            "JOIN supplier_attributes sa ON sa.id=am.supplier_attribute_id "
            "WHERE sa.supplier_id=:s"
        ),
        {"s": sid},
    ).scalar()
    assert sc == META["stage0_categories"]
    assert sa_c == META["stage0_attributes"]
    assert cm == META["category_mappings"]
    assert am == META["attribute_mappings"]


def test_itlink_untouched(db_conn):
    _ensure_supplier(db_conn)
    conn = db_conn
    conn.execute(
        sa.text(
            "INSERT INTO suppliers (code, name, enabled, created_at, updated_at) "
            "VALUES ('itlink-074-guard', 'IT-Link Guard', TRUE, NOW(), NOW()) "
            "ON CONFLICT (code) DO NOTHING"
        )
    )
    it_sid = conn.execute(sa.text("SELECT id FROM suppliers WHERE code='itlink-074-guard'")).scalar()
    conn.execute(
        sa.text(
            "INSERT INTO supplier_categories "
            "(supplier_id, external_id, supplier_name, is_removed, created_at, updated_at) "
            "VALUES (:s, 'GUARD', 'Guard', FALSE, NOW(), NOW()) "
            "ON CONFLICT DO NOTHING"
        ),
        {"s": it_sid},
    )
    before = conn.execute(
        sa.text("SELECT COUNT(*) FROM supplier_categories WHERE supplier_id=:s"),
        {"s": it_sid},
    ).scalar()
    APPLY.upgrade(db_conn)
    after = conn.execute(
        sa.text("SELECT COUNT(*) FROM supplier_categories WHERE supplier_id=:s"),
        {"s": it_sid},
    ).scalar()
    assert after == before


def test_downgrade_removes_royaltoys_mappings(db_conn):
    _ensure_supplier(db_conn)
    APPLY.upgrade(db_conn)
    sid = db_conn.execute(sa.text("SELECT id FROM suppliers WHERE code='royaltoys'")).scalar()
    APPLY.downgrade(db_conn)
    cm = db_conn.execute(
        sa.text(
            "SELECT COUNT(*) FROM category_mappings cm "
            "JOIN supplier_categories sc ON sc.id=cm.supplier_category_id "
            "WHERE sc.supplier_id=:s"
        ),
        {"s": sid},
    ).scalar()
    sc = db_conn.execute(
        sa.text("SELECT COUNT(*) FROM supplier_categories WHERE supplier_id=:s"),
        {"s": sid},
    ).scalar()
    assert cm == 0
    assert sc == 0
    still = db_conn.execute(sa.text("SELECT id FROM suppliers WHERE code='royaltoys'")).scalar()
    assert still is not None


def test_downgrade_preserves_catalog_when_products_reference_it(db_conn):
    _ensure_supplier(db_conn)
    APPLY.upgrade(db_conn)
    sid = db_conn.execute(sa.text("SELECT id FROM suppliers WHERE code='royaltoys'")).scalar()
    utsinka_id = db_conn.execute(sa.text("SELECT id FROM categories WHERE slug='utsinka'")).scalar()
    assert utsinka_id is not None
    new_slug = json.loads((DATA / "new_attributes.json").read_text())[0]["slug"]
    attr_id = db_conn.execute(
        sa.text("SELECT id FROM attributes WHERE slug=:s"),
        {"s": new_slug},
    ).scalar()
    assert attr_id is not None
    pid = db_conn.execute(
        sa.text(
            "INSERT INTO products (supplier_id, supplier_sku, sku, name, slug, price, currency, stock_qty, "
            "status, is_active, is_visible, created_at, updated_at) "
            "VALUES (:sid, 'RT-DEP-1', 'RTOY-RT-DEP-1', 'RT downgrade dep test', 'rt-downgrade-dep-test', 100, 'UAH', 0, "
            "'DRAFT', TRUE, TRUE, NOW(), NOW()) "
            "RETURNING id"
        ),
        {"sid": sid},
    ).scalar()
    db_conn.execute(
        sa.text("INSERT INTO product_categories (product_id, category_id) VALUES (:p, :c)"),
        {"p": pid, "c": utsinka_id},
    )
    db_conn.execute(
        sa.text(
            "INSERT INTO product_attributes (product_id, attribute_id, attribute_value_id, value_text, created_at, updated_at) "
            "VALUES (:p, :a, NULL, 'dep-test', NOW(), NOW())"
        ),
        {"p": pid, "a": attr_id},
    )
    preserved = APPLY.downgrade(db_conn)
    assert "utsinka" in preserved["preserved_categories"]
    assert new_slug in preserved["preserved_attributes"]
    assert db_conn.execute(sa.text("SELECT id FROM products WHERE id=:p"), {"p": pid}).scalar() == pid
    assert db_conn.execute(sa.text("SELECT id FROM categories WHERE slug='utsinka'")).scalar() is not None
    cm = db_conn.execute(
        sa.text(
            "SELECT COUNT(*) FROM category_mappings cm "
            "JOIN supplier_categories sc ON sc.id=cm.supplier_category_id WHERE sc.supplier_id=:s"
        ),
        {"s": sid},
    ).scalar()
    assert cm == 0
    assert db_conn.execute(sa.text("SELECT COUNT(*) FROM supplier_categories WHERE supplier_id=:s"), {"s": sid}).scalar() == 0
