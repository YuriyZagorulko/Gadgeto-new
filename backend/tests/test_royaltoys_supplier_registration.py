"""Royal Toys supplier registration: migration 075, registry, admin API."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from unittest.mock import patch

import pytest
import sqlalchemy as sa

from app.api.admin import suppliers as suppliers_api
from app.imports.registry import SUPPLIERS
from app.tasks import state

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]
MIGRATIONS = REPO / "migrations" / "versions"
ROYALTOYS = REPO / "migrations" / "royaltoys"

EXPECTED_SYSTEM_CODES = (
    "itlink",
    "dclink",
    "brain",
    "erc",
    "yugcontract",
    "royaltoys",
)


def _load_migration(stem: str):
    spec = importlib.util.spec_from_file_location(stem, MIGRATIONS / f"{stem}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_ensure():
    spec = importlib.util.spec_from_file_location(
        "ensure_supplier_075", ROYALTOYS / "ensure_supplier_075.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


M075 = _load_migration("075_royaltoys_supplier_ensure")
ENSURE = _load_ensure()
APPLY_074 = importlib.util.spec_from_file_location(
    "apply_074", ROYALTOYS / "apply_074.py"
)
_apply_mod = importlib.util.module_from_spec(APPLY_074)
APPLY_074.loader.exec_module(_apply_mod)


@pytest.fixture()
def db_conn():
    dsn = os.environ["TEST_DATABASE_URL"].replace("+asyncpg", "")
    engine = sa.create_engine(dsn)
    conn = engine.connect()
    trans = conn.begin()
    try:
        yield conn
    finally:
        trans.rollback()
        conn.close()
        engine.dispose()


def _purge_royaltoys(conn) -> None:
    """Remove RT supplier and scoped rows inside the outer test transaction."""
    row = conn.execute(
        sa.text("SELECT id FROM suppliers WHERE code = 'royaltoys'")
    ).fetchone()
    if not row:
        return
    sid = int(row[0])
    try:
        _apply_mod.downgrade(conn)
    except Exception:
        pass
    conn.execute(
        sa.text("DELETE FROM import_jobs WHERE supplier_id = :sid"),
        {"sid": sid},
    )
    conn.execute(sa.text("DELETE FROM suppliers WHERE id = :sid"), {"sid": sid})


def _run_075(conn):
    return ENSURE.upgrade(conn)


def test_registry_includes_all_system_suppliers():
    assert tuple(SUPPLIERS.keys()) == EXPECTED_SYSTEM_CODES
    assert SUPPLIERS["royaltoys"]["name"] == "Royal Toys"


def test_migration_075_royaltoys_already_exists_idempotent(db_conn):
    db_conn.execute(
        sa.text(
            "INSERT INTO suppliers (id, code, name, enabled, created_at, updated_at) "
            "VALUES (6, 'royaltoys', 'Royal Toys', FALSE, NOW(), NOW()) "
            "ON CONFLICT (code) DO UPDATE SET enabled = EXCLUDED.enabled"
        )
    )
    assert _run_075(db_conn) is False
    assert _run_075(db_conn) is False
    count = db_conn.execute(
        sa.text("SELECT COUNT(*) FROM suppliers WHERE code = 'royaltoys'")
    ).scalar()
    assert count == 1
    row = db_conn.execute(
        sa.text("SELECT id, enabled FROM suppliers WHERE code = 'royaltoys'")
    ).mappings().first()
    assert row["id"] == 6
    assert row["enabled"] is False


def test_migration_075_creates_when_absent_and_id6_free(db_conn):
    _purge_royaltoys(db_conn)
    cur = db_conn.execute(
        sa.text("SELECT id, code FROM suppliers WHERE id = 6")
    ).fetchone()
    assert cur is None or cur[1] == "royaltoys"
    if cur is not None:
        _purge_royaltoys(db_conn)
    assert _run_075(db_conn) is True
    row = db_conn.execute(
        sa.text("SELECT id, code, name, enabled FROM suppliers WHERE code = 'royaltoys'")
    ).mappings().first()
    assert row == {
        "id": 6,
        "code": "royaltoys",
        "name": "Royal Toys",
        "enabled": False,
    }
    seq = db_conn.execute(
        sa.text("SELECT last_value, is_called FROM suppliers_id_seq")
    ).mappings().first()
    assert seq["last_value"] >= 6


def test_migration_075_raises_when_id6_occupied_by_other(db_conn):
    _purge_royaltoys(db_conn)
    db_conn.execute(
        sa.text(
            "INSERT INTO suppliers (id, code, name, enabled, created_at, updated_at) "
            "VALUES (6, '__075_block__', 'Block', TRUE, NOW(), NOW())"
        )
    )
    with pytest.raises(ENSURE.RoyaltoysSupplierIdConflictError) as exc:
        _run_075(db_conn)
    assert "__075_block__" in str(exc.value)
    assert (
        db_conn.execute(
            sa.text("SELECT COUNT(*) FROM suppliers WHERE code = 'royaltoys'")
        ).scalar()
        == 0
    )


def test_migration_075_id6_conflict_does_not_alter_existing_mappings(db_conn):
    _purge_royaltoys(db_conn)
    db_conn.execute(
        sa.text(
            "INSERT INTO suppliers (id, code, name, enabled, created_at, updated_at) "
            "VALUES (6, '__075_block__', 'Block', TRUE, NOW(), NOW())"
        )
    )
    db_conn.execute(
        sa.text(
            "INSERT INTO supplier_categories "
            "(supplier_id, external_id, supplier_name, is_removed, created_at, updated_at) "
            "VALUES (6, 'probe-cat', 'Probe', FALSE, NOW(), NOW())"
        )
    )
    before = db_conn.execute(
        sa.text("SELECT COUNT(*) FROM supplier_categories WHERE supplier_id = 6")
    ).scalar()
    with pytest.raises(ENSURE.RoyaltoysSupplierIdConflictError):
        _run_075(db_conn)
    after = db_conn.execute(
        sa.text("SELECT COUNT(*) FROM supplier_categories WHERE supplier_id = 6")
    ).scalar()
    assert before == after == 1


def test_migration_075_does_not_overwrite_existing_name(db_conn):
    db_conn.execute(
        sa.text(
            "INSERT INTO suppliers (id, code, name, enabled, created_at, updated_at) "
            "VALUES (6, 'royaltoys', 'Custom Name', TRUE, NOW(), NOW()) "
            "ON CONFLICT (code) DO UPDATE SET name = EXCLUDED.name, enabled = EXCLUDED.enabled"
        )
    )
    _run_075(db_conn)
    row = db_conn.execute(
        sa.text("SELECT name, enabled FROM suppliers WHERE code = 'royaltoys'")
    ).mappings().first()
    assert row["name"] == "Custom Name"
    assert row["enabled"] is True


def test_migration_075_downgrade_is_noop(db_conn):
    before = db_conn.execute(
        sa.text("SELECT COUNT(*) FROM suppliers WHERE code = 'royaltoys'")
    ).scalar()
    M075.downgrade()
    after = db_conn.execute(
        sa.text("SELECT COUNT(*) FROM suppliers WHERE code = 'royaltoys'")
    ).scalar()
    assert after == before


def test_resolve_enabled_skips_disabled_royaltoys():
    rows = [
        {"id": 1, "code": "itlink", "name": "IT-Link", "enabled": True},
        {"id": 6, "code": "royaltoys", "name": "Royal Toys", "enabled": False},
    ]

    class _Cur:
        def execute(self, *args, **kwargs):
            return None

        def fetchall(self):
            return rows

    class _Conn:
        def close(self):
            return None

    with patch("app.tasks.state._cur", return_value=(_Conn(), _Cur())):
        enabled = {s["code"] for s in state.resolve_enabled_suppliers()}
    assert "royaltoys" not in enabled
    assert "itlink" in enabled


def test_system_integrations_api_lists_royaltoys():
    db_rows = [
        {"id": 1, "code": "itlink", "name": "IT-Link", "enabled": True},
        {"id": 2, "code": "dclink", "name": "DC-Link", "enabled": True},
        {"id": 3, "code": "brain", "name": "BRAIN", "enabled": True},
        {"id": 4, "code": "erc", "name": "ERC", "enabled": True},
        {"id": 5, "code": "yugcontract", "name": "YUGCONTRACT", "enabled": True},
        {"id": 6, "code": "royaltoys", "name": "Royal Toys", "enabled": False},
    ]

    class _Cur:
        def execute(self, sql, params=None):
            return None

        def fetchall(self):
            return db_rows

    class _Conn:
        def close(self):
            return None

    with patch.object(suppliers_api, "admin_cursor", return_value=(_Conn(), _Cur())):
        payload = suppliers_api.list_system_integrations(user={})

    codes = [i["code"] for i in payload["items"]]
    assert codes == list(EXPECTED_SYSTEM_CODES)
    rt = next(i for i in payload["items"] if i["code"] == "royaltoys")
    assert rt["name"] == "Royal Toys"
    assert rt["present_in_db"] is True
    assert rt["enabled"] is False
