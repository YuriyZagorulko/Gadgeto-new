"""Royal Toys import path: passthrough resolution and partial attribute failures."""
from __future__ import annotations

import importlib.util
import os
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from app.imports.attribute_processor import ATTR_UNKNOWN_VALUE, set_db_resolver
from app.imports.import_runner import ImportRunner
from app.imports.mapping_resolver import MappingResolver
from app.imports.royaltoys_importer import RoyalToysImporter

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]

_apply_spec = importlib.util.spec_from_file_location(
    "apply_074", REPO / "migrations" / "royaltoys" / "apply_074.py"
)
APPLY = importlib.util.module_from_spec(_apply_spec)
_apply_spec.loader.exec_module(APPLY)


def _ensure_supplier(conn):
    import sqlalchemy as sa

    conn.execute(
        sa.text(
            "INSERT INTO suppliers (id, code, name, enabled, created_at, updated_at) "
            "VALUES (6, 'royaltoys', 'Royal Toys', FALSE, NOW(), NOW()) "
            "ON CONFLICT (code) DO NOTHING"
        )
    )


_YML_PARTIAL_ATTRS = """<?xml version="1.0" encoding="UTF-8"?>
<yml_catalog date="2026-01-01">
  <shop>
    <categories><category id="546">Пазли</category></categories>
    <offers>
      <offer id="1" available="true">
        <vendorCode>RT-PASS-1</vendorCode>
        <name>Passthrough mix</name>
        <vendor>BrandX</vendor>
        <categoryId>546</categoryId>
        <price>100</price>
        <currencyId>UAH</currencyId>
        <param name="Розмір, см">6х8х20 см</param>
        <param name="Стать">Жіночий</param>
      </offer>
    </offers>
  </shop>
</yml_catalog>
"""


@pytest.fixture()
def royaltoys_resolver_conn():
    import sqlalchemy as sa

    dsn = os.environ["TEST_DATABASE_URL"].replace("+asyncpg", "")
    engine = sa.create_engine(dsn)
    conn = engine.connect()
    trans = conn.begin()
    _ensure_supplier(conn)
    APPLY.upgrade(conn)
    dbapi = conn.connection.dbapi_connection
    resolver = MappingResolver("royaltoys", dbapi_conn=dbapi)
    set_db_resolver(resolver)
    try:
        yield conn, resolver
    finally:
        set_db_resolver(None)
        trans.rollback()
        conn.close()
        engine.dispose()


def test_parse_offers_yields_product_when_one_value_unmapped(royaltoys_resolver_conn):
    conn, _resolver = royaltoys_resolver_conn
    importer = RoyalToysImporter()
    importer.resolver = MappingResolver("royaltoys", dbapi_conn=conn.connection.dbapi_connection)
    tree = ET.ElementTree(ET.fromstring(_YML_PARTIAL_ATTRS))
    set_db_resolver(importer.resolver)
    products = list(importer.parse_offers(tree))
    assert len(products) == 1
    attrs = dict(products[0].attributes)
    assert attrs.get("Розмір, см") == "6х8х20 см"
    assert "Жіночий" not in attrs.values()
    assert all(v != "Жіночий" for _, v in products[0].attributes)
    assert importer.stats.unmapped_attribute_values.get("Стать", {}).get("Жіночий")


def test_blocked_zhinochy_cannot_reach_product_attributes(royaltoys_resolver_conn):
    _conn, resolver = royaltoys_resolver_conn
    assert resolver.process_attribute("Стать", "Жіночий") == ATTR_UNKNOWN_VALUE
    filtered = []
    for name, val in [("Стать", "Жіночий"), ("Розмір, см", "1x2 см")]:
        res = resolver.process_attribute(name, val)
        if isinstance(res, tuple):
            filtered.append(res)
    merged = dict(filtered)
    assert "Жіночий" not in merged.values()
    assert "Стать" not in merged


def test_create_attribute_value_idempotent_for_text_passthrough(db_cursor):
    """Same path as IT-Link: ImportRunner resolves/creates attribute_values once per distinct text."""
    runner = ImportRunner(supplier_id=6, supplier_code="royaltoys", job_id=99002)
    db_cursor.execute(
        "INSERT INTO attributes (name, slug, type, is_filterable, sort_order, created_at, updated_at) "
        "VALUES ('RT Text Store Test', 'rt-text-store-test-074', 'text', TRUE, 0, NOW(), NOW()) "
        "ON CONFLICT (slug) DO NOTHING"
    )
    db_cursor.execute("SELECT id FROM attributes WHERE slug = 'rt-text-store-test-074'")
    aid = db_cursor.fetchone()["id"]
    v1 = runner.create_attribute_value(aid, "6х8х20 см", cur=db_cursor)
    v2 = runner.create_attribute_value(aid, "  6х8х20 см  ", cur=db_cursor)
    v3 = runner.create_attribute_value(aid, "6Х8Х20 СМ", cur=db_cursor)
    assert v1 is not None
    assert v1 == v2 == v3
    db_cursor.execute(
        "SELECT COUNT(*) AS c FROM attribute_values WHERE attribute_id = %s",
        (aid,),
    )
    assert db_cursor.fetchone()["c"] == 1
