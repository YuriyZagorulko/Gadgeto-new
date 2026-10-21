"""Royal Toys stage-0 dictionary seed (supplier_categories + supplier_attributes)."""
from __future__ import annotations

import textwrap
from pathlib import Path

import psycopg2
import psycopg2.extras
import pytest

from app.suppliers.royaltoys.dict_seed import (
    seed_attributes_from_inventory_tsv,
    seed_categories_from_xml,
    seed_stage0_dictionaries,
)

_MIN_YML = textwrap.dedent("""\
    <?xml version="1.0" encoding="UTF-8"?>
    <yml_catalog><shop><categories>
      <category id="10">Root A</category>
      <category id="11" parentId="10">Child B</category>
    </categories></shop></yml_catalog>
""")


@pytest.fixture
def royaltoys_dict_env(monkeypatch, test_settings):
    """Point SupplierDictSync at TEST DB; ensure supplier id=6 exists; teardown RT rows."""
    from app.imports import supplier_dict_sync

    sync_dsn = test_settings.replace("+asyncpg", "")
    monkeypatch.setattr(supplier_dict_sync, "DB", sync_dsn)

    conn = psycopg2.connect(sync_dsn)
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        cur.execute("SELECT id FROM suppliers WHERE code='royaltoys'")
        row = cur.fetchone()
        if row:
            supplier_id = row["id"]
        else:
            cur.execute(
                "INSERT INTO suppliers (id, code, name, enabled, created_at, updated_at)"
                " VALUES (6, 'royaltoys', 'Royal Toys', FALSE, NOW(), NOW())"
                " RETURNING id"
            )
            supplier_id = cur.fetchone()["id"]
        conn.commit()
    finally:
        cur.close()
        conn.close()

    yield supplier_id

    teardown_sql = (
        "DELETE FROM supplier_attribute_values v USING supplier_attributes sa"
        " WHERE v.supplier_attribute_id = sa.id AND sa.supplier_id = %s",
        "DELETE FROM supplier_attributes WHERE supplier_id=%s",
        "DELETE FROM category_mappings cm USING supplier_categories sc"
        " WHERE cm.supplier_category_id = sc.id AND sc.supplier_id = %s",
        "DELETE FROM supplier_categories WHERE supplier_id=%s",
    )
    for sql in teardown_sql:
        c = psycopg2.connect(sync_dsn)
        k = c.cursor()
        try:
            k.execute(sql, (supplier_id,))
            c.commit()
        finally:
            k.close()
            c.close()


def _query(sync_dsn: str, sql: str, params=()):
    conn = psycopg2.connect(sync_dsn)
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        cur.execute(sql, params)
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()


@pytest.mark.integration
def test_seed_categories_idempotent_with_parent(
    royaltoys_dict_env, test_settings, tmp_path,
):
    sync_dsn = test_settings.replace("+asyncpg", "")
    xml = tmp_path / "feed.yml"
    xml.write_text(_MIN_YML, encoding="utf-8")
    s1 = seed_categories_from_xml(xml)
    s2 = seed_categories_from_xml(xml)
    assert s1.categories_synced == 2
    assert s2.categories_synced == 2
    rows = _query(
        sync_dsn,
        "SELECT external_id, supplier_name, parent_external_id"
        " FROM supplier_categories WHERE supplier_id=%s ORDER BY external_id",
        (royaltoys_dict_env,),
    )
    assert [(r["external_id"], r["supplier_name"], r["parent_external_id"])
            for r in rows] == [("10", "Root A", None), ("11", "Child B", "10")]
    count = _query(
        sync_dsn,
        "SELECT COUNT(*) AS c FROM supplier_categories WHERE supplier_id=%s",
        (royaltoys_dict_env,),
    )
    assert count[0]["c"] == 2


