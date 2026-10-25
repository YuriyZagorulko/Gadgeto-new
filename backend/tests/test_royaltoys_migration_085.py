"""Migration 085: Royal Toys bath toys Rozetka mapping (confirmed tier A)."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest
import sqlalchemy as sa

from royaltoys_migration_isolation import scrub_royaltoys_079_channel_mappings

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]
PAYLOAD = json.loads(
    (REPO / "migrations" / "data" / "royaltoys" / "channel_mappings_085.json").read_text()
)
BATH_SLUG = "rt-іграшки-для-ванної-та-купання-малюків"
ROZ_EXT = "4631200"

_apply_spec = importlib.util.spec_from_file_location(
    "apply_085", REPO / "migrations" / "royaltoys" / "apply_085.py"
)
APPLY = importlib.util.module_from_spec(_apply_spec)
assert _apply_spec.loader is not None
_apply_spec.loader.exec_module(APPLY)


@pytest.fixture()
def db_conn():
    dsn = os.environ["TEST_DATABASE_URL"].replace("+asyncpg", "")
    engine = sa.create_engine(dsn)
    conn = engine.connect()
    trans = conn.begin()
    scrub_royaltoys_079_channel_mappings(conn)
    try:
        yield conn
    finally:
        trans.rollback()
        conn.close()
        engine.dispose()


def test_payload_single_bath_mapping():
    assert PAYLOAD["revision"].startswith("085_")
    roz = PAYLOAD["rozetka_category_mappings"]
    assert len(roz) == 1
    assert roz[0]["internal_slug"] == BATH_SLUG
    assert roz[0]["external_category_id"] == ROZ_EXT
    assert PAYLOAD["prom_category_mappings"] == []


def test_taxonomy_id_exists(db_conn):
    row = db_conn.execute(
        sa.text(
            "SELECT name FROM channel_external_categories "
            "WHERE channel_id = 1 AND external_id = :eid"
        ),
        {"eid": ROZ_EXT},
    ).fetchone()
    assert row is not None


def test_upgrade_idempotent(db_conn):
    s1 = APPLY.upgrade(db_conn)
    s2 = APPLY.upgrade(db_conn)
    assert s1["rozetka_upserted"] == 1
    assert s2["rozetka_upserted"] == 0
    row = db_conn.execute(
        sa.text(
            "SELECT external_category_id, source FROM channel_category_mappings ccm "
            "JOIN categories c ON c.id = ccm.internal_category_id "
            "WHERE c.slug = :slug AND ccm.channel_id = 1"
        ),
        {"slug": BATH_SLUG},
    ).fetchone()
    assert row[0] == ROZ_EXT
    assert row[1] == "rt085_cat"


def test_does_not_overwrite_conflicting_accepted_mapping(db_conn):
    cid = db_conn.execute(
        sa.text("SELECT id FROM categories WHERE slug = :s"), {"s": BATH_SLUG}
    ).scalar()
    if cid is None:
        pytest.skip("bath category missing")
    db_conn.execute(
        sa.text("DELETE FROM channel_category_mappings WHERE channel_id = 1 AND internal_category_id = :ic"),
        {"ic": cid},
    )
    db_conn.execute(
        sa.text(
            "INSERT INTO channel_category_mappings "
            "(channel_id, internal_category_id, external_category_id, external_category_name, "
            "status, source, confidence, created_at, updated_at) "
            "VALUES (1, :ic, '104132', 'Дитячі велосипеди', 'accepted', 'manual_conflict', 1.0, NOW(), NOW())"
        ),
        {"ic": cid},
    )
    stats = APPLY.upgrade(db_conn)
    assert stats["rozetka_upserted"] == 0
    ext = db_conn.execute(
        sa.text(
            "SELECT external_category_id, source FROM channel_category_mappings "
            "WHERE channel_id = 1 AND internal_category_id = :ic"
        ),
        {"ic": cid},
    ).fetchone()
    assert ext[0] == "104132"
    assert ext[1] == "manual_conflict"
