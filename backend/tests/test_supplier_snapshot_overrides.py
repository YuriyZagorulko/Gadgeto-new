"""Supplier snapshot + manual-override tests (migration 050, no DB)."""
from types import SimpleNamespace

import pytest

from app.imports import import_runner as runner_mod
from app.imports.import_runner import (
    ImportRunner,
    PROTECTED_FIELDS,
    _effective_content_updates,
)


def _product(**kw):
    base = dict(
        supplier_sku="SKU-1", sku="DCL-SKU-1", name="Supplier Name",
        description="Supplier Desc", short_description="Supplier Short",
        price=1000, old_price=None, category_path="", images=[], brand="",
        in_stock=True, attributes=[], raw_attributes=[],
        seo_title="Supplier SEO", seo_description="Supplier SEO Desc",
        focus_keyphrase="supplier-kw",
    )
    base.update(kw)
    return SimpleNamespace(**base)


class RecordingCursor:
    def __init__(self, existing=None, snapshot_cols=True, flag_cols=True):
        self.existing = existing or {}
        self.snapshot_cols = snapshot_cols
        self.flag_cols = flag_cols
        self.statements = []
        self._pending = []

    def execute(self, sql, params=None):
        self.statements.append((str(sql), params))
        upper = str(sql).strip().upper()
        if "INFORMATION_SCHEMA" in upper:
            if "SUPPLIER_PRODUCTS" in upper:
                cols = (["supplier_id", "supplier_sku", "product_id", "name",
                         "description", "short_description", "seo_title",
                         "seo_description", "focus_keyphrase",
                         "last_import_job_id", "last_seen_at",
                         "is_removed_from_feed"]
                        if self.snapshot_cols else [])
            else:
                cols = ([f"{f}_manual" for f in PROTECTED_FIELDS]
                        if self.flag_cols else [])
            self._pending = [{"column_name": c} for c in cols]
        elif "FROM PRODUCTS WHERE SUPPLIER_ID" in upper:
            self._pending = [dict(self.existing)] if self.existing else []
        elif "RETURNING ID" in upper:
            self._pending = [{"id": 777}]

    def fetchone(self):
        return self._pending[0] if self._pending else None

    def fetchall(self):
        out = list(self._pending)
        self._pending = []
        return out

    def __iter__(self):
        return iter([])


def test_scope_exact():
    assert set(PROTECTED_FIELDS) == {
        "name", "description", "short_description",
        "seo_title", "seo_description", "focus_keyphrase",
    }
    assert set(runner_mod.PROTECTED_FIELDS) == set(PROTECTED_FIELDS)


def test_no_manual_flag_updates_all_fields():
    cur = RecordingCursor(existing={"id": 5})
    updates = _effective_content_updates(cur, {"id": 5}, _product())
    assert updates["name"] == "Supplier Name"
    assert updates["description"] == "Supplier Desc"
    assert updates["seo_title"] == "Supplier SEO"


def test_name_manual_true_skips_name_only():
    cur = RecordingCursor(existing={"id": 5, "name_manual": True})
    updates = _effective_content_updates(
        cur, {"id": 5, "name_manual": True}, _product())
    assert "name" not in updates
    assert updates["description"] == "Supplier Desc"
    assert updates["seo_title"] == "Supplier SEO"


def test_each_protected_field_respected_individually():
    for field in PROTECTED_FIELDS:
        cur = RecordingCursor(existing={"id": 5, f"{field}_manual": True})
        updates = _effective_content_updates(
            cur, {"id": 5, f"{field}_manual": True}, _product())
        assert field not in updates
        for other in [f for f in PROTECTED_FIELDS if f != field]:
            assert other in updates


def test_pre050_db_keeps_legacy_behavior():
    cur = RecordingCursor(existing={"id": 5}, flag_cols=False)
    updates = _effective_content_updates(cur, {"id": 5}, _product())
    assert set(updates) == set(PROTECTED_FIELDS)


def test_itlink_product_without_short_description():
    prod = _product()
    del prod.short_description
    cur = RecordingCursor(existing={"id": 5})
    updates = _effective_content_updates(cur, {"id": 5}, prod)
    assert "short_description" not in updates