@pytest.mark.integration
def test_seed_attributes_from_tsv(royaltoys_dict_env, test_settings, tmp_path):
    sync_dsn = test_settings.replace("+asyncpg", "")
    tsv = tmp_path / "attrs.tsv"
    tsv.write_text("param_name\toffers\nКолір\t1\nСтать\t2\n", encoding="utf-8")
    s1 = seed_attributes_from_inventory_tsv(tsv)
    s2 = seed_attributes_from_inventory_tsv(tsv)
    assert s1.attributes_synced == 2
    assert s2.attributes_synced == 2
    names = _query(
        sync_dsn,
        "SELECT supplier_name FROM supplier_attributes"
        " WHERE supplier_id=%s ORDER BY supplier_name",
        (royaltoys_dict_env,),
    )
    assert [r["supplier_name"] for r in names] == ["Колір", "Стать"]


@pytest.mark.integration
def test_seed_does_not_touch_itlink(royaltoys_dict_env, test_settings, tmp_path):
    sync_dsn = test_settings.replace("+asyncpg", "")
    conn = psycopg2.connect(sync_dsn)
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        cur.execute(
            "INSERT INTO suppliers (code, name, enabled, created_at, updated_at)"
            " VALUES ('itlink-stage0-guard', 'IT-Link Guard', TRUE, NOW(), NOW())"
            " ON CONFLICT (code) DO NOTHING RETURNING id"
        )
        row = cur.fetchone()
        if row:
            it_sid = row["id"]
        else:
            cur.execute("SELECT id FROM suppliers WHERE code='itlink-stage0-guard'")
            it_sid = cur.fetchone()["id"]
        cur.execute(
            "INSERT INTO supplier_categories"
            " (supplier_id, external_id, supplier_name, is_removed, created_at, updated_at)"
            " VALUES (%s, 'IT-KEEP', 'Keep Cat', FALSE, NOW(), NOW())"
            " ON CONFLICT DO NOTHING",
            (it_sid,),
        )
        conn.commit()
        before = _query(
            sync_dsn,
            "SELECT COUNT(*) AS c FROM supplier_categories WHERE supplier_id=%s",
            (it_sid,),
        )[0]["c"]
    finally:
        cur.close()
        conn.close()

    xml = tmp_path / "feed.yml"
    xml.write_text(_MIN_YML, encoding="utf-8")
    seed_categories_from_xml(xml)

    after = _query(
        sync_dsn,
        "SELECT COUNT(*) AS c FROM supplier_categories WHERE supplier_id=%s",
        (it_sid,),
    )[0]["c"]
    assert after == before
    kept = _query(
        sync_dsn,
        "SELECT supplier_name FROM supplier_categories"
        " WHERE supplier_id=%s AND external_id='IT-KEEP'",
        (it_sid,),
    )
    assert kept[0]["supplier_name"] == "Keep Cat"

    conn = psycopg2.connect(sync_dsn)
    cur = conn.cursor()
    try:
        cur.execute("DELETE FROM supplier_categories WHERE supplier_id=%s", (it_sid,))
        cur.execute("DELETE FROM suppliers WHERE id=%s", (it_sid,))
        conn.commit()
    finally:
        cur.close()
        conn.close()


@pytest.mark.integration
def test_no_mappings_created(royaltoys_dict_env, test_settings, tmp_path):
    sync_dsn = test_settings.replace("+asyncpg", "")
    xml = tmp_path / "feed.yml"
    xml.write_text(_MIN_YML, encoding="utf-8")
    tsv = tmp_path / "attrs.tsv"
    tsv.write_text("param_name\toffers\nВік\t1\n", encoding="utf-8")
    seed_stage0_dictionaries(xml, tsv)
    sid = royaltoys_dict_env
    cm = _query(
        sync_dsn,
        "SELECT COUNT(*) AS c FROM category_mappings cm"
        " JOIN supplier_categories sc ON sc.id=cm.supplier_category_id"
        " WHERE sc.supplier_id=%s",
        (sid,),
    )
    assert cm[0]["c"] == 0
    am = _query(
        sync_dsn,
        "SELECT COUNT(*) AS c FROM attribute_mappings am"
        " JOIN supplier_attributes sa ON sa.id=am.supplier_attribute_id"
        " WHERE sa.supplier_id=%s",
        (sid,),
    )
    assert am[0]["c"] == 0
