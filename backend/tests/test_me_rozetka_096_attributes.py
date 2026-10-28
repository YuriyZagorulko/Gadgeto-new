"""Migration 096 — Me Rozetka Excel product attributes."""

import json
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine

from tests.conftest import TEST_DATABASE_URL

APPLY_094 = Path(__file__).resolve().parents[2] / "migrations" / "me" / "apply_094.py"
APPLY_096 = Path(__file__).resolve().parents[2] / "migrations" / "me" / "apply_096.py"
PAYLOAD = (
    Path(__file__).resolve().parents[2]
    / "migrations"
    / "data"
    / "me"
    / "rozetka_excel_096_attributes.json"
)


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
def test_payload_covers_18_skus():
    data = json.loads(PAYLOAD.read_text(encoding="utf-8"))
    assert len(data["products"]) == 18


def test_attributes_applied_and_idempotent(sa_connection):
    apply_094 = SourceFileLoader("a094", str(APPLY_094)).load_module()
    apply_096 = SourceFileLoader("a096", str(APPLY_096)).load_module()
    apply_094.downgrade(sa_connection)
    apply_094.upgrade(sa_connection)
    first = apply_096.upgrade(sa_connection)
    second = apply_096.upgrade(sa_connection)
    assert first["products_touched"] == 18
    assert first["attrs_inserted"] > 0
    assert second["attrs_inserted"] == 0

    me_id = _scalar(sa_connection, "SELECT id FROM suppliers WHERE code = 'me'")
    pid = _scalar(
        sa_connection,
        "SELECT id FROM products WHERE supplier_id = :s AND supplier_sku = 'ID_666'",
        s=me_id,
    )
    stan = _scalar(
        sa_connection,
        """
        SELECT av.value FROM product_attributes pa
        JOIN attribute_values av ON av.id = pa.attribute_value_id
        WHERE pa.product_id = :pid AND pa.attribute_id = 642
        """,
        pid=pid,
    )
    assert stan == "Новий"
    hdmi_ver = _scalar(
        sa_connection,
        """
        SELECT av.value FROM product_attributes pa
        JOIN attribute_values av ON av.id = pa.attribute_value_id
        WHERE pa.product_id = :pid AND pa.attribute_id = 615
        """,
        pid=pid,
    )
    assert hdmi_ver == "2.0"


def test_unrelated_product_not_touched(sa_connection):
    apply_094 = SourceFileLoader("a094", str(APPLY_094)).load_module()
    apply_096 = SourceFileLoader("a096", str(APPLY_096)).load_module()
    apply_094.downgrade(sa_connection)
    apply_094.upgrade(sa_connection)
    other_sid = _scalar(
        sa_connection,
        """
        INSERT INTO suppliers (code, name, enabled, created_at, updated_at)
        VALUES ('other-096', 'O', TRUE, NOW(), NOW())
        ON CONFLICT (code) DO NOTHING
        RETURNING id
        """
    ) or _scalar(sa_connection, "SELECT id FROM suppliers WHERE code = 'other-096'")
    sa_connection.execute(
        sa.text(
            """
            INSERT INTO products (
              supplier_id, supplier_sku, sku, name, slug, price, currency,
              stock_status, stock_qty, is_active, is_visible, status, created_at, updated_at
            ) VALUES (
              :sid, 'Z-1', 'Z-1', 'Other', 'other-z1-096', 5000, 'UAH',
              'in_stock', 1, TRUE, TRUE, 'PUBLISHED', NOW(), NOW()
            )
            """
        ),
        {"sid": other_sid},
    )
    before = _scalar(
        sa_connection,
        "SELECT count(*) FROM product_attributes pa JOIN products p ON p.id = pa.product_id "
        "WHERE p.supplier_sku = 'Z-1'",
    )
    apply_096.upgrade(sa_connection)
    after = _scalar(
        sa_connection,
        "SELECT count(*) FROM product_attributes pa JOIN products p ON p.id = pa.product_id "
        "WHERE p.supplier_sku = 'Z-1'",
    )
    assert before == after == 0