def _run_update(existing, prod=None):
    r = ImportRunner(supplier_id=1, supplier_code="dclink", job_id=42)
    cur = RecordingCursor(existing=existing)
    prod = prod or _product()
    r._update_product(cur, prod, 5, "slug-1", None, "in_stock",
                      "short", [], existing)
    return cur


def test_update_refreshes_snapshot_always():
    cur = _run_update({"id": 5, "name_manual": True})
    assert any("SUPPLIER_PRODUCTS" in s.upper()
               for s, _ in cur.statements)


def test_update_skips_manual_name_but_updates_price_stock():
    cur = _run_update({"id": 5, "name_manual": True})
    upd = [s for s, _ in cur.statements
           if s.startswith("UPDATE products SET")]
    assert upd
    assert "name=%s" not in upd[0]
    for token in ("price=%s", "old_price=%s", "stock_status=%s",
                  "description=%s", "seo_title=%s"):
        assert token in upd[0]


def test_update_without_flags_updates_everything():
    cur = _run_update({"id": 5})
    upd = [s for s, _ in cur.statements
           if s.startswith("UPDATE products SET")]
    assert upd
    for field in PROTECTED_FIELDS:
        assert f"{field}=%s" in upd[0]


def test_second_import_refreshes_snapshot_keeps_manual():
    prod_v2 = _product(name="Supplier Name v2", description="Desc v2")
    cur = _run_update({"id": 5, "name_manual": True}, prod=prod_v2)
    snap_params = [p for s, p in cur.statements
                   if s.startswith("INSERT INTO supplier_products")][0]
    assert "Supplier Name v2" in list(snap_params)
    upd = [s for s, _ in cur.statements
           if s.startswith("UPDATE products SET")][0]
    assert "name=%s" not in upd


def test_create_inserts_snapshot():
    r = ImportRunner(supplier_id=1, supplier_code="dclink", job_id=7)
    cur = RecordingCursor(existing=None)
    status, _ = r._insert_product(cur, _product(), "slug-1", None,
                                  "in_stock", "short", [])
    assert status == "created"
    assert any(s.startswith("INSERT INTO supplier_products")
               for s, _ in cur.statements)


def test_snapshot_upsert_refreshes_last_stock():
    cur = RecordingCursor()

    runner_mod._upsert_supplier_snapshot(
        cur, supplier_id=1, product_id=5,
        prod=_product(in_stock=True), job_id=100,
    )
    runner_mod._upsert_supplier_snapshot(
        cur, supplier_id=1, product_id=5,
        prod=_product(in_stock=False), job_id=101,
    )

    snapshot_inserts = [
        (sql, params) for sql, params in cur.statements
        if sql.startswith("INSERT INTO supplier_products")
    ]
    assert len(snapshot_inserts) == 2
    for (sql, params), expected_stock in zip(snapshot_inserts, (1, 0)):
        assert "last_stock=EXCLUDED.last_stock" in sql
        assert "last_import_job_id=EXCLUDED.last_import_job_id" in sql
        assert "SKU-1" in params
        assert params[-2] == expected_stock
    assert snapshot_inserts[0][1][-1] == 100
    assert snapshot_inserts[1][1][-1] == 101


def test_update_still_rewrites_categories_attributes_images():
    prod = _product(attributes=[("Color", "Red")],
                    images=["http://x.test/a.jpg"])
    r = ImportRunner(supplier_id=1, supplier_code="dclink", job_id=42)
    cur = RecordingCursor(existing={"id": 5, "description_manual": True})
    r._update_product(cur, prod, 5, "slug-1", None, "in_stock",
                      "short", [11], {"id": 5, "description_manual": True})
    joined = "\n".join(s.upper() for s, _ in cur.statements)
    assert "PRODUCT_CATEGORIES" in joined
    assert "PRODUCT_ATTRIBUTES" in joined
    assert "PRODUCT_IMAGES" in joined


def test_price_stock_always_in_update():
    prod = _product(price=555, in_stock=False)
    cur = _run_update({"id": 5, "name_manual": True,
                       "description_manual": True}, prod=prod)
    upd = [s for s, _ in cur.statements
           if s.startswith("UPDATE products SET")][0]
    assert "price=%s" in upd and "stock_status=%s" in upd


