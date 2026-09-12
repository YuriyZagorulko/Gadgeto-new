"""Regression tests for the supplier-scoped, ID-based category mapping
architecture (migration 046).

Contract:
    supplier + external_category_id
        -> supplier-specific category mapping
        -> internal Gadgeto category
        -> category-specific attributes
        -> category-specific attribute values

There are NO global category mappings, NO supplier_id IS NULL category
rows, and NO category-name fallback during import.  Internal attributes
and values are NOT duplicated per supplier: two suppliers mapping to the
same internal category share the same category-specific attribute chain;
supplier-specific differences live in supplier attribute/value mappings.

All tests are unit tests — mapping data is injected into
MappingResolver instances (bypassing DB load) or importers are given
stub resolvers, so no real catalog data is touched.
"""

import pytest

from app.imports.mapping_resolver import MappingResolver
from app.imports.attribute_processor import (
    process_attribute,
    set_db_resolver,
    ATTR_UNKNOWN_VALUE,
)


def _make_resolver(**inject) -> MappingResolver:
    """Create a MappingResolver with fake data, bypassing DB load."""
    r = object.__new__(MappingResolver)
    r.supplier_code = inject.get("supplier_code", "test_supplier")
    r.attrs = inject.get("attrs", {})
    r.values = inject.get("values", {})
    r.cats = inject.get("cats", {})
    r.attrs_by_ext = inject.get("attrs_by_ext", {})
    r.values_by_ext = inject.get("values_by_ext", {})
    r.cats_by_ext = inject.get("cats_by_ext", {})
    return r


# ===================== 1. Supplier isolation ================================


def test_same_external_id_different_suppliers_independent():
    """DC-Link ext 770 and Brain ext 770 resolve independently.

    A mapping for DC-Link must never resolve Brain's category.
    """
    dclink = _make_resolver(
        supplier_code="dclink",
        cats_by_ext={"770": {"active": True, "internal_name": "Ноутбуки"}},
        cats={"Ноутбуки": {"active": True, "internal_name": "Ноутбуки"}},
    )
    brain = _make_resolver(supplier_code="brain")
    assert dclink.resolve_category(external_id="770") == "Ноутбуки"
    assert brain.resolve_category(external_id="770") is None, \
        "DC-Link's mapping must never resolve Brain's category"


# ===================== 2. Same name, different suppliers ====================


def test_same_name_different_suppliers_independent():
    """DC-Link 'Accessories' and Brain 'Accessories' map independently.

    The name itself must never determine the mapping — resolution keys
    off the supplier's own external ID.
    """
    dclink = _make_resolver(
        supplier_code="dclink",
        cats_by_ext={"111": {"active": True, "internal_name": "Аксесуари для ПК"}},
        cats={"Accessories": {"active": True, "internal_name": "Аксесуари для ПК"}},
    )
    brain = _make_resolver(
        supplier_code="brain",
        cats_by_ext={"222": {"active": True, "internal_name": "Аксесуари для телефонів"}},
        cats={"Accessories": {"active": True, "internal_name": "Аксесуари для телефонів"}},
    )
    assert dclink.resolve_category(external_id="111") == "Аксесуари для ПК"
    assert brain.resolve_category(external_id="222") == "Аксесуари для телефонів"
    # Cross-resolution by the OTHER supplier's ID must fail:
    assert dclink.resolve_category(external_id="222") is None
    assert brain.resolve_category(external_id="111") is None


# ===================== 3. Same internal category ============================


def test_two_suppliers_share_internal_category():
    """Two suppliers may map their categories to the same internal one.

    Both resolve correctly, and resolving does not duplicate or mutate
    the shared mapping entries.
    """
    entry_a = {"active": True, "internal_name": "Ноутбуки"}
    entry_b = {"active": True, "internal_name": "Ноутбуки"}
    dclink = _make_resolver(
        supplier_code="dclink", cats_by_ext={"123": entry_a},
        cats={"Ноутбуки": entry_a})
    brain = _make_resolver(
        supplier_code="brain", cats_by_ext={"1366": entry_b},
        cats={"Ноутбуки": entry_b})
    assert dclink.resolve_category(external_id="123") == "Ноутбуки"
    assert brain.resolve_category(external_id="1366") == "Ноутбуки"
    # Attribute preservation: nothing in the resolver maps was duplicated
    assert len(dclink.cats_by_ext) == 1
    assert len(brain.cats_by_ext) == 1
    assert dclink.cats_by_ext["123"] is entry_a


