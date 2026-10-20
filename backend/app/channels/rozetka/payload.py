"""Rozetka payload builder (Phase 6.3).

Converts our channel-neutral transformed product into EXACTLY the shapes
documented at the official Rozetka Seller API.
"""

from __future__ import annotations
import logging
from typing import Any, Optional
from app.channels.export_settings import parse_bool, parse_float

# Rozetka stock quantity sent for in-stock products when exact quantity is
# unknown (DC-Link does not provide exact stock counts).
ROZETKA_IN_STOCK_QUANTITY = 10

# Rozetka producer ID for products without a brand — the canonical
# "Без бренда" entry in the Rozetka producers dictionary.
ROZETKA_NO_BRAND_PRODUCER_ID = 581286
ROZETKA_NO_BRAND_PRODUCER_TITLE = "Без бренда"

logger = logging.getLogger("channels.rozetka.payload")


def final_stock_quantity(transformed: dict) -> int:
    """Final Rozetka ``stock_quantity`` for a transformed product.

    THIS is the single source of truth for the stock value that is actually
    sent to Rozetka.  It is used by every code path that determines the
    final quantity (create payload, price/stock update, export preview and
    the export-runner listing-hash computation), so the publication-status
    override can never be bypassed.

    Business rule (priority order):
      1. Compute the *normal* stock from the transformed product first:
         - ``in_stock`` with an exact positive qty  -> that exact qty;
         - ``in_stock`` without an exact qty           -> fixed default
           (ROZETKA_IN_STOCK_QUANTITY — DC-Link does not provide counts);
         - anything else                             -> raw ``stock_qty``.
      2. THEN apply the publication-status override: products whose internal
         publication status is NOT ``PUBLISHED`` (``HIDDEN``, ``DRAFT``,
         ``ARCHIVED``, ...) remain in the export (their listing is kept and
         synced), but their stock is FORCED to 0 so the existing Rozetka
         listing is de-activated.  No later pipeline layer may replace this
         0 with raw supplier stock.

    Returns an ``int`` >= 0.
    """
    product_status = (transformed.get("product_status") or "").strip()
    if product_status != "PUBLISHED":
        return 0
    # Business rule 3: a product with NO usable image cannot be sold on
    # Rozetka (a listing needs at least one picture) and must be pushed as
    # absent.  This is driven by the shared ``image_eligibility`` helper so
    # the stock path and the image path agree exactly.  The check only runs
    # when the caller actually supplied an ``images`` collection; callers
    # that pass a minimal stock-only dict (Prom, the homepage, raw preview
    # rows) are intentionally unaffected and keep their current behaviour.
    images = transformed.get("images")
    if images is not None:
        from app.channels.image_eligibility import has_usable_image
        rows = []
        for img in images:
            if isinstance(img, dict):
                rows.append(img)
            elif isinstance(img, str):
                rows.append({"url": img, "is_suppressed": False})
        if not has_usable_image(rows):
            return 0
    stock_status = (transformed.get("stock_status") or "").strip()
    if stock_status == "in_stock":
        existing = int(transformed.get("stock_qty") or 0)
        return existing if existing > 0 else ROZETKA_IN_STOCK_QUANTITY
    # Any status other than "in_stock" (out_of_stock, empty, unknown,
    # backorder, …) means the product is not available for purchase.
    # Return 0 regardless of any stale positive stock_qty in the DB.
    return 0


def _sanitize_name(name: str) -> str:
    """Strip HTML tag characters from a product name.

    Rozetka rejects names containing ``<`` or ``>`` characters with
    "Атрибут name має неприпустимі теги!" (invalid tags in name).
    Simple non-alphanumeric characters are preserved; only ``<`` and ``>``
    are stripped as they are unambiguously HTML delimiter characters.
    ``&lt;`` / ``&gt;`` entities are NOT encoded because Rozetka may not
    decode them in the title field.
    """
    return name.replace("<", "").replace(">", "").strip()

SELECT_TYPES = {"list", "listvalues", "combobox", "checkboxgroup","checkboxgroupvalues"}
INT_TYPES = {"integer"}
DECIMAL_TYPES = {"decimal"}
BOOL_TYPES = {"checkbox"}
TEXT_TYPES = {"text", "textarea", "textinput"}

class PayloadBuildError(Exception):
    pass

def normalize_param_type(param_type):
    return (param_type or "").strip().lower()

def format_param_value(param_type, *, external_value_id=None, value_name=None, warnings=None):
    t = normalize_param_type(param_type)
    if t in SELECT_TYPES:
        if external_value_id is None:
            raise PayloadBuildError("For list characteristic need Rozetka value ID")
        return [{"id": int(str(external_value_id)), "value": value_name or ""}]
    if t in INT_TYPES:
        n = parse_float(value_name)
        if not value_name or (n == 0.0 and not str(value_name or "").strip("0., ")):
            raise PayloadBuildError("Empty numeric characteristic value")
        return int(round(n))
    if t in DECIMAL_TYPES:
        return parse_float(value_name)
    if t in BOOL_TYPES:
        return parse_bool(value_name)
    if t in TEXT_TYPES:
        return value_name or ""
    if t:
        if warnings is not None:
            warnings.append("Undefined type '%s' - sent as text" % param_type)
        return value_name or ""
    if warnings is not None:
        warnings.append("Type '%s' missing from taxonomy" % param_type)
    return value_name or ""

