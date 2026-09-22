"""Prom.ua YML feed rendering tests (unit — no database, no HTTP).

Regression coverage for the "no mapping / nothing exported" audit:

  * products must NOT be dropped because ``products.stock_qty`` is 0 —
    DC-Link supplies no exact counts, ``stock_status`` is the authority
    (see ``final_stock_quantity``);
  * offer ``available`` / ``quantity_in_stock`` follow that canonical rule;
  * ``<price>`` is emitted in UAH (major units) — ``products.price`` is stored
    in KOPECKS, so the raw value must never be published as грн;
  * the category currently used by the offer comes from the accepted channel
    mapping (``external_category_id``).
"""

import pytest
from xml.etree.ElementTree import fromstring

from app.channels.prom.feed import _build_xml
from app.channels.rozetka.payload import (
    ROZETKA_IN_STOCK_QUANTITY,
    final_stock_quantity,
)


def _product(**overrides) -> dict:
    base = {
        "id": 1,
        "name": "Тестовий товар",
        "sku": "SKU-1",
        "price": 175408,          # kopecks -> 1754.08 UAH
        "stock_qty": 0,
        "stock_status": "in_stock",
        "product_status": "PUBLISHED",
        "external_category_id": "2001",
        "brand_name": "TestBrand",
    }
    base.update(overrides)
    # Mirror _fetch_feed_data: canonical stock rule -> quantity/availability.
    base["export_qty"] = final_stock_quantity(base)
    base["available"] = base["export_qty"] > 0
    return base


def _offer(product: dict, export_price: float | None = None):
    product = dict(product)
    product["export_price"] = (
        export_price if export_price is not None
        else round(product["price"] / 100.0, 2)
    )
    xml = _build_xml({"2001": "Корпуси"}, [product], "")
    payload = xml.decode("utf-8").split("?>", 1)[-1]
    return fromstring(payload).find(".//offer")


@pytest.mark.unit
def test_price_is_emitted_in_uah_not_kopecks():
    """A 1754.08 UAH product (175408 kopecks) must not be published as 175408."""
    offer = _offer(_product())
    assert offer.find("price").text == "1754"
    assert "грн" in offer.find("description").text


@pytest.mark.unit
def test_in_stock_product_with_zero_stock_qty_still_available():
    """stock_status='in_stock' + stock_qty=0 -> available, canonical quantity."""
    offer = _offer(_product(stock_qty=0, stock_status="in_stock"))
    assert offer.get("available") == "true"
    assert offer.find("quantity_in_stock").text == str(ROZETKA_IN_STOCK_QUANTITY)


@pytest.mark.unit
def test_exact_stock_qty_is_preserved():
    offer = _offer(_product(stock_qty=25, stock_status="in_stock"))
    assert offer.get("available") == "true"
    assert offer.find("quantity_in_stock").text == "25"


@pytest.mark.unit
def test_out_of_stock_product_is_not_available():
    offer = _offer(_product(stock_qty=0, stock_status="out_of_stock"))
    assert offer.get("available") == "false"
    assert offer.find("quantity_in_stock").text == "0"


@pytest.mark.unit
def test_hidden_product_is_forced_unavailable():
    """Non-PUBLISHED (HIDDEN) products keep quantity 0 even with stale stock."""
    offer = _offer(_product(stock_qty=7, stock_status="in_stock",
                            product_status="HIDDEN"))
    assert offer.get("available") == "false"
    assert offer.find("quantity_in_stock").text == "0"


@pytest.mark.unit
def test_offer_uses_mapped_external_category():
    offer = _offer(_product(external_category_id="2034"))
    assert offer.find("categoryId").text == "2034"
    assert offer.get("id") == "1"
    assert offer.find("currencyId").text == "UAH"