def test_set_manual_flags_only_touched_fields():
    from app.api.admin import product_editor as pe
    seen = {}

    class FakeCur:
        def execute(self, sql, params=None):
            seen.setdefault("stmts", []).append(str(sql))

    orig = pe._tcols
    pe._tcols = lambda cur, table: {f"{f}_manual"
                                    for f in PROTECTED_FIELDS}
    try:
        pe._set_manual_flags(FakeCur(), 1, {"description"})
        assert seen["stmts"]
        assert "description_manual=TRUE" in seen["stmts"][0]
        assert "name_manual" not in seen["stmts"][0]
    finally:
        pe._tcols = orig


def test_reset_endpoint_allowlist():
    from app.api.admin import product_editor as pe
    assert "name" in pe.OVERRIDABLE_FIELDS
    assert "price" not in pe.OVERRIDABLE_FIELDS
    assert "stock_status" not in pe.OVERRIDABLE_FIELDS
    assert "something_evil" not in pe.OVERRIDABLE_FIELDS
# ── Single-field reset ──────────────────────────────────────────────

def _mock_products_supplier():
    """Return a fake stock row for products with a supplier."""
    return {"id": 1, "supplier_id": 1, "name": "My Edited Name",
            "description": "My Edited Description",
            "short_description": "My Edited Short",
            "seo_title": "My SEO", "seo_description": "My SEO Desc",
            "focus_keyphrase": "my-kw"}


class _ResetFakeConn:
    def __init__(self):
        self.autocommit = True
    def close(self):
        pass
    def cursor(self, *args, **kwargs):
        return _ResetFakeCur()


_RESET_SUPPLIER_DATA = {
    "name": "Supplier Clean Name",
    "description": "Supplier Clean Desc",
    "short_description": "Supplier Clean Short",
    "seo_title": "Supplier SEO",
    "seo_description": "Supplier SEO Desc",
    "focus_keyphrase": "supplier-kw",
}


class _ResetFakeCur:
    def __init__(self):
        self._pending = []
        self.executed = []
        self._row = _mock_products_supplier()
    def execute(self, sql, params=None):
        self.executed.append((str(sql), params))
        s = " ".join(str(sql).split())
        u = s.upper()
        if "FROM PRODUCTS WHERE ID" in u:
            self._pending = [dict(self._row)]
        elif "INFORMATION_SCHEMA" in u:
            if "supplier_products" in s or "supplier_products" in str(params or ""):
                cols = list(_RESET_SUPPLIER_DATA.keys()) + ["last_import_job_id"]
            else:
                cols = [f"{f}_manual" for f in PROTECTED_FIELDS]
            self._pending = [{"column_name": c} for c in cols]
        elif "FROM SUPPLIER_PRODUCTS WHERE PRODUCT_ID" in u:
            # Generic: extract field name from the SELECT clause.
            sel = s.split("SELECT")[1].split("FROM")[0].strip()
            field = sel.replace(" ", "").lower()
            val = _RESET_SUPPLIER_DATA.get(field)
            self._pending = [{field: val}] if val is not None else [None]
        elif "UPDATE PRODUCTS" in u and "SET" in u:
            self._pending = []
            if params:
                self._row["name"] = params[0] if len(params) > 0 else self._row["name"]
        elif "DELETE FROM PRODUCT_IMAGES" in u:
            self._pending = []
        elif "UPDATE PRODUCT_IMAGES" in u:
            self._pending = []
        elif "SELECT ID FROM PRODUCT_IMAGES" in u:
            self._pending = []
        elif "SELECT COUNT" in u.upper() and "PRODUCT_IMAGES" in u.upper():
            self._pending = [{"cnt": 0}]
        else:
            self._pending = []
    def fetchone(self):
        return self._pending[0] if self._pending else None
    def fetchall(self):
        out = list(self._pending)
        self._pending = []
        return out
    def close(self):
        pass


