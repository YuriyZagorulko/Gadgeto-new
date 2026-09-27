"""Google Merchant feed field model.

Google-specific on purpose.  It is NOT a variant of the Prom.ua YML builder:
the two feeds share no attribute names, no namespace, no price shape and no
availability vocabulary, so a "generic feed" abstraction would only hide the
differences behind a lowest-common-denominator dict.  What they DO share (the
catalogue read, image selection, channel rows, run bookkeeping) lives in the
generic layer.

Vocabulary
----------
* Namespace ``http://base.google.com/ns/1.0`` (``g:``), content namespace
  ``http://base.google.com/cns/1.0`` (``c:``) on an RSS 2.0 document.
* ``g:price`` carries value AND currency in one field (``"199.53 UAH"``), the
  documented RSS 2.0 form.
* ``g:availability`` uses Google's plain-text vocabulary (``"in stock"``).
* ``g:condition`` -- the store sells new goods only, so ``new`` is a constant,
  not a guess.
* Identifiers: a checksum-verified ``g:gtin`` is emitted when the catalogue has
  one; otherwise Google requires an explicit
  ``<g:identifier_exists>NO</g:identifier_exists>`` so the item stays eligible
  as a generic listing instead of being rejected.  Nothing is ever fabricated.
"""

from __future__ import annotations

from typing import Optional

from app.channels.google.text import (
    clean_xml_text,
    normalize_gtin,
    strip_html,
    truncate,
)

# -- XML namespaces ----------------------------------------------------------
GOOGLE_NS = "http://base.google.com/ns/1.0"
GOOGLE_CONTENT_NS = "http://base.google.com/cns/1.0"

# -- Enumerations -----------------------------------------------------------
#: The store imports new goods only.
CONDITION_NEW = "new"

AVAILABILITY_IN_STOCK = "in stock"
AVAILABILITY_OUT_OF_STOCK = "out of stock"
AVAILABILITY_PREORDER = "preorder"
AVAILABILITY_BACKORDER = "backorder"
AVAILABILITIES = frozenset(
    {
        AVAILABILITY_IN_STOCK,
        AVAILABILITY_OUT_OF_STOCK,
        AVAILABILITY_PREORDER,
        AVAILABILITY_BACKORDER,
    }
)

#: ``identifier_exists`` value meaning "this product legitimately has no
#: identifier".  Required by Google whenever gtin/mpn are absent.
IDENTIFIER_EXISTS_NO = "NO"

#: Field limits from the Google product data specification.
MAX_TITLE = 150
MAX_DESCRIPTION = 5000
MAX_ADDITIONAL_IMAGES = 10

CURRENCY = "UAH"


def availability_for(stock_status: Optional[str]) -> str:
    """Map ``products.stock_status`` to Google's availability vocabulary.

    ``in_stock`` is the only value that means available; every other status
    (including unknown ones) is treated as unavailable, which is the safe
    direction: over-advertising stock causes cancellations, under-advertising
    only loses impressions.
    """
    return (
        AVAILABILITY_IN_STOCK
        if (stock_status or "").strip().lower() == "in_stock"
        else AVAILABILITY_OUT_OF_STOCK
    )


def price_major_units(kopecks: Optional[int]) -> float:
    """``products.price`` is stored in KOPECKS; the feed needs UAH.

    Rounded to 2 decimals because that is the currency's minor unit and Google
    rejects a price with more precision than the currency allows.
    """
    try:
        return round((int(kopecks or 0)) / 100.0, 2)
    except (TypeError, ValueError):
        return 0.0


def price_text(kopecks: Optional[int]) -> str:
    """``<g:price>`` value: storefront price and currency, e.g. ``"199.53 UAH"``.

    Deliberately the RAW storefront price.  Google requires the feed price to
    match the landing-page price, so no marketplace commission, markup or
    channel multiplier may be applied here.  See also the explicit Google
    branch in ``app.channels.export_settings.get_pricing_resolver``.
    """
    return f"{price_major_units(kopecks):.2f} {CURRENCY}"


def product_type_from_path(path: Optional[str], limit: int = 750) -> str:
    """``<g:product_type>`` from the store's own category hierarchy.

    ``product_type`` is the MERCHANT's category taxonomy, not Google's.  It is
    free-form text and is deliberately NOT resolved through
    ``channel_category_mappings`` -- that is ``google_product_category``'s job.
    """
    value = clean_xml_text(path or "")
    if not value:
        return ""
    return truncate(value, limit)


def build_item(
    *,
    product_id: int,
    name: Optional[str],
    description: Optional[str],
    short_description: Optional[str] = None,
    link: str,
    image_url: str,
    additional_image_urls: Optional[list] = None,
    price_kopecks: Optional[int],
    stock_status: Optional[str],
    brand: Optional[str] = None,
    category_path: Optional[str] = None,
    google_product_category: Optional[str] = None,
    gtin: Optional[str] = None,
    mpn: Optional[str] = None,
) -> dict:
    """Assemble the neutral field dict for one ``<item>``.

    Pure: no database, no XML.  ``feed.py`` renders it, ``validation.py`` checks
    it, and the tests assert on it directly.

    Identifier policy (never fabricate):
    * a checksum-valid ``gtin`` is emitted when the catalogue has one;
    * otherwise a real ``mpn`` is emitted when present;
    * otherwise ``identifier_exists = NO`` marks the product as genuinely
      unidentified, which is the Google-sanctioned way to stay eligible.

    An empty brand is omitted -- no placeholder brand is invented.
    """
    title = truncate(strip_html(name), MAX_TITLE)

    # A supplier HTML body is the primary source; short_description is a real
    # catalogue field used only when the body is empty.
    body = strip_html(description) or strip_html(short_description)
    body = truncate(body, MAX_DESCRIPTION)

    verified_gtin = normalize_gtin(gtin)
    clean_mpn = clean_xml_text(mpn) or None

    item = {
        "id": str(product_id),
        "title": title,
        "description": body,
        "link": link,
        "image_link": image_url,
        "additional_image_links": list(additional_image_urls or [])[
            :MAX_ADDITIONAL_IMAGES
        ],
        "price": price_text(price_kopecks),
        "price_value": price_major_units(price_kopecks),
        "availability": availability_for(stock_status),
        "condition": CONDITION_NEW,
    }

    clean_brand = clean_xml_text(brand)
    if clean_brand:
        item["brand"] = truncate(clean_brand, 150)

    ptype = product_type_from_path(category_path)
    if ptype:
        item["product_type"] = ptype

    gpc = clean_xml_text(google_product_category)
    if gpc:
        item["google_product_category"] = truncate(gpc, 750)

    if verified_gtin:
        item["gtin"] = verified_gtin
    elif clean_mpn:
        item["mpn"] = truncate(clean_mpn, 150)
    else:
        item["identifier_exists"] = IDENTIFIER_EXISTS_NO

    return item


__all__ = [
    "AVAILABILITIES",
    "AVAILABILITY_BACKORDER",
    "AVAILABILITY_IN_STOCK",
    "AVAILABILITY_OUT_OF_STOCK",
    "AVAILABILITY_PREORDER",
    "CONDITION_NEW",
    "CURRENCY",
    "GOOGLE_CONTENT_NS",
    "GOOGLE_NS",
    "IDENTIFIER_EXISTS_NO",
    "MAX_ADDITIONAL_IMAGES",
    "MAX_DESCRIPTION",
    "MAX_TITLE",
    "availability_for",
    "build_item",
    "price_major_units",
    "price_text",
    "product_type_from_path",
]
