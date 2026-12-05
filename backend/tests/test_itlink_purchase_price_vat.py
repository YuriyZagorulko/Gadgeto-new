"""IT-Link purchase cost uses the higher of YML <price> and <rrp>."""

import importlib.util
import xml.etree.ElementTree as ET
from decimal import Decimal
from pathlib import Path

import psycopg2
import pytest

_ITLINK_PATH = Path(__file__).resolve().parents[1] / "app/imports/itlink.py"
_FEED_SAMPLE = (
    Path(__file__).resolve().parents[2] / "data/feeds/itlink/itlink.yml"
)


def _load_itlink():
    spec = importlib.util.spec_from_file_location("_test_itlink_vat", _ITLINK_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _MappedCategoryResolver:
    def resolve_category(self, external_id=None):
        return "Тестова категорія"


def _feed_xml(offer_xml: str) -> ET.ElementTree:
    feed = f"""<?xml version="1.0" encoding="utf-8"?>
    <yml_catalog>
      <shop>
        <categories>
          <category id="category-1">Test category</category>
        </categories>
        <offers>{offer_xml}</offers>
      </shop>
    </yml_catalog>"""
    return ET.ElementTree(ET.fromstring(feed))


def _parse_offers(
    module,
    offer_xml,
    *,
    supplier_code="itlink",
    monkeypatch,
    record_retail_price_uah=None,
):
    monkeypatch.setattr(psycopg2, "connect", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("must not connect to DB")))

    def _calculate_price(**kwargs):
        if record_retail_price_uah is not None:
            record_retail_price_uah.append(kwargs.get("price_uah"))
        return 10000

    monkeypatch.setattr(
        module,
        "process_attribute",
        lambda name, value, category_id=None: (name, value),
    )
    monkeypatch.setattr(module, "calculate_price", _calculate_price)
    monkeypatch.setattr(module, "calculate_old_price", lambda *a, **k: 12000)
    monkeypatch.setattr(module, "find_markup_multiplier", lambda *a, **k: 1.0)
    monkeypatch.setattr(
        module,
        "generate_product_seo",
        lambda *a, **k: {
            "seo_title": "",
            "meta_description": "",
            "focus_keyphrase": "",
        },
    )

    importer = module.ITLinkImporter(
        feed_path="unused",
        resolver=_MappedCategoryResolver(),
    )
    importer.SUPPLIER_CODE = supplier_code
    return list(importer.parse_offers(_feed_xml(offer_xml)))


@pytest.fixture
def itlink_module():
    return _load_itlink()


@pytest.fixture
def rate_44_3(monkeypatch):
    from app.imports import supplier_purchase_cost as spc

    monkeypatch.setattr(spc, "get_usd_rate", lambda: 44.3)
    monkeypatch.setattr(spc, "get_usd_rate_decimal", lambda: Decimal("44.3"))


def test_dynamode_adapter_uses_higher_purchase_price(itlink_module, monkeypatch, rate_44_3):
    """Adapter Dynamode: 209.04 UAH (price) vs 285.00 UAH (rrp) → purchase 285."""
    offer = """
      <offer id="dyn" available="true">
        <vendorCode>DYN-USB-C-HDMI</vendorCode>
        <name>Adapter Dynamode USB3.1 Type-C</name>
        <vendor>Dynamode</vendor>
        <price>209.04</price>
        <rrp>285</rrp>
        <currencyId>UAH</currencyId>
        <categoryId>category-1</categoryId>
      </offer>"""
    products = _parse_offers(itlink_module, offer, monkeypatch=monkeypatch)
    draft = products[0].purchase_cost_draft

    assert draft.purchase_cost_status == "confirmed"
    assert draft.source_purchase_amount == Decimal("285.00")
    assert draft.purchase_cost_usd == (Decimal("285.00") / Decimal("44.3")).quantize(
        Decimal("0.0001")
    )


def test_higher_price_selected_when_tags_reversed(itlink_module, monkeypatch, rate_44_3):
    offer = """
      <offer id="rev" available="true">
        <vendorCode>SKU-REV</vendorCode>
        <name>Test</name>
        <vendor>Brand</vendor>
        <price>285</price>
        <rrp>209.04</rrp>
        <currencyId>UAH</currencyId>
        <categoryId>category-1</categoryId>
      </offer>"""
    products = _parse_offers(itlink_module, offer, monkeypatch=monkeypatch)
    assert products[0].purchase_cost_draft.source_purchase_amount == Decimal("285.00")