# ===================== 4. Missing mapping ==================================


def test_missing_mapping_is_unmapped_no_name_fallback():
    """A supplier category with no mapping stays UNMAPPED.

    Even when a name-keyed entry exists for the same category (legacy/
    diagnostics data), no name fallback may resolve it.
    """
    r = _make_resolver(
        supplier_code="dclink",
        cats={"Ноутбуки": {"active": True, "internal_name": "Ноутбуки"}},
        cats_by_ext={},
    )
    assert r.resolve_category(external_id="999") is None


def test_missing_mapping_unknown_id_stays_unmapped():
    """An unknown external ID yields None, never a name-based guess."""
    r = _make_resolver(
        supplier_code="brain",
        cats_by_ext={"123": {"active": True, "internal_name": "Ноутбуки"}},
        cats={"Ноутбуки": {"active": True, "internal_name": "Ноутбуки"}},
    )
    assert r.resolve_category(external_id="1366") is None


# ===================== 5. Disabled mapping =================================


def test_disabled_mapping_explicitly_disabled_no_fallthrough():
    """A disabled supplier mapping resolves to UNMAPPED.

    It must NOT fall through to another mapping (name-keyed or any
    legacy/global-like entry).
    """
    r = _make_resolver(
        supplier_code="dclink",
        cats_by_ext={"770": {"active": False, "internal_name": "Ноутбуки"}},
        cats={"Ноутбуки": {"active": True, "internal_name": "Ноутбуки"}},
    )
    assert r.resolve_category(external_id="770") is None


def test_disabled_mapping_does_not_resolve_other_supplier_id():
    """Disabling DC-Link's mapping does not let Brain's mapping take over."""
    dclink = _make_resolver(
        supplier_code="dclink",
        cats_by_ext={"770": {"active": False, "internal_name": "Ноутбуки"}},
    )
    brain = _make_resolver(
        supplier_code="brain",
        cats_by_ext={"770": {"active": True, "internal_name": "Ноутбуки"}},
    )
    assert dclink.resolve_category(external_id="770") is None
    assert brain.resolve_category(external_id="770") == "Ноутбуки"


def test_null_target_mapping_is_unmapped():
    """A «Не імпортувати» (NULL target) mapping yields UNMAPPED, and a
    NULL-target exclusion must not be overridden by anything else."""
    r = _make_resolver(
        supplier_code="dclink",
        cats_by_ext={"555": {"active": True, "internal_name": None}},
        cats={"Спам-категорія": {"active": True, "internal_name": None}},
    )
    assert r.resolve_category(external_id="555") is None


# ===================== 6. No global fallback ===============================


def test_legacy_global_condition_cannot_resolve():
    """A legacy/global-like condition in the fixture cannot resolve a
    supplier category: only the supplier's own ID-keyed mapping counts."""
    # Simulate the worst case: name-keyed "global" entries present,
    # no supplier-specific ID entries at all.
    r = _make_resolver(
        supplier_code="itlink",
        cats={"Ноутбуки": {"active": True, "internal_name": "Ноутбуки"}},
        cats_by_ext={},
    )
    assert r.resolve_category(external_id="4d06d5ac") is None
    assert r.resolve_category() is None


# ===================== 7. Attribute preservation ============================


def test_category_specific_attribute_resolution_preserved():
    """Supplier attribute mappings still resolve into the resolved
    internal category's category-specific attributes.

    Category resolution feeds attribute_mappings.category_id; the
    (supplier_name, category_id) key must keep working.
    """
    r = _make_resolver(
        supplier_code="dclink",
        # (supplier attr name, internal category id) -> internal attribute
        attrs={("Діагональ дисплея", 15): {
            "sa_id": 1, "active": True, "internal_name": "Діагональ екрану",
            "specific": True, "category_id": 15}},
        values={("Діагональ дисплея", '15.6"'): {
            "active": True, "value_name": '15.6"', "specific": True, "sa_id": 1}},
    )
    result = r.process_attribute(
        "Діагональ дисплея", '15.6"', category_id=15)
    assert result == ("Діагональ екрану", '15.6"')
    # The shared pipeline resolves the same way
    set_db_resolver(r)
    try:
        shared = process_attribute("Діагональ дисплея", '15.6"', category_id=15)
    finally:
        set_db_resolver(None)
    assert shared == ("Діагональ екрану", '15.6"')


