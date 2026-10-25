"""Static integrity checks for Royal Toys outbound JSON payloads (079–085, 080)."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import sqlalchemy as sa

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]
DATA = REPO / "migrations" / "data" / "royaltoys"


def _load(name: str) -> dict:
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def _slug_sets() -> tuple[set[str], set[str]]:
    roz: set[str] = set()
    prom: set[str] = set()
    for fname in (
        "channel_mappings_079.json",
        "channel_mappings_081.json",
        "channel_mappings_083.json",
        "channel_mappings_085.json",
    ):
        path = DATA / fname
        if not path.is_file():
            continue
        data = _load(fname)
        roz |= {r["internal_slug"] for r in data.get("rozetka_category_mappings", [])}
        prom |= {r["internal_slug"] for r in data.get("prom_category_mappings", [])}
    return roz, prom


def test_category_payload_slugs_unique_per_channel():
    for fname in (
        "channel_mappings_079.json",
        "channel_mappings_081.json",
        "channel_mappings_083.json",
        "channel_mappings_085.json",
    ):
        data = _load(fname)
        for section in ("rozetka_category_mappings", "prom_category_mappings"):
            slugs = [r["internal_slug"] for r in data.get(section, [])]
            assert len(slugs) == len(set(slugs)), f"duplicate slugs in {fname} {section}"


def test_080_attr_payload_no_duplicate_keys():
    p = _load("channel_mappings_080.json")
    seen: set[tuple[str, str, str]] = set()
    for row in p.get("rozetka_attribute_mappings", []):
        key = (
            row["internal_attribute_slug"],
            row["external_category_id"],
            row["external_attribute_id"],
        )
        assert key not in seen, key
        seen.add(key)


@pytest.fixture()
def db_conn():
    dsn = os.environ.get(
        "TEST_DATABASE_URL", "postgresql://gadgeto_test:gadgeto_test@localhost:5432/gadgeto_test"
    ).replace("+asyncpg", "")
    engine = sa.create_engine(dsn)
    conn = engine.connect()
    try:
        yield conn
    finally:
        conn.close()
        engine.dispose()


def test_external_category_ids_exist_in_taxonomy(db_conn):
    cur = db_conn.connection.cursor()
    cur.execute("SELECT channel_id, external_id::text FROM channel_external_categories")
    by_ch: dict[int, set[str]] = {}
    for ch, eid in cur.fetchall():
        by_ch.setdefault(int(ch), set()).add(str(eid))

    for fname, ch, section in (
        ("channel_mappings_079.json", 1, "rozetka_category_mappings"),
        ("channel_mappings_079.json", 2, "prom_category_mappings"),
        ("channel_mappings_081.json", 1, "rozetka_category_mappings"),
        ("channel_mappings_081.json", 2, "prom_category_mappings"),
        ("channel_mappings_083.json", 1, "rozetka_category_mappings"),
        ("channel_mappings_083.json", 2, "prom_category_mappings"),
        ("channel_mappings_085.json", 1, "rozetka_category_mappings"),
        ("channel_mappings_085.json", 2, "prom_category_mappings"),
    ):
        if not (DATA / fname).is_file():
            continue
        valid = by_ch.get(ch, set())
        for row in _load(fname).get(section, []):
            assert row["external_category_id"] in valid, (
                f"{fname} {row['internal_slug']} -> {row['external_category_id']}"
            )


def test_083_does_not_overwrite_foreign_source_mapping(db_conn):
    """083 upsert must not replace accepted mappings from non-RT sources."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "apply_083", REPO / "migrations" / "royaltoys" / "apply_083.py"
    )
    apply_083 = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(apply_083)

    trans = db_conn.begin()
    try:
        slug = "rt-аксесуари-для-фітнесу"
        cid = db_conn.execute(
            sa.text("SELECT id FROM categories WHERE slug = :s"), {"s": slug}
        ).scalar()
        if cid is None:
            pytest.skip(f"category {slug} missing on test DB")
        db_conn.execute(
            sa.text(
                "DELETE FROM channel_category_mappings WHERE channel_id = 1 AND internal_category_id = :ic"
            ),
            {"ic": cid},
        )
        fake_id = "999999991"
        cur = db_conn.connection.cursor()
        cur.execute(
            "SELECT 1 FROM channel_external_categories WHERE channel_id = 1 AND external_id = %s",
            (fake_id,),
        )
        if not cur.fetchone():
            cur.execute(
                "INSERT INTO channel_external_categories (channel_id, external_id, name, created_at, updated_at) "
                "VALUES (1, %s, 'Test foreign category', NOW(), NOW())",
                (fake_id,),
            )
        db_conn.execute(
            sa.text(
                "INSERT INTO channel_category_mappings "
                "(channel_id, internal_category_id, external_category_id, external_category_name, "
                "status, source, confidence, created_at, updated_at) "
                "VALUES (1, :ic, :eid, 'Foreign manual', 'accepted', 'manual_test', 1.0, NOW(), NOW())"
            ),
            {"ic": cid, "eid": fake_id},
        )
        apply_083.upgrade(db_conn)
        row = db_conn.execute(
            sa.text(
                "SELECT external_category_id, source FROM channel_category_mappings "
                "WHERE channel_id = 1 AND internal_category_id = :ic"
            ),
            {"ic": cid},
        ).fetchone()
        assert row[0] == "999999991"
        assert row[1] == "manual_test"
    finally:
        trans.rollback()
