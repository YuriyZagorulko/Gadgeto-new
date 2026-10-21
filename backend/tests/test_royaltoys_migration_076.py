"""Migration 076: Royal Toys mapping supplement (isolated test DB, transactional)."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest
import sqlalchemy as sa

from app.imports.attribute_processor import ATTR_UNKNOWN_NAME, ATTR_UNKNOWN_VALUE, set_db_resolver
from app.imports.mapping_resolver import MappingResolver
from royaltoys_migration_isolation import prepare_royaltoys_migration_test_state

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]
MIGRATIONS = REPO / "migrations" / "versions"
DATA = REPO / "migrations" / "data" / "royaltoys"
SUPP = json.loads((DATA / "supplement_076.json").read_text(encoding="utf-8"))


def _load_apply(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


APPLY_074 = _load_apply("apply_074", REPO / "migrations" / "royaltoys" / "apply_074.py")
APPLY_076 = _load_apply("apply_076", REPO / "migrations" / "royaltoys" / "apply_076.py")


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


def _resolver(conn) -> MappingResolver:
    return MappingResolver("royaltoys", dbapi_conn=conn.connection.dbapi_connection)


def test_upgrade_idempotent_and_counts(db_conn):
    _ensure_supplier(db_conn)
    APPLY_074.upgrade(db_conn)
    s1 = APPLY_076.upgrade(db_conn)
    s2 = APPLY_076.upgrade(db_conn)
    assert s1["attribute_mappings"] == s2["attribute_mappings"] == len(SUPP["attribute_mappings"])
    assert s1["category_mappings"] == s2["category_mappings"] == len(SUPP["category_mappings"])
    assert s1["new_attributes"] == 3
    assert s1["created_attr_slugs"]
    assert s2["created_attr_slugs"] == []


def test_packaging_maps_separate_from_product_dovzhyna(db_conn):
    _ensure_supplier(db_conn)
    APPLY_074.upgrade(db_conn)
    APPLY_076.upgrade(db_conn)
    resolver = _resolver(db_conn)
    set_db_resolver(resolver)
    try:
        gab = resolver.process_attribute("Габарити: довжина", "23.5")
        prod = resolver.process_attribute("Довжина", "100")
        assert isinstance(gab, tuple)
        assert gab[0] == "Габарити упаковки: довжина"
        assert gab[1] == "23.5"
        assert isinstance(prod, tuple)
        assert prod[0] == "Довжина"
        assert prod[1] == "100"
        dovzhyna_id = db_conn.execute(
            sa.text("SELECT id FROM attributes WHERE slug='довжина'")
        ).scalar()
        pack_id = db_conn.execute(
            sa.text("SELECT id FROM attributes WHERE slug='dovzhyna-habaryty-upakovky'")
        ).scalar()
        assert dovzhyna_id != pack_id
    finally:
        set_db_resolver(None)


def test_vaga_tovaru_maps_to_existing_vaga(db_conn):
    _ensure_supplier(db_conn)
    APPLY_074.upgrade(db_conn)
    APPLY_076.upgrade(db_conn)
    resolver = _resolver(db_conn)
    result = resolver.process_attribute("Вага товару", "0.95")
    assert isinstance(result, tuple)
    assert result[0] == "Вага"
    assert result[1] == "0.95"


def test_dclink_vaga_unchanged(db_conn):
    _ensure_supplier(db_conn)
    APPLY_074.upgrade(db_conn)
    APPLY_076.upgrade(db_conn)
    conn = db_conn
    conn.execute(
        sa.text(
            "INSERT INTO suppliers (code, name, enabled, created_at, updated_at) "
            "VALUES ('dclink-076-guard', 'DC Guard', TRUE, NOW(), NOW()) "
            "ON CONFLICT (code) DO NOTHING"
        )
    )
    dcl_sid = conn.execute(sa.text("SELECT id FROM suppliers WHERE code='dclink-076-guard'")).scalar()
    vaga_id = conn.execute(sa.text("SELECT id FROM attributes WHERE slug='вага'")).scalar()
    conn.execute(
        sa.text(
            "INSERT INTO supplier_attributes (supplier_id, supplier_name, is_removed, created_at, updated_at) "
            "VALUES (:s, 'Вага', FALSE, NOW(), NOW()) RETURNING id"
        ),
        {"s": dcl_sid},
    )
    sa_id = conn.execute(
        sa.text(
            "SELECT id FROM supplier_attributes WHERE supplier_id=:s AND supplier_name='Вага'"
        ),
        {"s": dcl_sid},
    ).scalar()
    before = conn.execute(
        sa.text("SELECT COUNT(*) FROM attribute_mappings WHERE supplier_attribute_id=:sa"),
        {"sa": sa_id},
    ).scalar()
    assert before == 0
    dcl_resolver = MappingResolver("dclink-076-guard", dbapi_conn=conn.connection.dbapi_connection)
    assert dcl_resolver.process_attribute("Вага товару", "1") == ATTR_UNKNOWN_NAME
    rt_resolver = _resolver(conn)
    assert isinstance(rt_resolver.process_attribute("Вага товару", "1"), tuple)


def test_excluded_and_deferred_categories_not_mapped(db_conn):
    _ensure_supplier(db_conn)
    APPLY_074.upgrade(db_conn)
    APPLY_076.upgrade(db_conn)
    sid = db_conn.execute(sa.text("SELECT id FROM suppliers WHERE code='royaltoys'")).scalar()
    for eid in ["100", "44", "74", "269", "298"]:
        row = db_conn.execute(
            sa.text(
                "SELECT cm.id FROM category_mappings cm "
                "JOIN supplier_categories sc ON sc.id = cm.supplier_category_id "
                "WHERE sc.supplier_id = :s AND sc.external_id = :eid"
            ),
            {"s": sid, "eid": eid},
        ).fetchone()
        assert row is None


def test_blocked_zhinochy_still_unmapped(db_conn):
    _ensure_supplier(db_conn)
    APPLY_074.upgrade(db_conn)
    APPLY_076.upgrade(db_conn)
    resolver = _resolver(db_conn)
    assert resolver.process_attribute("Стать", "Жіночий") == ATTR_UNKNOWN_VALUE


def test_downgrade_removes_076_mappings_only(db_conn):
    _ensure_supplier(db_conn)
    APPLY_074.upgrade(db_conn)
    APPLY_076.upgrade(db_conn)
    sid = db_conn.execute(sa.text("SELECT id FROM suppliers WHERE code='royaltoys'")).scalar()
    cm_before = db_conn.execute(
        sa.text(
            "SELECT COUNT(*) FROM category_mappings cm "
            "JOIN supplier_categories sc ON sc.id = cm.supplier_category_id WHERE sc.supplier_id=:s"
        ),
        {"s": sid},
    ).scalar()
    assert cm_before == 346 + len(SUPP["category_mappings"])
    APPLY_076.downgrade(db_conn)
    pack = db_conn.execute(
        sa.text("SELECT id FROM attributes WHERE slug='dovzhyna-habaryty-upakovky'")
    ).scalar()
    assert pack is None
    cm_after = db_conn.execute(
        sa.text(
            "SELECT COUNT(*) FROM category_mappings cm "
            "JOIN supplier_categories sc ON sc.id = cm.supplier_category_id WHERE sc.supplier_id=:s"
        ),
        {"s": sid},
    ).scalar()
    assert cm_after == 346
    gab = _resolver(db_conn).process_attribute("Габарити: довжина", "10")
    assert gab == ATTR_UNKNOWN_NAME
