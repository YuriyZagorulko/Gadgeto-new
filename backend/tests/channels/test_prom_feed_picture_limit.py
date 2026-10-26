"""Prom.ua feed — per-offer ``<picture>`` cap (Prom limit: 10)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from xml.etree.ElementTree import fromstring

from app.channels.prom.feed import (
    MAX_PICTURES_PER_OFFER,
    _assert_max_pictures_per_offer,
    _build_xml,
    _offer_picture_urls,
    generate_feed,
)
from app.channels.rozetka.payload import final_stock_quantity

BASE = "https://gadgeto.com.ua"


def _product(**overrides) -> dict:
    base = {
        "id": 9001,
        "name": "Тестовий товар",
        "sku": "SKU-9001",
        "price": 10000,
        "stock_qty": 0,
        "stock_status": "in_stock",
        "product_status": "PUBLISHED",
        "external_category_id": "2001",
        "brand_name": "Brand",
        "image_urls": [],
        "export_price": 100.0,
    }
    base.update(overrides)
    base["export_qty"] = final_stock_quantity(base)
    base["available"] = base["export_qty"] > 0
    return base


def _pictures_from_xml(product: dict, image_base: str = BASE) -> list[str]:
    raw = _build_xml({"2001": "Cat"}, [product], image_base).decode("utf-8")
    offer = fromstring(raw.split("?>", 1)[-1]).find(".//offer")
    return [(el.text or "") for el in offer.findall("picture")]


def _urls(n: int, *, local: bool = False) -> list[str]:
    if local:
        return [f"/media/gallery/img-{i}.jpg" for i in range(n)]
    return [f"https://cdn.example.com/img-{i}.jpg" for i in range(n)]


@pytest.mark.unit
def test_max_pictures_constant_is_ten():
    assert MAX_PICTURES_PER_OFFER == 10


@pytest.mark.unit
@pytest.mark.parametrize("count", [0, 1, 10])
def test_picture_count_up_to_limit_is_preserved(count: int):
    product = _product(image_urls=_urls(count))
    assert len(_pictures_from_xml(product, "")) == count


@pytest.mark.unit
def test_eleven_images_are_capped_at_ten():
    product = _product(image_urls=_urls(11))
    pics = _pictures_from_xml(product, "")
    assert len(pics) == 10
    assert pics[0] == "https://cdn.example.com/img-0.jpg"
    assert pics[-1] == "https://cdn.example.com/img-9.jpg"
    assert "img-10.jpg" not in pics


@pytest.mark.unit
def test_many_images_still_cap_at_ten():
    product = _product(image_urls=_urls(15))
    assert len(_pictures_from_xml(product, "")) == 10


@pytest.mark.unit
def test_first_image_stays_first_with_mixed_local_and_cdn():
    urls = [
        "/media/products/main.jpg",
        "https://cdn.example.com/second.jpg",
        * _urls(12, local=False)[2:],
    ]
    product = _product(image_urls=urls)
    pics = _pictures_from_xml(product, BASE)
    assert pics[0] == f"{BASE}/media/products/main.jpg"
    assert pics[1] == "https://cdn.example.com/second.jpg"
    assert len(pics) == 10


@pytest.mark.unit
def test_offer_picture_urls_skips_unusable_without_consuming_slots():
    urls = [
        "not-a-url",
        "/media/x.jpg",
        "https://cdn.example.com/ok.jpg",
    ]
    assert _offer_picture_urls(urls, BASE) == [
        f"{BASE}/media/x.jpg",
        "https://cdn.example.com/ok.jpg",
    ]


@pytest.mark.unit
def test_assert_max_pictures_rejects_invalid_xml():
    pictures = b"".join(
        f"<picture>https://cdn.example.com/{i}.jpg</picture>".encode()
        for i in range(11)
    )
    xml = (
        b'<?xml version="1.0" encoding="UTF-8"?>\n'
        b"<yml_catalog><shop><offers><offer id='1'>"
        + pictures
        + b"</offer></offers></shop></yml_catalog>"
    )
    with pytest.raises(ValueError, match="limit 10"):
        _assert_max_pictures_per_offer(xml)


@pytest.mark.unit
def test_generate_feed_validation_failure_does_not_overwrite_file(
        monkeypatch, tmp_path):
    out = tmp_path / "prom.xml"
    out.write_bytes(b"<yml_catalog>existing</yml_catalog>")
    products = [_product(image_urls=_urls(1))]

    monkeypatch.setattr(
        "app.channels.prom.feed.resolve_prom_image_base",
        lambda _url="": BASE,
    )
    monkeypatch.setattr(
        "app.channels.prom.feed._fetch_feed_data",
        lambda cur, channel_id, resolver: ({"2001": "Cat"}, products),
    )
    monkeypatch.setattr("app.channels.prom.feed.psycopg2.connect", MagicMock())

    def _boom(_xml, _max=10):
        raise ValueError("Prom.ua feed validation failed: simulated")

    monkeypatch.setattr(
        "app.channels.prom.feed._assert_max_pictures_per_offer",
        _boom,
    )

    with pytest.raises(ValueError, match="simulated"):
        generate_feed(output_path=str(out))

    assert out.read_bytes() == b"<yml_catalog>existing</yml_catalog>"
