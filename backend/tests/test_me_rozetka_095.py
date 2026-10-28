"""Migration 095 — Me Rozetka price correction and variation visibility."""

import json
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine

from tests.conftest import TEST_DATABASE_URL

APPLY_094 = Path(__file__).resolve().parents[2] / "migrations" / "me" / "apply_094.py"
APPLY_095 = Path(__file__).resolve().parents[2] / "migrations" / "me" / "apply_095.py"
MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "migrations"
    / "versions"
    / "095_me_rozetka_price_and_variations.py"
)
SOURCE_MARKER = "me_rozetka_excel_094"
PRICE_FIX_MARKER = "me_rozetka_price_fixed_v095"


@pytest.fixture
def apply_094():
    return SourceFileLoader("apply_094", str(APPLY_094)).load_module()


@pytest.fixture
def apply_095():
    return SourceFileLoader("apply_095", str(APPLY_095)).load_module()


@pytest.fixture
def sa_connection():
    url = TEST_DATABASE_URL.replace("+asyncpg", "+psycopg2")
    engine = create_engine(url)
    conn = engine.connect()
    trans = conn.begin()
    conn.execute(
        sa.text(
            """
            INSERT INTO suppliers (code, name, enabled, created_at, updated_at)
            VALUES ('me', 'Me', TRUE, NOW(), NOW())
            ON CONFLICT (code) DO NOTHING
            """
        )
    )
    try:
        yield conn
    finally:
        trans.rollback()
        conn.close()
        engine.dispose()


def _scalar(conn, sql, **params):
    return conn.execute(sa.text(sql), params).scalar()


@pytest.mark.unit
def test_migration_095_chains_from_094():
    mod = SourceFileLoader("m095", str(MIGRATION)).load_module()
    assert mod.down_revision == "094_me_rozetka_excel_products"


def test_prices_fixed_to_kopecks_once(sa_connection, apply_094, apply_095):
    """Excel UAH integers → products.price in kopecks (×100), idempotent."""
    apply_094.downgrade(sa_connection)
    apply_094.upgrade(sa_connection)
    apply_095.upgrade(sa_connection)

    me_id = _scalar(sa_connection, "SELECT id FROM suppliers WHERE code = 'me'")
    price = _scalar(
        sa_connection,
        """
        SELECT price FROM products
        WHERE supplier_id = :sid AND supplier_sku = 'ID_666'
        """,
        sid=me_id,
    )
    assert price == 110 * 100

    meta = _scalar(
        sa_connection,
        """
        SELECT meta_json::jsonb ->> :m FROM products
        WHERE supplier_id = :sid AND supplier_sku = 'ID_666'
        """,
        sid=me_id,
        m=PRICE_FIX_MARKER,
    )
    assert meta == "100"

    second = apply_095.upgrade(sa_connection)
    assert second["prices_updated"] == 0
    price2 = _scalar(
        sa_connection,
        """
        SELECT price FROM products
        WHERE supplier_id = :sid AND supplier_sku = 'ID_666'
        """,
        sid=me_id,
    )
    assert price2 == 110 * 100


def test_unrelated_product_price_unchanged(sa_connection, apply_094, apply_095):
    apply_094.downgrade(sa_connection)
    apply_094.upgrade(sa_connection)
    other_id = _scalar(
        sa_connection,
        """
        INSERT INTO suppliers (code, name, enabled, created_at, updated_at)
        VALUES ('other-095', 'Other', TRUE, NOW(), NOW())
        ON CONFLICT (code) DO NOTHING
        RETURNING id
        """
    )
    if other_id is None:
        other_id = _scalar(
            sa_connection, "SELECT id FROM suppliers WHERE code = 'other-095'"
        )
    existing = _scalar(
        sa_connection,
        "SELECT id FROM products WHERE supplier_id = :sid AND supplier_sku = 'X-1'",
        sid=other_id,
    )
    if not existing:
        sa_connection.execute(
            sa.text(
                """
                INSERT INTO products (
                    supplier_id, supplier_sku, sku, name, slug, price, currency,
                    stock_status, stock_qty, is_active, is_visible, status,
                    created_at, updated_at
                ) VALUES (
                    :sid, 'X-1', 'X-1', 'Other product', 'other-product-095-test',
                    99999, 'UAH', 'in_stock', 1, TRUE, TRUE, 'PUBLISHED', NOW(), NOW()
                )
                """
            ),
            {"sid": other_id},
        )
    apply_095.upgrade(sa_connection)
    assert (
        _scalar(
            sa_connection,
            "SELECT price FROM products WHERE supplier_sku = 'X-1'",
        )
        == 99999
    )


def test_variation_visibility_hides_non_main(sa_connection, apply_094, apply_095):
    apply_094.downgrade(sa_connection)
    apply_094.upgrade(sa_connection)
    apply_095.upgrade(sa_connection)
    me_id = _scalar(sa_connection, "SELECT id FROM suppliers WHERE code = 'me'")
    rows = sa_connection.execute(
        sa.text(
            """
            SELECT supplier_sku, is_visible FROM products
            WHERE supplier_id = :sid AND supplier_sku IN ('ID_666','ID_667','ID_668')
            ORDER BY supplier_sku
            """
        ),
        {"sid": me_id},
    ).fetchall()
    vis = {r[0]: r[1] for r in rows}
    assert vis["ID_666"] is True
    assert vis["ID_667"] is False
    assert vis["ID_668"] is False


def test_hdmi_groups_have_two_members_each(sa_connection, apply_094, apply_095):
    apply_094.downgrade(sa_connection)
    apply_094.upgrade(sa_connection)
    apply_095.upgrade(sa_connection)
    me_id = _scalar(sa_connection, "SELECT id FROM suppliers WHERE code = 'me'")
    counts = sa_connection.execute(
        sa.text(
            """
            SELECT g.group_name, count(m.id) AS c
            FROM product_variation_groups g
            JOIN product_variation_group_members m ON m.group_id = g.id
            JOIN products p ON p.id = m.product_id
            WHERE p.supplier_id = :sid
            GROUP BY g.id, g.group_name
            ORDER BY g.group_name
            """
        ),
        {"sid": me_id},
    ).fetchall()
    by_name = {r[0]: r[1] for r in counts}
    assert by_name["Кабель HDMI 2.0 4K 30HZ 19+1 для ТВ ПК PlayStation"] == 3
    assert by_name["Кабель HDMI 1080 для ТВ ПК приставок"] == 2
