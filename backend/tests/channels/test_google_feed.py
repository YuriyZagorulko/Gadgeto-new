"""Google Merchant feed: pure unit tests (no database, no HTTP).

Covers the Google field model, text hygiene, the RSS 2.0 writer, item
validation, the price rule and the identifier policy.  The database-driven
behaviour (selection gates, image batching, taxonomy mapping) lives in
``test_google_export.py``.
"""

from xml.etree.ElementTree import fromstring

import pytest

from app.channels.google.feed import _build_xml
from app.channels.google.model import (
    AVAILABILITY_IN_STOCK,
    AVAILABILITY_OUT_OF_STOCK,
    CONDITION_NEW,
    GOOGLE_CONTENT_NS,
    GOOGLE_NS,
    IDENTIFIER_EXISTS_NO,
    MAX_TITLE,
    availability_for,
    build_item,
    price_major_units,
    price_text,
)
from app.channels.google.text import (
    clean_xml_text,
    normalize_gtin,
    strip_html,
    truncate,
)
from app.channels.google.validation import (
    ISSUE_IMAGE_FABRICATED,
    ISSUE_INVALID_PRICE,
    ISSUE_MISSING_BRAND,
    ISSUE_MISSING_DESCRIPTION,
    SEVERITY_ERROR,
    SEVERITY_WARNING,
    has_blocking_issue,
    validate_item,
)

NS = "{%s}" % GOOGLE_NS
SITE = "https://gadgeto.com.ua"


def _item(**overrides):
    base = dict(
        product_id=42,
        name="Тестовий товар",
        description="Опис товару",
        link=SITE + "/product/test-tovar",
        image_url="https://cdn.example.com/main.jpg",
        additional_image_urls=[],
        price_kopecks=19953,
        stock_status="in_stock",
        brand="TestBrand",
        category_path="Комп'ютери > Периферія",
    )
    base.update(overrides)
    return build_item(**base)


def _xml_of(item, site=SITE):
    return _build_xml([item], site).decode("utf-8")


def _first_item(item, site=SITE):
    return fromstring(_xml_of(item, site)).find(".//item")


# ── XML structure & namespace ───────────────────────────────────────────────

@pytest.mark.unit
def test_feed_is_valid_rss20_with_google_namespace():
    raw = _xml_of(_item())
    assert raw.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    assert '<rss version="2.0"' in raw
    assert 'xmlns:g="%s"' % GOOGLE_NS in raw
    assert 'xmlns:c="%s"' % GOOGLE_CONTENT_NS in raw
    root = fromstring(raw)
    assert root.tag == "rss"
    assert root.find("channel") is not None


@pytest.mark.unit
def test_google_namespaced_elements_resolve():
    item = _first_item(_item())
    assert item.find(NS + "id").text == "42"
    assert item.find(NS + "price").text == "199.53 UAH"
    # Un-prefixed RSS elements
    assert item.find("title").text == "Тестовий товар"
    assert item.find("description").text == "Опис товару"
    assert item.find("link").text == SITE + "/product/test-tovar"


@pytest.mark.unit
def test_all_required_fields_are_emitted():
    item = _first_item(_item())
    for field in ("id", "title", "description", "link", "image_link",
                  "price", "availability", "condition"):
        node = item.find(NS + field) if field in (
            "id", "image_link", "price", "availability", "condition",
        ) else item.find(field)
        assert node is not None, field
        assert (node.text or "").strip(), field
    assert item.find(NS + "condition").text == CONDITION_NEW


# ── price: storefront price, no marketplace markup ─────────────────────────

@pytest.mark.unit
def test_price_is_kopecks_divided_by_100_with_currency():
    assert price_major_units(19953) == 199.53
    assert price_text(19953) == "199.53 UAH"
    assert price_text(100) == "1.00 UAH"
    assert price_text(0) == "0.00 UAH"


@pytest.mark.unit
def test_feed_price_equals_storefront_price():
    """Google requires feed price == landing-page price: no markup at all."""
    item = _item(price_kopecks=175408)
    assert item["price"] == "1754.08 UAH"
    assert _first_item(item).find(NS + "price").text == "1754.08 UAH"