def test_equal_prices_both_valid(itlink_module, monkeypatch, rate_44_3):
    offer = """
      <offer id="eq" available="true">
        <vendorCode>SKU-EQ</vendorCode>
        <name>Test</name>
        <vendor>Brand</vendor>
        <price>100</price>
        <rrp>100</rrp>
        <currencyId>UAH</currencyId>
        <categoryId>category-1</categoryId>
      </offer>"""
    products = _parse_offers(itlink_module, offer, monkeypatch=monkeypatch)
    draft = products[0].purchase_cost_draft
    assert draft.purchase_cost_status == "confirmed"
    assert draft.source_purchase_amount == Decimal("100.00")


def test_single_valid_price_used_when_other_tag_is_zero(
    itlink_module, monkeypatch, rate_44_3
):
    """When only one price tag is valid (the other is 0), use the valid one.
    IT-Link has no discounts — a single valid price is the purchase cost."""
    offer = """
      <offer id="2" available="true">
        <vendorCode>SKU-2</vendorCode>
        <name>Test</name>
        <vendor>Brand</vendor>
        <price>100</price>
        <rrp>0</rrp>
        <currencyId>UAH</currencyId>
        <categoryId>category-1</categoryId>
      </offer>"""
    products = _parse_offers(itlink_module, offer, monkeypatch=monkeypatch)
    draft = products[0].purchase_cost_draft
    assert draft.purchase_cost_status == "confirmed"
    assert draft.source_purchase_amount == Decimal("100.00")
    assert draft.purchase_cost_usd == (
        Decimal("100.00") / Decimal("44.3")
    ).quantize(Decimal("0.0001"))


def test_retail_markup_uses_purchase_max_not_lower_price(
    itlink_module, monkeypatch, rate_44_3
):
    """Retail price base must be the IT-Link purchase max (higher of price/rrp),
    not the lower <price> tag.  IT-Link has no discounts."""
    retail_uah = []
    offer = """
      <offer id="retail" available="true">
        <vendorCode>SKU-RET</vendorCode>
        <name>Test</name>
        <vendor>Brand</vendor>
        <price>209.04</price>
        <rrp>285</rrp>
        <currencyId>UAH</currencyId>
        <categoryId>category-1</categoryId>
      </offer>"""
    _parse_offers(
        itlink_module,
        offer,
        monkeypatch=monkeypatch,
        record_retail_price_uah=retail_uah,
    )
    assert retail_uah == [285.0]
    products = _parse_offers(itlink_module, offer, monkeypatch=monkeypatch)
    assert products[0].purchase_cost_draft.source_purchase_amount == Decimal("285.00")
    # IT-Link has no discounts → old_price must not be set
    assert products[0].old_price is None


def test_itlink_no_old_price_discount_created(
    itlink_module, monkeypatch, rate_44_3
):
    """IT-Link must never create old_price / discount from <price> vs <rrp>."""
    offer = """
      <offer id="nodisc" available="true">
        <vendorCode>SKU-NODISC</vendorCode>
        <name>Test No Discount</name>
        <vendor>Brand</vendor>
        <price>279.96</price>
        <rrp>355.00</rrp>
        <currencyId>UAH</currencyId>
        <categoryId>category-1</categoryId>
      </offer>"""
    products = _parse_offers(itlink_module, offer, monkeypatch=monkeypatch)
    assert products[0].old_price is None
    # Purchase cost is the higher value (355.00), not the lower (279.96)
    assert products[0].purchase_cost_draft.source_purchase_amount == Decimal("355.00")


def test_royaltoys_still_uses_price_only(itlink_module, monkeypatch, rate_44_3):
    offer = """
      <offer id="4" available="true">
        <vendorCode>SKU-4</vendorCode>
        <name>Test</name>
        <vendor>Brand</vendor>
        <price>443</price>
        <rrp>535</rrp>
        <currencyId>UAH</currencyId>
        <categoryId>category-1</categoryId>
      </offer>"""
    products = _parse_offers(
        itlink_module,
        offer,
        supplier_code="royaltoys",
        monkeypatch=monkeypatch,
    )
    assert products[0].purchase_cost_draft.source_purchase_amount == Decimal("443.00")


@pytest.mark.skipif(not _FEED_SAMPLE.is_file(), reason="local IT-Link feed sample missing")
def test_feed_sample_offer_uses_max_of_price_and_rrp(itlink_module, monkeypatch):
    root = ET.parse(_FEED_SAMPLE).getroot()
    offer = root.find(".//offer")
    cash = float(offer.findtext("price"))
    second = float(offer.findtext("rrp"))

    importer = itlink_module.ITLinkImporter()
    got = importer._itlink_purchase_uah(offer)
    assert got == max(cash, second)