"""The content dictionary pass must use the REAL SupplierDictSync API.

Import #157 reached the ERC Content API and then died with
``AttributeError: 'SupplierDictSync' object has no attribute
'sync_attribute_value'`` - the call site had invented a method name instead of
using the one that exists.  These tests pin the real contract so the same
mistake cannot come back:

  * the method the content import calls really exists on SupplierDictSync;
  * its keyword arguments match the call site;
  * no production module calls the invented name any more;
  * after the dictionary/value sync the attribute pass still runs.
"""
import ast
import inspect
import os
import pathlib

import pytest

from app.imports import erc_content_import as eci
from app.imports.supplier_dict_sync import SupplierDictSync

BACKEND = pathlib.Path(__file__).resolve().parents[1]
APP = BACKEND / "app"


def test_supplier_dict_sync_exposes_sync_value_with_expected_parameters():
    assert hasattr(SupplierDictSync, "sync_value")
    params = list(inspect.signature(SupplierDictSync.sync_value).parameters)
    assert params == ["self", "supplier_attribute_id", "external_id", "value"]


def test_supplier_dict_sync_has_no_sync_attribute_value():
    """The invented name must not be added as a compatibility alias."""
    assert not hasattr(SupplierDictSync, "sync_attribute_value")


def test_no_production_module_calls_the_invented_method():
    offenders = []
    for path in APP.rglob("*.py"):
        if path.name == "supplier_dict_sync.py":
            continue
        if "sync_attribute_value" in path.read_text(encoding="utf-8"):
            offenders.append(str(path.relative_to(BACKEND)))
    assert offenders == [], f"sync_attribute_value still referenced in {offenders}"


def test_content_import_calls_sync_value_by_keyword():
    """Pin the exact call so a rename cannot silently break it again."""
    tree = ast.parse((APP / "imports" / "erc_content_import.py").read_text("utf-8"))
    calls = [
        n for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "sync_value"
    ]
    assert calls, "sync_supplier_dictionary must call sync.sync_value(...)"
    keywords = {kw.arg for kw in calls[0].keywords}
    assert keywords == {"supplier_attribute_id", "external_id", "value"}


# ------------------------------------------------------------------ behaviour

class RecordingSync:
    """Stub mirroring the real SupplierDictSync surface."""

    def __init__(self):
        self.attributes = []
        self.values = []

    def sync_attribute(self, external_id, name):
        self.attributes.append((external_id, name))
        return 1000 + int(external_id)

    def sync_value(self, supplier_attribute_id, external_id, value):
        self.values.append((supplier_attribute_id, external_id, value))
        return len(self.values)


def _ware_with_set_and_float():
    return {"id": 1, "sku": [{"code": "0-10-232"}], "groups": [
        {"id": 38, "items": [
            {"id": 10138, "title": "Довжина леза", "type": "TYPE_SET",
             "values": [{"id": 142516, "value": "92 мм"}]},
            {"id": 10141, "title": "Кількість", "type": "TYPE_FLOAT",
             "value": 1, "format": "%s шт"},
        ]},
    ]}


def test_dictionary_sync_uses_the_real_api_and_returns_counts():
    sync = RecordingSync()
    attributes, values = eci.sync_supplier_dictionary(sync, [_ware_with_set_and_float()])
    assert (attributes, values) == (2, 2)
    assert ("10138", "Довжина леза") in sync.attributes
    # TYPE_SET keeps its external value id; TYPE_FLOAT has none.
    assert (1000 + 10138, "142516", "92 мм") in sync.values
    assert (1000 + 10141, None, "1 шт") in sync.values


def test_dictionary_sync_does_not_raise_attribute_error():
    """Regression guard for the exact #157 failure."""
    sync = RecordingSync()
    try:
        eci.sync_supplier_dictionary(sync, [_ware_with_set_and_float()])
    except AttributeError as exc:  # pragma: no cover - the bug being guarded
        pytest.fail(f"content dictionary pass still raises AttributeError: {exc}")
    assert sync.attributes and sync.values


def test_attributes_are_still_resolved_after_the_dictionary_sync():
    """The pass must continue into attribute resolution, not stop at sync."""
    class Resolver:
        def process_attribute(self, name, value, **kw):
            return ("Колір", "Синій")

    index = eci.InternalCatalogIndex()
    index.attributes = {"колір": 168}
    index.values = {(168, "синій"): 146}
    resolved = eci.resolve_ware(
        eci.parse_ware_attributes(_ware_with_set_and_float()), 7, Resolver(), index)
    # The attribute pass ran after the dictionary sync and produced a row.
    assert resolved.attributes_seen == 2
    assert resolved.rows
    assert resolved.rows[0].attribute_id == 168
    assert resolved.rows[0].attribute_value_id == 146