@pytest.mark.unit
def test_google_never_uses_rozetka_commission_or_markup():
    """A configured 30% markup must not leak into the Google price."""
    from app.channels.export_settings import (
        DEFAULT_EXPORT_SETTINGS,
        apply_channel_export_settings,
        calculate_google_export_price,
        get_pricing_resolver,
    )

    settings = dict(DEFAULT_EXPORT_SETTINGS, price_markup_value=30,
                    price_markup_type="percentage")

    # Explicit Google branch in the pricing dispatch.
    assert get_pricing_resolver(None, "google", 1) is None
    # ...and it is applied even when a "rozetka-like" resolver is passed in.
    transformed = apply_channel_export_settings(
        {"price": 10000, "external_category_id": "x"},
        settings, None, "google", "Brand",
    )
    assert transformed["export_price"] == 100.0
    assert calculate_google_export_price(10000, settings) == 100.0
    # Rozetka with the same settings DOES apply markup — proving the branches
    # are genuinely different and Google did not fall through.
    rozetka = apply_channel_export_settings(
        {"price": 10000, "external_category_id": "x"},
        settings, _FakeRozetkaResolver(), "rozetka", "Brand",
    )
    assert rozetka["export_price"] > 100.0


class _FakeRozetkaResolver:
    """Minimal stand-in for RozetkaPricingResolver (see app/services/rozetka_pricing.py)."""

    has_rules = True

    def calculate_export_price(self, external_category_id, base_kopecks, brand=None):
        return int(base_kopecks / (1 - 0.30))


# ── stock ──────────────────────────────────────────────────────────────────

@pytest.mark.unit
def test_stock_status_maps_to_google_availability():
    assert availability_for("in_stock") == AVAILABILITY_IN_STOCK
    assert availability_for("out_of_stock") == AVAILABILITY_OUT_OF_STOCK
    assert availability_for("IN_STOCK") == AVAILABILITY_IN_STOCK
    # Anything unknown is treated as unavailable (safe direction).
    for unknown in (None, "", "backorder", "preorder_soon", "weird"):
        assert availability_for(unknown) == AVAILABILITY_OUT_OF_STOCK


@pytest.mark.unit
def test_eligible_sql_requires_published_and_in_stock():
    """Selection gate matches Prom availability (``in_stock`` only)."""
    from app.channels.google.export import _ELIGIBLE_SQL
    from app.channels.prom.export_selection import IN_STOCK_STATUS

    assert "status = 'PUBLISHED'" in _ELIGIBLE_SQL
    assert f"stock_status = '{IN_STOCK_STATUS}'" in _ELIGIBLE_SQL


@pytest.mark.unit
def test_build_item_still_maps_stock_status_for_eligible_rows():
    """``build_item`` maps availability; the SQL gate excludes non-``in_stock``."""
    assert _item(stock_status="in_stock")["availability"] == AVAILABILITY_IN_STOCK
    assert _item(stock_status="out_of_stock")["availability"] == (
        AVAILABILITY_OUT_OF_STOCK
    )


# ── images ─────────────────────────────────────────────────────────────────

@pytest.mark.unit
def test_real_image_url_is_used_and_never_fabricated():
    item = _item(image_url="https://source.dclink.com.ua/images/1316917.jpg")
    node = _first_item(item)
    assert node.find(NS + "image_link").text == (
        "https://source.dclink.com.ua/images/1316917.jpg"
    )
    assert "/media/products/" not in _xml_of(item)


@pytest.mark.unit
def test_additional_images_are_emitted_in_order():
    item = _item(
        image_url="https://cdn.example.com/main.jpg",
        additional_image_urls=[
            "https://cdn.example.com/2.jpg",
            "https://cdn.example.com/3.jpg",
        ],
    )
    node = _first_item(item)
    assert node.find(NS + "image_link").text == "https://cdn.example.com/main.jpg"
    assert [e.text for e in node.findall(NS + "additional_image_link")] == [
        "https://cdn.example.com/2.jpg",
        "https://cdn.example.com/3.jpg",
    ]


@pytest.mark.unit
def test_additional_images_are_capped():
    urls = ["https://cdn.example.com/%d.jpg" % i for i in range(50)]
    item = _item(additional_image_urls=urls)
    assert len(item["additional_image_links"]) <= 10


@pytest.mark.unit
def test_absolute_image_url_resolution_prom_parity():
    """Root-relative stored urls resolve against the site; junk is dropped."""
    from app.channels.google.export import absolute_image_url

    assert absolute_image_url(
        "https://cdn.example.com/x.jpg", SITE) == "https://cdn.example.com/x.jpg"
    assert absolute_image_url(
        "/media/uploads/x.jpg", SITE) == SITE + "/media/uploads/x.jpg"
    # Site with trailing slash: no double slash.
    assert absolute_image_url("/a.jpg", SITE + "/") == SITE + "/a.jpg"
    # Genuinely unusable values resolve to "" (dropped, like Prom).
    assert absolute_image_url("photo.jpg", SITE) == ""
    assert absolute_image_url("//cdn.example.com/x.jpg", SITE) == ""
    assert absolute_image_url("data:image/png;base64,x", SITE) == ""
    assert absolute_image_url("", SITE) == ""
    # Root-relative with no site to resolve against: dropped, not fabricated.
    assert absolute_image_url("/media/uploads/x.jpg", "") == ""


