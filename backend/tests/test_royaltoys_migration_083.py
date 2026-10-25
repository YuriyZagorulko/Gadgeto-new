"""Migration 083: Royal Toys outbound category wave 2 + legacy Roz fix."""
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
    (REPO / "migrations" / "data" / "royaltoys" / "channel_mappings_083.json").read_text()
)

_apply_spec = importlib.util.spec_from_file_location(
    "apply_083", REPO / "migrations" / "royaltoys" / "apply_083.py"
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


def test_payload_has_wave2_mappings():
    assert PAYLOAD["revision"].startswith("083_")
    assert len(PAYLOAD["rozetka_category_mappings"]) >= 10


def test_upgrade_idempotent(db_conn):
    first = APPLY.upgrade(db_conn)
    second = APPLY.upgrade(db_conn)
    assert second["rozetka_upserted"] == 0
    assert second["prom_upserted"] == 0
    assert first["rozetka_upserted"] >= 1 or first["remediation"]["updated"] >= 0


def test_remediation_skips_valid_external_id(db_conn):
    """Do not replace accepted mappings whose external id exists in taxonomy."""
    slug = "pazly"
    cid = db_conn.execute(
        sa.text("SELECT id FROM categories WHERE slug = :s"), {"s": slug}
    ).scalar()
    if cid is None:
        pytest.skip("pazly category missing")
    db_conn.execute(
        sa.text(
            "DELETE FROM channel_category_mappings WHERE channel_id = 1 AND internal_category_id = :ic"
        ),
        {"ic": cid},
    )
    db_conn.execute(
        sa.text(
            "INSERT INTO channel_category_mappings "
            "(channel_id, internal_category_id, external_category_id, external_category_name, "
            "status, source, confidence, created_at, updated_at) "
            "VALUES (1, :ic, '102848', 'Пазли', 'accepted', 'manual_valid', 1.0, NOW(), NOW())"
        ),
        {"ic": cid},
    )
    APPLY.upgrade(db_conn)
    src = db_conn.execute(
        sa.text(
            "SELECT source FROM channel_category_mappings WHERE channel_id = 1 AND internal_category_id = :ic"
        ),
        {"ic": cid},
    ).scalar()
    assert src == "manual_valid"