def test_attribute_context_isolated_by_internal_category():
    """The same supplier attribute name resolves to DIFFERENT internal
    attributes in different internal categories — the category-dependent
    attribute architecture is untouched."""
    r = _make_resolver(
        supplier_code="brain",
        attrs={
            ("Колір", 144): {"sa_id": 1, "active": True, "internal_name": "Колір пристрою",
                             "specific": True, "category_id": 144},
            ("Колір", 127): {"sa_id": 2, "active": True, "internal_name": "Колір чорнил",
                             "specific": True, "category_id": 127},
        },
        values={("Колір", "Чорний"): {"active": True, "value_name": "Чорний",
                                      "specific": True, "sa_id": 1}},
    )
    assert r.process_attribute("Колір", "Чорний", category_id=144) \
        == ("Колір пристрою", "Чорний")
    assert r.process_attribute("Колір", "Чорний", category_id=127) \
        == ("Колір чорнил", "Чорний")
    # Both entries remain attached — no merge happened
    assert len(r.attrs) == 2


def test_id_based_attribute_resolution_preserved():
    """External-ID attribute/value resolution (Brain/DC-Link) is intact."""
    r = _make_resolver(
        supplier_code="brain",
        attrs_by_ext={"77": {"sa_id": 1, "active": True,
                             "internal_name": "Діагональ екрану"}},
        values_by_ext={(1, "99"): {"active": True, "value_name": '15.6"'}},
    )
    assert r.process_attribute(
        "Діагональ дисплея", "15.6",
        supplier_attr_external_id="77",
        supplier_value_external_id="99",
    ) == ("Діагональ екрану", '15.6"')


# ===================== 8. Cross-supplier attribute isolation ================


def test_same_supplier_attribute_name_different_meanings():
    """Two suppliers with attributes of the same name but different
    meanings keep independent supplier mappings."""
    r_a = _make_resolver(
        supplier_code="supplier_a",
        attrs_by_ext={"123": {"sa_id": 1, "active": True, "internal_name": "Колір"}},
    )
    r_b = _make_resolver(
        supplier_code="supplier_b",
        attrs_by_ext={"123": {"sa_id": 2, "active": True, "internal_name": "Довжина"}},
    )
    # Value-less resolution: attr found, value unknown -> not each other's attr
    assert r_a.process_attribute("attr", "val", supplier_attr_external_id="123") \
        == ATTR_UNKNOWN_VALUE
    assert r_b.process_attribute("attr", "val", supplier_attr_external_id="123") \
        == ATTR_UNKNOWN_VALUE
    assert r_a.attrs_by_ext["123"]["internal_name"] == "Колір"
    assert r_b.attrs_by_ext["123"]["internal_name"] == "Довжина"


# ===================== 9. Import regression (IT-Link) =======================

import importlib.util
import xml.etree.ElementTree as ET
from pathlib import Path

_ITLINK_PATH = Path(__file__).resolve().parents[2] / "backend/app/imports/itlink.py"
_BRAIN_PATH = Path(__file__).resolve().parents[2] / "backend/app/imports/brain.py"