def _mock_reset_env(pe):
    """Mock admin_cursor and _tcols for reset endpoints."""
    orig_cursor = pe.admin_cursor
    orig_tcols = pe._tcols
    cur_inst = _ResetFakeCur()
    pe.admin_cursor = lambda: (_ResetFakeConn(), cur_inst)
    cols = {f"{f}_manual" for f in PROTECTED_FIELDS}
    pe._tcols = lambda cur, table: cols
    return orig_cursor, orig_tcols, cur_inst


def test_single_field_reset_name():
    from app.api.admin import product_editor as pe
    orig_cursor, orig_tcols, cur_inst = _mock_reset_env(pe)
    try:
        res = pe.reset_override(product_id=1, field="name", user={})
        assert res["ok"] is True
        assert res["field"] == "name"
        assert res["value"] == "Supplier Clean Name"
    finally:
        pe.admin_cursor = orig_cursor
        pe._tcols = orig_tcols


def test_single_field_reset_invalid_field_rejected():
    from app.api.admin import product_editor as pe
    from fastapi import HTTPException
    orig_cursor, orig_tcols, cur_inst = _mock_reset_env(pe)
    try:
        pe.reset_override(product_id=1, field="price", user={})
        assert False, "should have raised"
    except HTTPException as e:
        assert e.status_code == 400
    finally:
        pe.admin_cursor = orig_cursor
        pe._tcols = orig_tcols


def test_single_field_reset_missing_snapshot_clears_manual_flag():
    from app.api.admin import product_editor as pe
    from fastapi import HTTPException
    orig_cursor, orig_tcols, cur_inst = _mock_reset_env(pe)
    cur_inst._row["name"] = "Manual Name"
    try:
        _RESET_SUPPLIER_DATA["name"] = None
        with pytest.raises(HTTPException) as exc_info:
            pe.reset_override(product_id=1, field="name", user={})
        assert exc_info.value.status_code == 409
        assert "немає значення" in exc_info.value.detail
        manual_updates = [
            p for s, p in cur_inst.executed
            if "name_manual=FALSE" in str(s)
        ]
        assert manual_updates
    finally:
        _RESET_SUPPLIER_DATA["name"] = "Supplier Clean Name"
        pe.admin_cursor = orig_cursor
        pe._tcols = orig_tcols

# ── Full product reset ──────────────────────────────────────────────

def test_full_reset_no_supplier_rejected():
    from app.api.admin import product_editor as pe
    from fastapi import HTTPException
    orig_cursor, orig_tcols, cur_inst = _mock_reset_env(pe)
    cur_inst._row["supplier_id"] = None
    try:
        pe.reset_to_supplier(product_id=1, user={})
        assert False, "should have raised"
    except HTTPException as e:
        assert e.status_code == 409
        assert "не прив'язано" in e.detail
    finally:
        pe.admin_cursor = orig_cursor
        pe._tcols = orig_tcols


def test_full_reset_deletes_manual_images():
    from app.api.admin import product_editor as pe
    orig_cursor, orig_tcols, cur_inst = _mock_reset_env(pe)
    try:
        pe.reset_to_supplier(product_id=1, user={})
        dels = [str(s) for s, p in cur_inst.executed
                if "DELETE" in str(s).upper()]
        assert dels, "no DELETE statements found in reset"
        assert any("product_images" in d for d in dels)
    finally:
        pe.admin_cursor = orig_cursor
        pe._tcols = orig_tcols


def test_full_reset_unsuppresses_supplier_images():
    from app.api.admin import product_editor as pe
    orig_cursor, orig_tcols, cur_inst = _mock_reset_env(pe)
    try:
        pe.reset_to_supplier(product_id=1, user={})
        unsuppr = [s for s, p in cur_inst.executed
                   if "is_suppressed=FALSE" in str(s)]
        assert unsuppr, "unsuppress UPDATE not found"
    finally:
        pe.admin_cursor = orig_cursor
        pe._tcols = orig_tcols


def test_full_reset_returns_ok():
    from app.api.admin import product_editor as pe
    orig_cursor, orig_tcols, cur_inst = _mock_reset_env(pe)
    try:
        res = pe.reset_to_supplier(product_id=1, user={})
        assert res["ok"] is True
        assert "відновлено" in res["message"]
    finally:
        pe.admin_cursor = orig_cursor
