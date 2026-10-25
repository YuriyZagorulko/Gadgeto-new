"""Migration 081: Royal Toys outbound category supplement."""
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
    (REPO / "migrations" / "data" / "royaltoys" / "channel_mappings_081.json").read_text()
)

_apply_spec = importlib.util.spec_from_file_location(
    "apply_081", REPO / "migrations" / "royaltoys" / "apply_081.py"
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


def test_payload_tier_a_only():
    assert PAYLOAD["revision"].startswith("081_")
    assert len(PAYLOAD["rozetka_category_mappings"]) >= 1
    assert all(r.get("tier") == "A" for r in PAYLOAD["rozetka_category_mappings"])


def test_upgrade_idempotent(db_conn):
    s1 = APPLY.upgrade(db_conn)
    s2 = APPLY.upgrade(db_conn)
    assert s1["rozetka_upserted"] >= 1
    assert s2["rozetka_upserted"] == 0
    APPLY.downgrade(db_conn)