def _load_module_046(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _stub_brain_pricing(brain):
    """Deterministic pricing without DB access (same pattern as
    test_brain_importer.fake_pricing)."""
    brain.calculate_price = lambda price_uah=None, price_usd=None, usd_rate=None, \
        supplier_code="*", category_path=None, category_ids=None: 100000
    brain.find_markup_multiplier = lambda base_price_uah, supplier_code="*", \
        category_path=None, category_ids=None: 1.3
    brain.calculate_old_price = lambda source_old_price_uah=None, markup=None: None


_XML_FEED = """<?xml version="1.0" encoding="utf-8"?>
<yml_catalog>
  <shop>
    <categories>
      <category id="770">Accessories</category>
      <category id="771">Спам-категорія</category>
    </categories>
    <offers>
      <offer id="1" available="true">
        <vendorCode>A1</vendorCode>
        <name>Товар 1</name>
        <vendor>Brand</vendor>
        <picture>https://img/1.jpg</picture>
        <price>100</price>
        <categoryId>770</categoryId>
      </offer>
      <offer id="2" available="true">
        <vendorCode>A2</vendorCode>
        <name>Товар 2</name>
        <vendor>Brand</vendor>
        <picture>https://img/2.jpg</picture>
        <price>200</price>
        <categoryId>771</categoryId>
      </offer>
    </offers>
  </shop>
</yml_catalog>
"""


class _IDResolver:
    """Supplier-scoped ID-based resolver stub (ID-only, no name fallback)."""

    def __init__(self, mapped):
        self.mapped = mapped

    def resolve_category(self, external_id=None):
        return self.mapped.get(str(external_id).strip()) if external_id else None


def _run_itlink_parse(monkeypatch, tmp_path, mapped):
    mod = _load_module_046("_test_itl_046", _ITLINK_PATH)
    monkeypatch.setattr(mod, "calculate_price", lambda *a, **k: 100000)
    monkeypatch.setattr(mod, "generate_product_seo",
                        lambda p: {"seo_title": "", "meta_description": "",
                                   "focus_keyphrase": ""})
    feed = tmp_path / "feed.xml"
    feed.write_text(_XML_FEED, encoding="utf-8")
    imp = mod.ITLinkImporter(feed_path=str(feed))
    imp.resolver = _IDResolver(mapped)
    tree = imp.parse_feed(str(feed))
    stats = imp.stats
    stats.products = imp.parse_offers(tree)
    products = list(stats.products)
    return stats, products


def test_itlink_import_resolves_by_id_only(monkeypatch, tmp_path):
    """IT-Link import regression: a product from a MAPPED category imports
    into the exact internal category; a product from an UNMAPPED category
    is skipped and reported — never imported through name matching."""
    stats, products = _run_itlink_parse(monkeypatch, tmp_path, {"770": "Ноутбуки"})

    # MAPPED (770 -> Ноутбуки) imports
    assert len(products) == 1
    assert products[0].category_path == "Ноутбуки"
    assert products[0].sku == "ITL-A1"
    # UNMAPPED (771) is skipped, not silently imported
    assert stats.skipped == 1
    assert stats.total == 2
    assert "Спам-категорія" in stats.unmapped_categories


def test_itlink_import_empty_resolver_skips_everything(monkeypatch, tmp_path):
    """With NO ID-based mappings (the pre-migration global-only state),
    nothing silently imports — categories are UNMAPPED."""
    stats, products = _run_itlink_parse(monkeypatch, tmp_path, {})
    assert products == []
    assert stats.skipped == 2
    assert set(stats.unmapped_categories) == {"Accessories", "Спам-категорія"}


# ===================== 9b. Import regression (Brain) ========================


def test_brain_unmapped_category_never_imports():
    """Brain regression: with an empty supplier-scoped resolver, a product
    of a category whose NAME is mapped elsewhere is skipped (UNMAPPED)."""
    brain = _load_module_046("_test_brain_046", _BRAIN_PATH)
    # Deterministic pricing without DB access (same pattern as
    # test_brain_importer.fake_pricing).
    _stub_brain_pricing(brain)

    class Client:
        categories = [{"categoryID": 11, "parentID": 1, "realcat": 0,
                       "name": "Телефони"}]
        vendors = []

        def authenticate(self):
            return "sid"

        @property
        def page_limit(self):
            return 10

        def get_categories(self, lang="ua"):
            return self.categories

        def get_vendors(self, lang="ua"):
            return []

        def get_products_page(self, category_id, limit=None, offset=0, lang="ua"):
            item = {
                "productID": 1, "product_code": "S0000001", "articul": "ART1",
                "name": "Товар", "categoryID": 11, "vendorID": None,
                "price": "1", "price_uah": "1",
            }
            return {"list": [item], "count": 1}

        def get_products_content(self, product_ids, lang="ua", batch_size=None):
            return []

        def logout(self):
            pass

    importer = brain.BrainImporter(client=Client())
    importer._internal_cat_ids["Ноутбуки"] = None
    importer._internal_cat_ids["Смартфони"] = None
    # The pre-migration global state: name mapped, no ID mapping
    importer.resolver = _IDResolver({})
    stats = importer.run("full")
    products = list(stats.products)
    assert products == []
    assert stats.skipped == 1
    assert "Телефони" in stats.unmapped_categories
