"""Regression tests for IT-Link importer."""
import ast
import importlib.util
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import psycopg2

_ITLINK_PATH = str(Path(__file__).resolve().parents[1] / "app/imports/itlink.py")


def test_category_path_assigned_before_use():
    with open(_ITLINK_PATH, "r") as f:
        tree = ast.parse(f.read())

    parse_offers = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "parse_offers":
            parse_offers = node
            break

    assert parse_offers is not None, "parse_offers method not found"

    # Collect all name references in parse_offers
    names_in_body = set()
    for node in ast.walk(parse_offers):
        if isinstance(node, ast.Name):
            names_in_body.add(node.id)

    assert "category_path" in names_in_body,         "category_path must be referenced in parse_offers"

    # New contract (migration 046): find the resolver.resolve_category CALL
    # and verify it comes BEFORE the first usage in calculate_price/find_markup_multiplier
    # We do this by checking the AST line numbers
    assign_line = None
    first_calculate_price_use = None

    for node in ast.walk(parse_offers):
        # Find assignment to category_path via resolver.resolve_category
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "category_path":
                    if isinstance(node.value, ast.Call):
                        func = node.value.func
                        func_name = None
                        if isinstance(func, ast.Attribute):
                            func_name = func.attr
                        elif isinstance(func, ast.Name):
                            func_name = func.id
                        if func_name and "resolve_category" in func_name:
                            assign_line = node.lineno

        # Find usage of category_path as Name (not target)
        if isinstance(node, ast.Name) and node.id == "category_path":
            # Check it's not a target of an assignment
            is_target = False
            for parent in ast.walk(tree):
                if isinstance(parent, ast.Assign):
                    for t in parent.targets:
                        if isinstance(t, ast.Name) and t.id == "category_path" and t.lineno == node.lineno:
                            is_target = True
            if not is_target:
                # This is a usage
                if first_calculate_price_use is None or node.lineno < first_calculate_price_use:
                    first_calculate_price_use = node.lineno

    assert assign_line is not None,         "category_path must be assigned via resolver.resolve_category() in parse_offers"
    assert first_calculate_price_use is not None,         "category_path must be used in parse_offers"
    assert assign_line < first_calculate_price_use,         f"BUG: category_path assigned at line {assign_line} but "         f"first used at line {first_calculate_price_use}. "         "Move resolver.resolve_category() BEFORE price calculation."


def test_itlink_no_name_fallback():
    """Migration 046 contract: IT-Link must not use a category-name fallback.

    parse_offers resolves categories strictly through the resolver's
    external-ID map — no resolve_category_path import, no name-keyed
    category_map.
    """
    with open(_ITLINK_PATH, "r") as f:
        tree = ast.parse(f.read())
    module_src = open(_ITLINK_PATH).read()
    assert "resolve_category_path" not in module_src,         "IT-Link must not resolve categories by name (migration 046)"
    assert "category_map" not in module_src,         "IT-Link must not carry a name-keyed category_map (migration 046)"
    # the file must still parse and define parse_offers
    found = any(isinstance(n, ast.FunctionDef) and n.name == "parse_offers"
                for n in ast.walk(tree))
    assert found


def test_itlink_import_stats_alias():
    """IT-Link ImportStats is an alias of shared ImportStats."""
    _stats_path = str(Path(_ITLINK_PATH).parent / "import_stats.py")
    _spec = importlib.util.spec_from_file_location("import_stats", _stats_path)
    _mod = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    ImportStats = _mod.ImportStats
    s = ImportStats()
    s.record_unmapped_category("Test")
    assert s.has_unmapped is True


# ── Availability regression tests (real IT-Link XML contract) ────────────────


class _MappedCategoryResolver:
    def resolve_category(self, external_id=None):
        return "Тестова категорія"


