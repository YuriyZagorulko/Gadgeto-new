"""Migration 094 — Me supplier products from Rozetka Excel."""

import json
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine

from tests.conftest import TEST_DATABASE_URL

PAYLOAD = (
    Path(__file__).resolve().parents[2]
    / "migrations"
    / "data"
    / "me"
    / "rozetka_excel_094.json"
)
APPLY = Path(__file__).resolve().parents[2] / "migrations" / "me" / "apply_094.py"
MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "migrations"
    / "versions"
    / "094_me_rozetka_excel_products.py"
)

SOURCE_MARKER = "me_rozetka_excel_094"


@pytest.fixture
def apply_mod():
    return SourceFileLoader("apply_094", str(APPLY)).load_module()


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


def _scalar(conn, sql: str, **params):
    return conn.execute(sa.text(sql), params).scalar()


def _rows(conn, sql: str, **params):
    return conn.execute(sa.text(sql), params).mappings().all()


@pytest.mark.unit
def test_payload_has_18_products_and_two_hdmi_groups():
    data = json.loads(PAYLOAD.read_text(encoding="utf-8"))
    assert len(data["products"]) == 18
    assert len(data["variation_groups"]) == 2
    ids = {p["seller_price_id"] for p in data["products"]}
    assert "ID_666" in ids and "ID_678" in ids


@pytest.mark.unit
def test_migration_chains_from_prom_093_head():
    mod = SourceFileLoader("m094", str(MIGRATION)).load_module()
    assert mod.down_revision == "093_prom_category_remediation_wave4"


def test_upgrade_creates_products_and_hdmi_groups(sa_connection, apply_mod):
    apply_mod.downgrade(sa_connection)
    stats = apply_mod.upgrade(sa_connection)
    assert stats["products_inserted"] == 18

    me_id = _scalar(sa_connection, "SELECT id FROM suppliers WHERE code = 'me'")
    count = _scalar(
        sa_connection,
        """
        SELECT count(*) FROM products
        WHERE supplier_id = :sid
          AND meta_json::jsonb ->> 'me_rozetka_seed' = :src
        """,
        sid=me_id,
        src=SOURCE_MARKER,
    )
    assert count == 18

    row = _rows(
        sa_connection,
        """
        SELECT p.price, b.name AS brand_name
        FROM products p
        LEFT JOIN brands b ON b.id = p.brand_id
        WHERE p.supplier_sku = 'ID_674'
        """,
    )[0]
    assert row["price"] == 240
    assert row["brand_name"] == "BIOJEE"

    groups = {
        r["group_name"]: r["members"]
        for r in _rows(
            sa_connection,
            """
            SELECT g.group_name, count(m.id) AS members
            FROM product_variation_groups g
            JOIN product_variation_group_members m ON m.group_id = g.id
            JOIN products p ON p.id = m.product_id
            WHERE p.meta_json::jsonb ->> 'me_rozetka_seed' = :src
            GROUP BY g.id, g.group_name
            ORDER BY g.group_name
            """,
            src=SOURCE_MARKER,
        )
    }
    assert groups.get("Кабель HDMI 2.0 4K 30HZ 19+1 для ТВ ПК PlayStation") == 3
    assert groups.get("Кабель HDMI 1080 для ТВ ПК приставок") == 2

    lengths = {
        r["supplier_sku"]: (r["price"], r["value_text"])
        for r in _rows(
            sa_connection,
            """
            SELECT p.supplier_sku, p.price, pa.value_text
            FROM products p
            JOIN product_attributes pa ON pa.product_id = p.id AND pa.attribute_id = 179
            WHERE p.supplier_sku IN ('ID_666', 'ID_667', 'ID_668', 'ID_678', 'ID_679')
            ORDER BY p.supplier_sku
            """,
        )
    }
    assert lengths["ID_666"] == (110, "1.5 м")
    assert lengths["ID_667"] == (140, "3 м")
    assert lengths["ID_668"] == (180, "5 м")
    assert lengths["ID_678"] == (98, "1.5 м")
    assert lengths["ID_679"] == (139, "3 м")


def test_upgrade_is_idempotent_on_supplier_sku(sa_connection, apply_mod):
    apply_mod.downgrade(sa_connection)
    first = apply_mod.upgrade(sa_connection)
    second = apply_mod.upgrade(sa_connection)
    assert first["products_inserted"] == 18
    assert second["products_inserted"] == 0
    assert second["products_skipped"] == 18


def test_downgrade_removes_only_marked_products(sa_connection, apply_mod):
    apply_mod.downgrade(sa_connection)
    apply_mod.upgrade(sa_connection)
    stats = apply_mod.downgrade(sa_connection)
    assert stats["products_deleted"] == 18
    remaining = _scalar(
        sa_connection,
        """
        SELECT count(*) FROM products
        WHERE meta_json::jsonb ->> 'me_rozetka_seed' = :src
        """,
        src=SOURCE_MARKER,
    )
    assert remaining == 0