@pytest.mark.unit
def test_validation_flags_a_fabricated_media_path():
    """Regression guard for the Prom.ua /media/products/{id}.jpg bug."""
    issues = validate_item(_item(image_url="/media/products/42.jpg"))
    codes = {i["code"] for i in issues}
    assert ISSUE_IMAGE_FABRICATED in codes
    assert has_blocking_issue(issues)


# ── description: HTML stripping + XML escaping ─────────────────────────────

@pytest.mark.unit
def test_supplier_html_is_flattened_to_plain_text():
    html = "<p>Смартфон <strong>Xiaomi</strong><br>екран 6.5&quot;</p>"
    item = _item(description=html)
    assert item["description"] == 'Смартфон Xiaomi екран 6.5"'
    assert "<" not in item["description"]
    assert "strong" not in item["description"]


@pytest.mark.unit
def test_xml_special_characters_do_not_break_the_document():
    raw_text = 'A & B < C "D" \'E\''
    raw = _xml_of(_item(name=raw_text, description=raw_text))
    # The document still parses (that is the actual requirement).
    node = fromstring(raw).find(".//item")
    assert node.find("title").text == raw_text
    assert node.find("description").text == raw_text
    # And the source is properly escaped, not double-escaped.
    assert "A &amp; B &lt; C" in raw
    assert "&amp;amp;" not in raw


@pytest.mark.unit
def test_control_characters_are_stripped_so_the_feed_stays_parseable():
    """Control chars are illegal in XML 1.0 and would break the whole feed."""
    dirty = "A" + chr(12) + "B" + chr(8) + "C" + chr(0) + "D"
    assert clean_xml_text(dirty) == "ABCD"
    raw = _xml_of(_item(name=dirty, description=dirty))
    assert fromstring(raw) is not None  # would raise if the char survived


@pytest.mark.unit
def test_invisible_characters_are_removed_not_space_padded():
    """A literal empty-string replace() would insert a space per character."""
    assert clean_xml_text("A" + chr(0x200B) + "B") == "AB"
    assert clean_xml_text("Бездротовий") == "Бездротовий"
    assert strip_html("<p>Бездротовий адаптер</p>") == "Бездротовий адаптер"


@pytest.mark.unit
def test_html_entities_are_decoded_once():
    assert strip_html("A &amp;amp; B") == "A &amp; B"
    assert strip_html("5 &lt; 10 &gt; 2") == "5 < 10 > 2"


# ── brand & identifiers: never fabricate ───────────────────────────────────

@pytest.mark.unit
def test_brand_is_emitted_when_present():
    assert _item(brand="Asus")["brand"] == "Asus"
    assert _first_item(_item(brand="Asus")).find(NS + "brand").text == "Asus"


@pytest.mark.unit
def test_missing_brand_is_omitted_not_invented():
    item = _item(brand=None)
    assert "brand" not in item
    assert _first_item(item).find(NS + "brand") is None


@pytest.mark.unit
def test_missing_brand_is_only_a_warning():
    issues = validate_item(_item(brand=None))
    brand_issue = [i for i in issues if i["code"] == ISSUE_MISSING_BRAND]
    assert brand_issue and brand_issue[0]["severity"] == SEVERITY_WARNING
    assert not has_blocking_issue(issues)


@pytest.mark.unit
def test_no_gtin_is_invented_and_identifier_exists_is_used():
    item = _item(gtin=None, mpn=None)
    assert "gtin" not in item
    assert "mpn" not in item
    assert item["identifier_exists"] == IDENTIFIER_EXISTS_NO
    assert _first_item(item).find(NS + "identifier_exists").text == IDENTIFIER_EXISTS_NO


@pytest.mark.unit
def test_a_valid_gtin_is_emitted():
    # 4006381333931 is a well-formed EAN-13.
    item = _item(gtin="4006381333931")
    assert item["gtin"] == "4006381333931"
    assert "identifier_exists" not in item


@pytest.mark.unit
def test_an_invalid_gtin_is_rejected_not_published():
    """A supplier SKU / wrong check digit must never become <g:gtin>."""
    for bad in ("1234567890123",   # bad check digit
                "ITL-LA-UH803-A",   # supplier SKU
                "106569",           # internal product id
                "", None):
        assert normalize_gtin(bad) is None
        assert "gtin" not in _item(gtin=bad)