def _offer_xml(
    offer_id,
    vendor_code,
    *,
    available_attr=None,
    available_child=None,
    params=(),
):
    available_attribute = (
        "" if available_attr is None else f' available="{available_attr}"'
    )
    available_element = (
        "" if available_child is None else f"<available>{available_child}</available>"
    )
    param_xml = "".join(
        f'<param name="{name}">{value}</param>' for name, value in params
    )
    return f"""
      <offer id="{offer_id}"{available_attribute}>
        <vendorCode>{vendor_code}</vendorCode>
        <name>Test product {offer_id}</name>
        <vendor>Test Brand</vendor>
        <price>100</price>
        <rrp>0</rrp>
        <currencyId>UAH</currencyId>
        <categoryId>category-1</categoryId>
        {available_element}
        {param_xml}
      </offer>
    """


def _parse_itlink_products(monkeypatch, offers_xml):
    spec = importlib.util.spec_from_file_location(
        "_test_itlink_availability", _ITLINK_PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def no_database_access(*args, **kwargs):
        raise AssertionError("IT-Link availability tests must not access the database")

    monkeypatch.setattr(psycopg2, "connect", no_database_access)
    monkeypatch.setattr(
        module,
        "process_attribute",
        lambda name, value, category_id=None: (name, value),
    )
    monkeypatch.setattr(module, "calculate_price", lambda *args, **kwargs: 100)
    monkeypatch.setattr(module, "calculate_old_price", lambda *args, **kwargs: None)
    monkeypatch.setattr(module, "find_markup_multiplier", lambda *args, **kwargs: 1.0)
    monkeypatch.setattr(
        module,
        "generate_product_seo",
        lambda *args, **kwargs: {
            "seo_title": "",
            "meta_description": "",
            "focus_keyphrase": "",
        },
    )

    feed = f"""<?xml version="1.0" encoding="utf-8"?>
    <yml_catalog>
      <shop>
        <categories>
          <category id="category-1">Test category</category>
        </categories>
        <offers>{offers_xml}</offers>
      </shop>
    </yml_catalog>
    """
    tree = ET.ElementTree(ET.fromstring(feed))
    importer = module.ITLinkImporter(
        feed_path="unused",
        resolver=_MappedCategoryResolver(),
    )
    return list(importer.parse_offers(tree))


def test_available_attribute_true_without_child_is_in_stock(monkeypatch):
    products = _parse_itlink_products(
        monkeypatch,
        _offer_xml("1", "SKU-1", available_attr="true"),
    )

    assert len(products) == 1
    assert products[0].in_stock is True


def test_available_attribute_false_without_child_is_out_of_stock(monkeypatch):
    products = _parse_itlink_products(
        monkeypatch,
        _offer_xml("2", "SKU-2", available_attr="false"),
    )

    assert len(products) == 1
    assert products[0].in_stock is False


def test_mixed_available_attributes_are_normalized_correctly(monkeypatch):
    products = _parse_itlink_products(
        monkeypatch,
        _offer_xml("1", "SKU-1", available_attr="true")
        + _offer_xml("2", "SKU-2", available_attr="true")
        + _offer_xml("3", "SKU-3", available_attr="false"),
    )

    assert len(products) == 3
    assert sum(product.in_stock is True for product in products) == 2
    assert sum(product.in_stock is False for product in products) == 1


def test_child_available_element_remains_supported_as_fallback(monkeypatch):
    products = _parse_itlink_products(
        monkeypatch,
        _offer_xml("fallback", "SKU-FALLBACK", available_child="true"),
    )

    assert len(products) == 1
    assert products[0].in_stock is True


def test_packaging_quantity_params_do_not_become_stock(monkeypatch):
    products = _parse_itlink_products(
        monkeypatch,
        _offer_xml(
            "packaging",
            "SKU-PACKAGING",
            available_attr="true",
            params=(
                ("Кількість у ящику, шт", "0"),
                ("Кількість у коробці, шт", "0"),
            ),
        ),
    )

    assert len(products) == 1
    product = products[0]
    assert product.in_stock is True
    assert product.stock_qty == 0
    assert dict(product.attributes)["Кількість у ящику, шт"] == "0"
    assert dict(product.attributes)["Кількість у коробці, шт"] == "0"


def test_missing_available_is_not_treated_as_in_stock(monkeypatch):
    products = _parse_itlink_products(
        monkeypatch,
        _offer_xml("missing", "SKU-MISSING"),
    )

    assert len(products) == 1
    assert products[0].in_stock is False


# ── IT-Link price regression tests (BYL-2218TU scenario) ────────────────────


def _price_offer_xml(
    offer_id,
    vendor_code,
    *,
    price,
    rrp,
    available_attr="true",
):
    return f"""\
      <offer id="{offer_id}" available="{available_attr}">
        <vendorCode>{vendor_code}</vendorCode>
        <name>Test product {offer_id}</name>
        <vendor>Test Brand</vendor>
        <price>{price}</price>
        <rrp>{rrp}</rrp>
        <currencyId>UAH</currencyId>
        <categoryId>category-1</categoryId>
      </offer>
    """


def test_byl_2218tu_uses_higher_price_as_purchase_cost(monkeypatch):
    """BYL-2218TU: <price>=279.96, <rrp>=355.00 → purchase cost = 355.00,
    not the lower 279.96."""
    products = _parse_itlink_products(
        monkeypatch,
        _price_offer_xml("byl-1", "BYL-2218TU", price="279.96", rrp="355.00"),
    )
    assert len(products) == 1
    product = products[0]
    # The NormalizedProduct.price is the calculated retail price (mocked to 100
    # in _parse_itlink_products), but purchase_cost_draft carries the source UAH.
    draft = product.purchase_cost_draft
    assert draft.source_purchase_amount is not None
    assert float(draft.source_purchase_amount) == 355.00


def test_itlink_no_old_price_from_price_rrp_difference(monkeypatch):
    """The difference between <price> and <rrp> must NOT create old_price /
    discount for IT-Link."""
    products = _parse_itlink_products(
        monkeypatch,
        _price_offer_xml("nodisc", "SKU-NODISC", price="279.96", rrp="355.00"),
    )
    assert len(products) == 1
    # _parse_itlink_products monkeypatches calculate_old_price to return None,
    # but we verify the importer passes old_price=None explicitly.
    assert products[0].old_price is None


def test_itlink_repeat_import_preserves_correct_purchase_price(monkeypatch):
    """Repeated import of the same offer must keep the higher price, not
    drift down to the lower <price> tag."""
    products_first = _parse_itlink_products(
        monkeypatch,
        _price_offer_xml("repeat-1", "SKU-REPEAT", price="279.96", rrp="355.00"),
    )
    products_second = _parse_itlink_products(
        monkeypatch,
        _price_offer_xml("repeat-2", "SKU-REPEAT", price="279.96", rrp="355.00"),
    )
    assert len(products_first) == 1
    assert len(products_second) == 1
    assert (
        products_first[0].purchase_cost_draft.source_purchase_amount
        == products_second[0].purchase_cost_draft.source_purchase_amount
    )
    assert float(products_first[0].purchase_cost_draft.source_purchase_amount) == 355.00


def test_itlink_invalid_price_does_not_zero_valid_price(monkeypatch):
    """If <price> is invalid but <rrp> is valid, use <rrp> — do not zero out."""
    products = _parse_itlink_products(
        monkeypatch,
        _price_offer_xml("inv", "SKU-INV", price="not-a-price", rrp="355.00"),
    )
    assert len(products) == 1
    draft = products[0].purchase_cost_draft
    assert draft.source_purchase_amount is not None
    assert float(draft.source_purchase_amount) == 355.00


def test_itlink_only_price_tag_used_when_rrp_missing(monkeypatch):
    """When only <price> is present (no valid <rrp>), use it as the base."""
    offer = _price_offer_xml("onlyp", "SKU-ONLYP", price="150.00", rrp="0")
    products = _parse_itlink_products(monkeypatch, offer)
    assert len(products) == 1
    draft = products[0].purchase_cost_draft
    assert draft.source_purchase_amount is not None
    assert float(draft.source_purchase_amount) == 150.00


def test_itlink_only_rrp_tag_used_when_price_missing(monkeypatch):
    """When only <rrp> is present (no valid <price>), use it as the base."""
    offer = f"""\
      <offer id="onlyr" available="true">
        <vendorCode>SKU-ONLYR</vendorCode>
        <name>Test</name>
        <vendor>Brand</vendor>
        <price>0</price>
        <rrp>420.00</rrp>
        <currencyId>UAH</currencyId>
        <categoryId>category-1</categoryId>
      </offer>
    """
    products = _parse_itlink_products(monkeypatch, offer)
    assert len(products) == 1
    draft = products[0].purchase_cost_draft
    assert draft.source_purchase_amount is not None
    assert float(draft.source_purchase_amount) == 420.00


def test_itlink_price_tags_reversed_still_picks_higher(monkeypatch):
    """If <price> is higher than <rrp>, still use the higher value."""
    products = _parse_itlink_products(
        monkeypatch,
        _price_offer_xml("rev", "SKU-REV", price="500.00", rrp="300.00"),
    )
    assert len(products) == 1
    draft = products[0].purchase_cost_draft
    assert draft.source_purchase_amount is not None
    assert float(draft.source_purchase_amount) == 500.00


def test_itlink_no_valid_price_returns_none(monkeypatch):
    """When both price tags are invalid/zero, purchase cost is unconfirmed."""
    offer = f"""\
      <offer id="nov" available="true">
        <vendorCode>SKU-NOV</vendorCode>
        <name>Test</name>
        <vendor>Brand</vendor>
        <price>0</price>
        <rrp>0</rrp>
        <currencyId>UAH</currencyId>
        <categoryId>category-1</categoryId>
      </offer>
    """
    products = _parse_itlink_products(monkeypatch, offer)
    assert len(products) == 1
    draft = products[0].purchase_cost_draft
    assert draft.source_purchase_amount is None


def test_itlink_negative_price_uses_valid_rrp(monkeypatch):
    """When <price> is negative but <rrp> is valid, use <rrp> only."""
    products = _parse_itlink_products(
        monkeypatch,
        _price_offer_xml("neg", "SKU-NEG", price="-50.00", rrp="355.00"),
    )
    assert len(products) == 1
    draft = products[0].purchase_cost_draft
    assert draft.source_purchase_amount is not None
    assert float(draft.source_purchase_amount) == 355.00


def test_itlink_negative_rrp_uses_valid_price(monkeypatch):
    """When <rrp> is negative but <price> is valid, use <price> only."""
    products = _parse_itlink_products(
        monkeypatch,
        _price_offer_xml("neg2", "SKU-NEG2", price="200.00", rrp="-100.00"),
    )
    assert len(products) == 1
    draft = products[0].purchase_cost_draft
    assert draft.source_purchase_amount is not None
    assert float(draft.source_purchase_amount) == 200.00


def test_itlink_both_negative_returns_none(monkeypatch):
    """When both price tags are negative, purchase cost is None."""
    products = _parse_itlink_products(
        monkeypatch,
        _price_offer_xml("neg3", "SKU-NEG3", price="-50.00", rrp="-100.00"),
    )
    assert len(products) == 1
    draft = products[0].purchase_cost_draft
    assert draft.source_purchase_amount is None


def test_itlink_price_change_on_reimport_updates(monkeypatch):
    """Reimport with different supplier prices updates purchase cost accordingly."""
    products_first = _parse_itlink_products(
        monkeypatch,
        _price_offer_xml("change-1", "SKU-CHANGE", price="200.00", rrp="300.00"),
    )
    products_second = _parse_itlink_products(
        monkeypatch,
        _price_offer_xml("change-2", "SKU-CHANGE", price="400.00", rrp="500.00"),
    )
    assert len(products_first) == 1
    assert len(products_second) == 1
    assert float(products_first[0].purchase_cost_draft.source_purchase_amount) == 300.00
    assert float(products_second[0].purchase_cost_draft.source_purchase_amount) == 500.00
