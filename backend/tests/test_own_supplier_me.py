"""Own-catalogue supplier (Me) for admin-created products."""

import uuid
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest.mock import patch

import pytest

from app.api.admin import products as products_api
from app.imports.registry import SUPPLIERS
from app.services.own_supplier import OWN_SUPPLIER_CODE, OWN_SUPPLIER_NAME

MIGRATION = Path(__file__).resolve().parents[2] / "migrations/versions/078_me_supplier.py"


@pytest.fixture
def me_supplier_row(db_cursor):
    db_cursor.execute(
        """
        INSERT INTO suppliers (code, name, enabled, created_at, updated_at)
        VALUES (%s, %s, TRUE, NOW(), NOW())
        ON CONFLICT (code) DO NOTHING
        """,
        (OWN_SUPPLIER_CODE, OWN_SUPPLIER_NAME),
    )
    db_cursor.execute("SELECT id FROM suppliers WHERE code = %s", (OWN_SUPPLIER_CODE,))
    return db_cursor.fetchone()["id"]


@pytest.fixture
def external_supplier(db_cursor):
    token = uuid.uuid4().hex[:8]
    db_cursor.execute(
        """
        INSERT INTO suppliers (code, name, enabled, created_at, updated_at)
        VALUES (%s, %s, TRUE, NOW(), NOW()) RETURNING id
        """,
        (f"t-ext-{token}", f"External {token}"),
    )
    return db_cursor.fetchone()["id"]


def test_migration_is_idempotent_sql():
    mod = SourceFileLoader("m078", str(MIGRATION)).load_module()
    assert "ON CONFLICT (code) DO NOTHING" in mod.UPGRADE_SQL
    assert f"'{OWN_SUPPLIER_CODE}'" in mod.UPGRADE_SQL
    assert OWN_SUPPLIER_NAME in mod.UPGRADE_SQL


def test_me_is_not_an_import_integration():
    assert OWN_SUPPLIER_CODE not in SUPPLIERS


def test_resolve_manual_create_defaults_to_me(db_cursor, me_supplier_row):
    from app.services.own_supplier import resolve_manual_create_supplier_id

    assert resolve_manual_create_supplier_id(db_cursor, None) == me_supplier_row


def test_resolve_manual_create_honors_explicit_supplier(db_cursor, external_supplier):
    from app.services.own_supplier import resolve_manual_create_supplier_id

    assert resolve_manual_create_supplier_id(db_cursor, external_supplier) == external_supplier


def test_create_product_passes_resolved_supplier_into_insert(me_supplier_row):
    captured: list = []

    class _Cur:
        def execute(self, sql, params=None):
            captured.append((sql, params))

        def fetchone(self):
            if captured and "INSERT INTO products" in captured[-1][0]:
                return {"id": 501}
            return None

    class _Conn:
        def close(self):
            return None

    body = products_api.ProductCreate(name="Own gadget", price=0)
    with patch(
        "app.api.admin.products.admin_cursor",
        return_value=(_Conn(), _Cur()),
    ), patch(
        "app.api.admin.products.resolve_manual_create_supplier_id",
        return_value=me_supplier_row,
    ), patch(
        "app.api.admin.products.generate_product_slug",
        return_value="own-gadget",
    ):
        result = products_api.create_product(body, user={"id": 1})

    assert result["id"] == 501
    insert = next(sql for sql, _ in captured if "INSERT INTO products" in sql)
    assert "supplier_id" in insert
    _, params = next(item for item in captured if "INSERT INTO products" in item[0])
    assert params[-1] == me_supplier_row


def test_flat_product_update_does_not_include_supplier_id_field():
    """PUT /products/{id} must not silently rewrite supplier_id (editor inventory tab only)."""
    import inspect

    src = inspect.getsource(products_api.update_product)
    loop_header = src.split('for f in [', 1)[1].split("]:", 1)[0]
    assert "supplier_id" not in loop_header


def test_import_runner_matches_products_by_supplier_scope():
    from app.imports import import_runner

    source = import_runner.__file__
    with open(source, encoding="utf-8") as fh:
        text = fh.read()
    assert "WHERE supplier_id=%s AND supplier_sku=%s" in text


def test_channel_export_does_not_block_own_supplier_by_code():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "backend" / "app" / "channels"
    text = "\n".join(p.read_text(encoding="utf-8") for p in root.rglob("*.py"))
    assert OWN_SUPPLIER_CODE not in text or f"code = '{OWN_SUPPLIER_CODE}'" not in text


def test_automation_supplier_list_excludes_me(db_cursor, me_supplier_row):
    from app.tasks import state

    codes = {s["code"] for s in state.list_suppliers()}
    assert OWN_SUPPLIER_CODE not in codes