@pytest.mark.unit
def test_gtin_check_digit_validation():
    assert normalize_gtin("4006381333931") == "4006381333931"   # EAN-13
    assert normalize_gtin("96385074") == "96385074"             # EAN-8
    assert normalize_gtin("400638133393 1") == "4006381333931"  # spaces
    assert normalize_gtin("4006381333931", ) is not None
    assert normalize_gtin("12345") is None
    assert normalize_gtin("abcdefghijk") is None


@pytest.mark.unit
def test_mpn_used_when_no_gtin():
    item = _item(gtin=None, mpn="MODEL-X1")
    assert item["mpn"] == "MODEL-X1"
    assert "identifier_exists" not in item


# ── product_type / google_product_category ─────────────────────────────────

@pytest.mark.unit
def test_product_type_comes_from_internal_category_path():
    item = _item(category_path="Комп'ютери > Периферія > Адаптери")
    assert item["product_type"] == "Комп'ютери > Периферія > Адаптери"
    assert _first_item(item).find(NS + "product_type").text.startswith("Комп")


@pytest.mark.unit
def test_google_product_category_is_optional():
    item = _item(google_product_category=None)
    assert "google_product_category" not in item
    assert _first_item(item).find(NS + "google_product_category") is None
    # Absence must NOT block the export.
    assert not has_blocking_issue(validate_item(item))


@pytest.mark.unit
def test_google_product_category_is_emitted_when_mapped():
    item = _item(google_product_category="Electronics > Computers")
    assert _first_item(item).find(NS + "google_product_category").text == (
        "Electronics > Computers"
    )


# ── validation ─────────────────────────────────────────────────────────────

@pytest.mark.unit
def test_empty_description_blocks_the_item():
    issues = validate_item(_item(description="", short_description=""))
    assert any(i["code"] == ISSUE_MISSING_DESCRIPTION for i in issues)
    assert has_blocking_issue(issues)


@pytest.mark.unit
def test_short_description_is_used_when_body_is_empty():
    """A real catalogue field, not a fabrication."""
    item = _item(description="", short_description="Короткий опис")
    assert item["description"] == "Короткий опис"
    assert not has_blocking_issue(validate_item(item))


@pytest.mark.unit
def test_zero_price_blocks_the_item():
    issues = validate_item(_item(price_kopecks=0))
    assert any(i["code"] == ISSUE_INVALID_PRICE for i in issues)
    assert has_blocking_issue(issues)


@pytest.mark.unit
def test_relative_link_blocks_the_item():
    issues = validate_item(_item(link="/product/test-tovar"))
    assert has_blocking_issue(issues)


@pytest.mark.unit
def test_a_complete_item_has_no_blocking_issue():
    assert has_blocking_issue(validate_item(_item())) is False


# ── misc ───────────────────────────────────────────────────────────────────

@pytest.mark.unit
def test_title_is_truncated_to_the_google_limit():
    item = _item(name="X" * 500)
    assert len(item["title"]) <= MAX_TITLE


@pytest.mark.unit
def test_truncate_never_cuts_mid_word():
    assert truncate("alpha beta gamma", 12) == "alpha beta"
    assert truncate("short", 100) == "short"


@pytest.mark.unit
def test_feed_refuses_a_local_origin_in_production():
    """DoD: no localhost may reach a production feed.

    The guard lives in ``generate_feed`` (the entry point), not in the pure XML
    writer, so a developer can still render a feed against a local site URL
    while production refuses to publish one.
    """
    from app.channels.google import feed as feed_module
    from app.channels.google.export import is_local_origin, public_site_url

    for local in ("http://localhost:3000", "http://127.0.0.1:8000",
                  "http://0.0.0.0:3000", "http://backend:8000"):
        assert is_local_origin(local) is True
    for public in ("https://gadgeto.com.ua", "https://shop.example.com"):
        assert is_local_origin(public) is False

    # generate_feed must abort rather than write a localhost feed.
    monkey = {"ENVIRONMENT": "production"}
    with pytest.raises(ValueError, match="localhost|local"):
        feed_module._assert_publishable_site(
            "http://localhost:3000", environment=monkey["ENVIRONMENT"]
        )

    # ...and pass for a real public origin.
    feed_module._assert_publishable_site(
        "https://gadgeto.com.ua", environment="production"
    )
    # In development a local origin is allowed so the feed can be tested.
    feed_module._assert_publishable_site(
        "http://localhost:3000", environment="development"
    )
    assert public_site_url("https://gadgeto.com.ua") == "https://gadgeto.com.ua"
