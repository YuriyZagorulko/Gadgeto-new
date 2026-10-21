"""Royal Toys approved_passthrough vs MappingResolver (no full catalog import)."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest

from app.imports.attribute_processor import (
    ATTR_UNKNOWN_NAME,
    ATTR_UNKNOWN_VALUE,
    set_db_resolver,
)
from app.imports.mapping_resolver import MappingResolver
from app.imports.royaltoys_value_passthrough import (
    load_normalization_rules,
    normalize_supplier_value,
    try_value_passthrough,
)

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]
DATA = REPO / "migrations" / "data" / "royaltoys"
VM = json.loads((DATA / "attribute_value_mappings.json").read_text(encoding="utf-8"))

_apply_spec = importlib.util.spec_from_file_location(
    "apply_074", REPO / "migrations" / "royaltoys" / "apply_074.py"
)
APPLY = importlib.util.module_from_spec(_apply_spec)
_apply_spec.loader.exec_module(APPLY)
_apply076_spec = importlib.util.spec_from_file_location(
    "apply_076", REPO / "migrations" / "royaltoys" / "apply_076.py"
)
APPLY_076 = importlib.util.module_from_spec(_apply076_spec)
_apply076_spec.loader.exec_module(APPLY_076)


def _row(status: str, **extra):
    for r in VM:
        if r["mapping_status"] == status and all(r.get(k) == v for k, v in extra.items()):
            return r
    pytest.skip(f"no payload row for {status} {extra}")


def _ensure_supplier(conn):
    import sqlalchemy as sa

    conn.execute(
        sa.text(
            "INSERT INTO suppliers (id, code, name, enabled, created_at, updated_at) "
            "VALUES (6, 'royaltoys', 'Royal Toys', FALSE, NOW(), NOW()) "
            "ON CONFLICT (code) DO NOTHING"
        )
    )


@pytest.fixture()
def royaltoys_db():
    import sqlalchemy as sa

    dsn = os.environ["TEST_DATABASE_URL"].replace("+asyncpg", "")
    engine = sa.create_engine(dsn)
    conn = engine.connect()
    trans = conn.begin()
    _ensure_supplier(conn)
    APPLY.upgrade(conn)
    APPLY_076.upgrade(conn)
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


def test_normalization_vik_alias():
    assert normalize_supplier_value("Вік", "Від 3-х років") == "Від 3 років"


def test_normalization_unisex_rule():
    assert normalize_supplier_value("Стать", "Унісекс") == "унісекс"


def test_passthrough_text_type_unit():
    out = try_value_passthrough(
        internal_name="Розмір, см",
        attribute_id=1,
        internal_type="text",
        param_name="Розмір, см",
        supplier_value="6х8х20 см",
        enum_by_attr={},
    )
    assert out == ("Розмір, см", "6х8х20 см")


def test_passthrough_select_requires_enum_hit():
    enum = {99: {"чорний": "Чорний"}}
    assert try_value_passthrough(
        internal_name="Колір",
        attribute_id=99,
        internal_type="select",
        param_name="Колір",
        supplier_value="чорний",
        enum_by_attr=enum,
    ) == ("Колір", "Чорний")
    assert try_value_passthrough(
        internal_name="Колір",
        attribute_id=99,
        internal_type="select",
        param_name="Колір",
        supplier_value="невідомий-колір",
        enum_by_attr=enum,
    ) is None


def test_resolver_text_passthrough_from_payload(royaltoys_db):
    _conn, resolver = royaltoys_db
    row = _row("approved_passthrough", internal_attribute_slug="rozmir-sm")
    result = resolver.process_attribute(row["rt_param_name"], row["rt_source_value"])
    assert isinstance(result, tuple)
    assert result[1] == row["proposed_target_value"]


def test_resolver_numeric_text_passthrough(royaltoys_db):
    _conn, resolver = royaltoys_db
    row = _row("approved_passthrough", internal_attribute_slug="kilkist-detaley")
    result = resolver.process_attribute(row["rt_param_name"], row["rt_source_value"])
    assert isinstance(result, tuple)
    assert result[0]
    assert result[1] == row["rt_source_value"].strip()


def test_resolver_select_passthrough_isolated_enum(royaltoys_db):
    """Select passthrough: enum hit resolves; unknown value does not create enum rows."""
    import sqlalchemy as sa

    conn, _resolver = royaltoys_db
    dbapi = conn.connection.dbapi_connection
    slug = "rt-074-passthrough-select-isolated"
    param = "RT_074_ISOLATED_SELECT_PARAM"
    aid = conn.execute(
        sa.text(
            "INSERT INTO attributes (name, slug, type, is_filterable, sort_order, created_at, updated_at) "
            "VALUES ('RT isolated select passthrough', :slug, 'select', TRUE, 0, NOW(), NOW()) "
            "RETURNING id"
        ),
        {"slug": slug},
    ).scalar()
    conn.execute(
        sa.text(
            "INSERT INTO attribute_values (attribute_id, value, slug, sort, is_active, created_at, updated_at) "
            "VALUES (:aid, 'Чорний', 'rt-074-chornyy', 0, TRUE, NOW(), NOW())"
        ),
        {"aid": aid},
    )
    sid = conn.execute(sa.text("SELECT id FROM suppliers WHERE code='royaltoys'")).scalar()
    sa_id = conn.execute(
        sa.text(
            "INSERT INTO supplier_attributes (supplier_id, supplier_name, is_removed, created_at, updated_at) "
            "VALUES (:sid, :n, FALSE, NOW(), NOW()) RETURNING id"
        ),
        {"sid": sid, "n": param},
    ).scalar()
    conn.execute(
        sa.text(
            "INSERT INTO attribute_mappings "
            "(supplier_attribute_id, attribute_id, category_id, is_active, created_at, updated_at) "
            "VALUES (:sa, :aid, NULL, TRUE, NOW(), NOW())"
        ),
        {"sa": sa_id, "aid": aid},
    )
    resolver = MappingResolver("royaltoys", dbapi_conn=dbapi)
    av_before = conn.execute(
        sa.text("SELECT COUNT(*) FROM attribute_values WHERE attribute_id = :aid"),
        {"aid": aid},
    ).scalar()
    assert resolver.process_attribute(param, "___no-such-enum___") == ATTR_UNKNOWN_VALUE
    av_after_unknown = conn.execute(
        sa.text("SELECT COUNT(*) FROM attribute_values WHERE attribute_id = :aid"),
        {"aid": aid},
    ).scalar()
    assert av_after_unknown == av_before
    assert resolver.process_attribute(param, "чорний") == ("RT isolated select passthrough", "Чорний")
    av_final = conn.execute(
        sa.text("SELECT COUNT(*) FROM attribute_values WHERE attribute_id = :aid"),
        {"aid": aid},
    ).scalar()
    assert av_final == av_before


def test_explicit_value_mapping_wins_over_passthrough(royaltoys_db):
    _conn, resolver = royaltoys_db
    row = _row("approved_new_enum", rt_param_name="Вікова група", rt_source_value="Від 3 років")
    result = resolver.process_attribute(row["rt_param_name"], row["rt_source_value"])
    assert isinstance(result, tuple)
    assert result[1] == "Від 3 років"


def test_packaging_param_maps_after_076(royaltoys_db):
    _conn, resolver = royaltoys_db
    result = resolver.process_attribute("Габарити: довжина", "10")
    assert isinstance(result, tuple)
    assert result[0] == "Габарити упаковки: довжина"
    assert result[1] == "10"


def test_blocked_gender_value_stays_unmapped_without_mapping(royaltoys_db):
    _conn, resolver = royaltoys_db
    # «Жіночий» is blocked from migration; param «Стать» may still map — value has no row.
    result = resolver.process_attribute("Стать", "Жіночий")
    assert result == ATTR_UNKNOWN_VALUE


def test_payload_passthrough_row_count():
    pt = [r for r in VM if r["mapping_status"] == "approved_passthrough"]
    assert len(pt) == 1653
    rules, blocked = load_normalization_rules()
    assert len(rules) >= 30
