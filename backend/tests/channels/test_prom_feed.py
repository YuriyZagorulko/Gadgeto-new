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
        # Real ``product_images.url`` values, primary first.  Attached by
        # ``load_exportable_images`` in the DB path; supplied directly here so
        # the renderer can be tested without a database.
        "image_urls": [],
    }
    base.update(overrides)
    # Mirror _fetch_feed_data: canonical stock rule -> quantity/availability.
    base["export_qty"] = final_stock_quantity(base)
    base["available"] = base["export_qty"] > 0
    return base


def _xml(product: dict, image_base: str = "") -> str:
    """Render one offer and return the raw XML text."""
    product = dict(product)
    product.setdefault("export_price", round(product["price"] / 100.0, 2))
    return _build_xml({"2001": "Корпуси"}, [product], image_base).decode("utf-8")


def _offer(product: dict, export_price: float | None = None):
    product = dict(product)
    product["export_price"] = (
        export_price if export_price is not None
        else round(product["price"] / 100.0, 2)
    )
    payload = _xml(product).split("?>", 1)[-1]
    return fromstring(payload).find(".//offer")


def _pictures(offer) -> list[str]:
    """Every ``<picture>`` value of an offer, in document order."""
    return [(el.text or "") for el in offer.findall("picture")]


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


# ── <picture> — product image URLs ───────────────────────────────────────────
#
# Regression coverage for the fabricated-image bug: the feed used to emit
# f"{image_base}/media/products/{product_id}.jpg", a path derived from the
# product id that matches no file in this catalogue, so EVERY <picture> in the
# generated feed resolved to 404.  The feed must publish the real
# ``product_images.url`` values instead, and must never invent one.


@pytest.mark.unit
def test_picture_is_the_stored_product_image_url():
    """Case 1: a product with one image publishes exactly that url."""
    offer = _offer(_product(
        image_urls=["https://cdn.example.com/product.jpg"],
    ))
    assert _pictures(offer) == ["https://cdn.example.com/product.jpg"]


@pytest.mark.unit
def test_picture_is_absolute_and_never_a_localhost_origin():
    """Case 1: the feed must publish a full URL, not a relative path.

    Scoped to ``<picture>`` on purpose: ``<shop><url>`` comes from
    ``settings.FRONTEND_URL`` and is a separate, pre-existing concern that the
    image fix deliberately does not touch.
    """
    offer = _offer(_product(
        image_urls=["https://cdn.example.com/product.jpg"],
    ))
    pictures = _pictures(offer)
    assert pictures == ["https://cdn.example.com/product.jpg"]
    assert all("localhost" not in url for url in pictures)
    assert all(url.startswith("https://") for url in pictures)


@pytest.mark.unit
def test_fabricated_media_products_path_is_gone():
    """Case 1/3: no ``/media/products/{id}.jpg`` may survive anywhere."""
    for images in (["https://cdn.example.com/product.jpg"], []):
        raw = _xml(_product(image_urls=images),
                   image_base="https://gadgeto.com.ua")
        assert "/media/products/" not in raw
        assert "/media/products/1.jpg" not in raw


@pytest.mark.unit
def test_multiple_images_are_emitted_in_loader_order():
    """Case 2: main image first, then the additional ones, order preserved."""
    offer = _offer(_product(image_urls=[
        "https://cdn.example.com/main.jpg",
        "https://cdn.example.com/second.jpg",
        "https://cdn.example.com/third.jpg",
    ]))
    assert _pictures(offer) == [
        "https://cdn.example.com/main.jpg",
        "https://cdn.example.com/second.jpg",
        "https://cdn.example.com/third.jpg",
    ]


@pytest.mark.unit
def test_product_without_images_gets_no_picture_element():
    """Case 3: nothing to publish -> no <picture>, and no invented url."""
    for images in (None, [], ["", "   "]):
        product = _product(image_urls=images)
        assert _pictures(_offer(product)) == []
        assert "<picture>" not in _xml(product, image_base="https://gadgeto.com.ua")


@pytest.mark.unit
def test_image_base_alone_never_creates_a_picture():
    """The old code emitted a <picture> for EVERY offer when image_base was set."""
    raw = _xml(_product(image_urls=[]), image_base="https://gadgeto.com.ua")
    assert "<picture>" not in raw


@pytest.mark.unit
def test_unusable_image_urls_are_skipped():
    """Only real http(s) urls are published; junk must not reach the feed."""
    offer = _offer(_product(image_urls=[
        "   ",
        "javascript:alert(1)",
        "//cdn.example.com/protocol-relative.jpg",
        "data:image/png;base64,AAAA",
        "https://cdn.example.com/good.jpg",
    ]))
    assert _pictures(offer) == ["https://cdn.example.com/good.jpg"]


@pytest.mark.unit
def test_relative_stored_url_is_completed_with_image_base():
    """A genuinely root-relative stored url still becomes an absolute url."""
    raw = _xml(_product(image_urls=["/media/uploads/x.jpg"]),
               image_base="https://gadgeto.com.ua")
    offer = fromstring(raw.split("?>", 1)[-1]).find(".//offer")
    assert _pictures(offer) == ["https://gadgeto.com.ua/media/uploads/x.jpg"]


@pytest.mark.unit
def test_relative_stored_url_is_dropped_without_an_image_base():
    """A relative path a marketplace cannot fetch is dropped, not emitted."""
    assert _pictures(_offer(_product(image_urls=["/media/uploads/x.jpg"]))) == []


@pytest.mark.unit
def test_offer_structure_is_unchanged_by_the_image_fix():
    """The fix touches images only — every other field keeps its place."""
    offer = _offer(_product(
        image_urls=["https://cdn.example.com/main.jpg"],
        external_category_id="2034",
    ))
    assert offer.get("id") == "1"
    assert offer.get("available") == "true"
    assert offer.find("price").text == "1754"
    assert offer.find("currencyId").text == "UAH"
    assert offer.find("categoryId").text == "2034"
    assert offer.find("name").text == "Тестовий товар"
    assert offer.find("vendor").text == "TestBrand"
    assert offer.find("quantity_in_stock").text == str(ROZETKA_IN_STOCK_QUANTITY)
    assert "грн" in offer.find("description").text
    # Document order is part of the YML contract we must not disturb.
    assert [el.tag for el in offer] == [
        "price", "currencyId", "categoryId", "name", "vendor",
        "picture", "quantity_in_stock", "description",
    ]
