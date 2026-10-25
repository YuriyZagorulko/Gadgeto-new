"""Migration 079: Royal Toys outbound channel category mappings."""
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
DATA = REPO / "migrations" / "data" / "royaltoys"
PAYLOAD = json.loads((DATA / "channel_mappings_079.json").read_text(encoding="utf-8"))

_apply_spec = importlib.util.spec_from_file_location(
    "apply_079", REPO / "migrations" / "royaltoys" / "apply_079.py"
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


def test_payload_structure():
    assert PAYLOAD["revision"] == "079_royaltoys_channel_mappings"
    assert len(PAYLOAD["rozetka_category_mappings"]) >= 20
    assert all("internal_slug" in r for r in PAYLOAD["rozetka_category_mappings"])


def test_upgrade_idempotent_and_downgrade(db_conn):
    stats1 = APPLY.upgrade(db_conn)
    stats2 = APPLY.upgrade(db_conn)
    assert stats1["rozetka_upserted"] >= 1 or stats1["prom_upserted"] >= 1
    assert stats2["rozetka_upserted"] == 0
    assert stats2["prom_upserted"] == 0

    sample = PAYLOAD["rozetka_category_mappings"][0]
    cid = db_conn.execute(
        sa.text("SELECT id FROM categories WHERE slug = :s"),
        {"s": sample["internal_slug"]},
    ).scalar()
    assert cid is not None
    row = db_conn.execute(
        sa.text(
            "SELECT external_category_id, status, source FROM channel_category_mappings "
            "WHERE channel_id = 1 AND internal_category_id = :c"
        ),
        {"c": cid},
    ).fetchone()
    assert row is not None
    assert row[0] == sample["external_category_id"]
    assert row[1] == "accepted"
    assert row[2] == "rt079_cat"

    removed = APPLY.downgrade(db_conn)
    assert removed["rozetka"] >= 1