def _require_category(transformed):
    category = transformed.get("category") or {}
    ext_cat_id = category.get("external_id")
    if not ext_cat_id:
        raise PayloadBuildError("No Rozetka external category found")
    try:
        return int(str(ext_cat_id))
    except (TypeError, ValueError) as exc:
        raise PayloadBuildError(f"Bad Rozetka category ID: {ext_cat_id!r}") from exc

def _build_params(transformed, attr_specs, warnings):
    params = []
    for entry in transformed.get("attributes") or []:
        ext_attr_id = str(entry.get("external_attribute_id") or "")
        if not ext_attr_id:
            continue
        spec = attr_specs.get(ext_attr_id)
        if spec is None:
            warnings.append("Attr %s missing from local taxonomy - skipped" % ext_attr_id)
            continue
        ptype = spec.get("type")
        external_value_id = entry.get("external_value_id")
        value_name = entry.get("value")
        # If a select/list attribute has no external_value_id, it means the
        # value mapping is missing — skip the attribute entirely rather than
        # raising a PayloadBuildError that would block the entire export.
        t = normalize_param_type(ptype)
        if t in SELECT_TYPES and external_value_id is None:
            warnings.append(
                "Attr '%s' has no external value ID — omitted from payload"
                % (entry.get("external_attribute_name") or ext_attr_id)
            )
            continue
        try:
            formatted = format_param_value(ptype, external_value_id=external_value_id, value_name=value_name, warnings=warnings)
        except PayloadBuildError as exc:
            raise PayloadBuildError("Attr '%s': %s" % (entry.get("external_attribute_name") or ext_attr_id, exc)) from exc
        params.append({
            "id": int(ext_attr_id),
            "title": entry.get("external_attribute_name") or spec.get("name") or "",
            "type": ptype,
            "value": formatted,
        })
    return params

def _pictures(transformed):
    pictures = []
    for img in transformed.get("images") or []:
        url = (img.get("url") or "").strip()
        if url and url.startswith(("http://", "https://")):
            pictures.append({"link": url})
    if not pictures:
        raise PayloadBuildError("No public images (need http/https URL)")
    return pictures

def build_create_payload(transformed, attr_specs, producer_id: int = 0):
    warnings = []
    title = _sanitize_name(transformed.get("title") or "")
    if not title:
        raise PayloadBuildError("Missing product title")
    description = (transformed.get("description") or "").strip()
    # Final stock via the canonical rule — HIDDEN/non-PUBLISHED products are
    # still created/synced but always carry stock_quantity=0 (never the raw
    # supplier stock).
    stock_qty = final_stock_quantity(transformed)
    export_price = transformed.get("export_price")
    base_price = transformed.get("price") or 0
    price_value = export_price if export_price is not None else base_price
    price = int(round(parse_float(price_value)))
    if price <= 0:
        raise PayloadBuildError(f"Invalid export price: {price}")
    # producer_title carries the RESOLVED producer name (set by
    # export_run.resolve_producer_for_export — may be "Без бренда" for a
    # missing/unknown brand).  Callers that skip producer resolution (e.g.
    # validation) fall back to the raw brand.
    producer_title = (transformed.get("producer_title")
                      or transformed.get("brand") or "").strip()
    if not producer_title:
        producer_title = ROZETKA_NO_BRAND_PRODUCER_TITLE
    producer = {"id": producer_id, "title": producer_title}
    payload = {
        "name": title, "name_ua": title,
        "category_id": _require_category(transformed),
        "price": price, "stock_quantity": stock_qty,
        "pictures": _pictures(transformed),
    }
    sku = (transformed.get("sku") or "").strip()
    if sku:
        payload["article"] = sku
    if description:
        payload["description"] = description
        payload["description_ua"] = description
    payload["producer"] = producer
    payload["available"] = stock_qty > 0
    params = _build_params(transformed, attr_specs, warnings)
    # Rozetka requires the params field to exist even if empty
    payload["params"] = params
    return payload, warnings

def build_basic_data_item(external_ref, transformed, attr_specs, include_category=False,
                          producer_id: int = 0):
    warnings = []
    title = _sanitize_name(transformed.get("title") or "")
    if not title:
        raise PayloadBuildError("Missing product title")
    ref_key = None
    if external_ref.get("item_id") is not None:
        ref_key = "item_id"
    elif external_ref.get("rz_item_id") is not None:
        ref_key = "rz_item_id"
    if ref_key is None:
        raise PayloadBuildError("Need item_id or rz_item_id for update")
    item = {ref_key: int(external_ref[ref_key]), "name": title, "name_ua": title}
    description = (transformed.get("description") or "").strip()
    if description:
        item["description"] = description
        item["description_ua"] = description
    producer_title = (transformed.get("producer_title")
                      or transformed.get("brand") or "").strip()
    if not producer_title:
        producer_title = ROZETKA_NO_BRAND_PRODUCER_TITLE
    item["producer"] = {"id": producer_id, "title": producer_title}
    sku = (transformed.get("sku") or "").strip()
    if sku:
        item["article"] = sku
    if include_category and ref_key == "item_id":
        try:
            item["category_id"] = _require_category(transformed)
        except PayloadBuildError:
            warnings.append("Cannot update category - mapping missing")
    item["params"] = _build_params(transformed, attr_specs, warnings)
    item["pictures"] = _pictures(transformed)
    return item, warnings
