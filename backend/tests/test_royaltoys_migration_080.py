"""Migration 080: Royal Toys Rozetka attribute/value channel mappings."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest
import sqlalchemy as sa

from royaltoys_migration_isolation import (
    scrub_royaltoys_079_channel_mappings,
    scrub_royaltoys_080_channel_mappings,
)

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]
DATA = REPO / "migrations" / "data" / "royaltoys"
PAYLOAD = json.loads((DATA / "channel_mappings_080.json").read_text(encoding="utf-8"))

_apply_spec = importlib.util.spec_from_file_location(
    "apply_080", REPO / "migrations" / "royaltoys" / "apply_080.py"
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
    scrub_royaltoys_080_channel_mappings(conn)
    try:
        yield conn
    finally:
        trans.rollback()
        conn.close()
        engine.dispose()


def test_payload_counts():
    assert PAYLOAD["revision"] == "080_royaltoys_channel_attr_values"
    assert len(PAYLOAD["rozetka_attribute_mappings"]) >= 50
    assert len(PAYLOAD["rozetka_value_mappings"]) >= 100


def test_upgrade_idempotent(db_conn):
    s1 = APPLY.upgrade(db_conn)
    s2 = APPLY.upgrade(db_conn)
    assert s1["attr_upserted"] >= 1
    assert s2["attr_upserted"] == 0
    assert s2["val_upserted"] == 0
    down = APPLY.downgrade(db_conn)
    assert down["attributes"] >= 1
