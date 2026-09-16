"""Tests for Rozetka payload stock_quantity mapping.

Verifies the business rule:
  in_stock     → stock_quantity = 10
  out_of_stock → stock_quantity = 0
"""

from app.channels.rozetka.payload import (
    ROZETKA_IN_STOCK_QUANTITY,
    build_create_payload,
)

ATTR_SPECS = {}


def _transformed(**overrides):
    base = {
        "title": "Test Product",
        "description": "Test description",
        "price": 2400,
        "export_price": 2400,
        "currency": "UAH",
        "stock_qty": 0,
        "stock_status": "in_stock",
        "product_status": "PUBLISHED",
        "sku": "DCL-R80 Plus (Black)",
        "brand": "Bloody",
        "category": {"external_id": "80172", "name": "Комп'ютерні миші"},
        "attributes": [],
        "images": [{"url": "https://example.com/img.jpg", "alt": "", "sort_order": 0, "is_primary": True}],
    }
    base.update(overrides)
    return base


def test_create_payload_in_stock_uses_10():
    """in_stock product → stock_quantity=10."""
    payload, _ = build_create_payload(_transformed(stock_status="in_stock"), ATTR_SPECS)
    assert payload["stock_quantity"] == ROZETKA_IN_STOCK_QUANTITY
    assert payload["stock_quantity"] == 10
    assert payload["available"] is True


def test_create_payload_out_of_stock_uses_0():
    """out_of_stock product → stock_quantity=0."""
    payload, _ = build_create_payload(_transformed(stock_status="out_of_stock"), ATTR_SPECS)
    assert payload["stock_quantity"] == 0
    assert payload["available"] is False


def test_create_payload_keeps_existing_stock_qty_for_in_stock():
    """in_stock with a real positive stock_qty keeps that quantity."""
    payload, _ = build_create_payload(
        _transformed(stock_status="in_stock", stock_qty=25), ATTR_SPECS)
    assert payload["stock_quantity"] == 25


def test_create_payload_missing_stock_status_defaults_zero():
    """Missing stock_status (unknown) → stock_quantity=0."""
    payload, _ = build_create_payload(_transformed(stock_status=""), ATTR_SPECS)
    assert payload["stock_quantity"] == 0
    assert payload["available"] is False


def test_create_payload_out_of_stock_stale_qty_ignored():
    """Regression: out_of_stock with old positive stock_qty must give 0.

    Gadgeto's business rule: ``in_stock`` is the single source of truth.
    A stale positive ``stock_qty`` from a previous in-stock period must
    NOT leak into Rozetka when the product is now out of stock.
    """
    payload, _ = build_create_payload(
        _transformed(stock_status="out_of_stock", stock_qty=7), ATTR_SPECS)
    assert payload["stock_quantity"] == 0
    assert payload["available"] is False


def test_create_payload_out_of_stock_zero_qty_still_zero():
    """out_of_stock with explicit zero stock_qty → 0."""
    payload, _ = build_create_payload(
        _transformed(stock_status="out_of_stock", stock_qty=0), ATTR_SPECS)
    assert payload["stock_quantity"] == 0
    assert payload["available"] is False


def test_final_stock_out_of_stock_stale_qty_ignored():
    """Direct final_stock_quantity test: out_of_stock + stale qty → 0."""
    from app.channels.rozetka.payload import final_stock_quantity
    assert final_stock_quantity({
        "stock_status": "out_of_stock", "stock_qty": 7,
        "product_status": "PUBLISHED",
    }) == 0
    assert final_stock_quantity({
        "stock_status": "out_of_stock", "stock_qty": 0,
        "product_status": "PUBLISHED",
    }) == 0


def test_create_payload_price_pipeline_untouched():
    """export_price flows through unchanged; price uses export_price."""
    payload, _ = build_create_payload(
        _transformed(stock_status="in_stock", price=2400, export_price=2400),
        ATTR_SPECS)
    assert payload["price"] == 2400
    assert payload["stock_quantity"] == 10


# ── UPDATE (PUT /items/mass-update) payload ────────────────────────────


def _update_stock_quantity(stock_status, stock_qty, product_status="PUBLISHED"):
    """Mirror export_run.rozetka_stock_quantity for the transformed dict."""
    from app.channels.export_run import rozetka_stock_quantity
    return rozetka_stock_quantity({"stock_status": stock_status,
                                   "stock_qty": stock_qty,
                                   "product_status": product_status})


def test_update_stock_in_stock_uses_10():
    """update_price_stock for in_stock product sends stock_quantity=10."""
    from unittest.mock import MagicMock
    from app.channels.base import RozetkaAdapter

    api = MagicMock()
    adapter = RozetkaAdapter(api_client=api)
    adapter.update_price_stock({
        "sku": "DCL-R80 Plus (Black)",
        "external_ref": {"rz_item_id": 123},
        "price": 2400.0,
        "stock_quantity": _update_stock_quantity("in_stock", 0),
    })
    items = api.mass_update_price_stock.call_args[0][0]
    assert items[0]["item_rz_id"] == 123
    assert items[0]["price"] == 2400
    assert items[0]["stock_quantity"] == 10


def test_update_stock_out_of_stock_uses_0():
    """update_price_stock for out_of_stock product sends stock_quantity=0."""
    from unittest.mock import MagicMock
    from app.channels.base import RozetkaAdapter

    api = MagicMock()
    adapter = RozetkaAdapter(api_client=api)
    adapter.update_price_stock({
        "sku": "DCL-R80 Plus (Black)",
        "external_ref": {"rz_item_id": 123},
        "price": 2400.0,
        "stock_quantity": _update_stock_quantity("out_of_stock", 0),
    })
    items = api.mass_update_price_stock.call_args[0][0]
    assert items[0]["item_rz_id"] == 123
    assert items[0]["price"] == 2400
    assert items[0]["stock_quantity"] == 0


def test_update_stock_lifecycle_10_0_10():
    """Lifecycle: in_stock → 10, out_of_stock → 0, in_stock → 10."""
    assert _update_stock_quantity("in_stock", 0) == 10
    assert _update_stock_quantity("out_of_stock", 0) == 0
    assert _update_stock_quantity("in_stock", 0) == 10


def test_update_stock_preserves_positive_exact_qty():
    """A supplier-provided exact positive stock_qty is preserved."""
    assert _update_stock_quantity("in_stock", 25) == 25
    assert _update_stock_quantity("in_stock", 0) == 10


def test_update_stock_hidden_product_returns_0():
    """A HIDDEN product (e.g. after supplier removal) gets stock_quantity=0
    regardless of stock_status, so its existing Rozetka listing is deactivated."""
    assert _update_stock_quantity("in_stock", 0, product_status="HIDDEN") == 0
    assert _update_stock_quantity("in_stock", 25, product_status="HIDDEN") == 0
    assert _update_stock_quantity("out_of_stock", 0, product_status="HIDDEN") == 0
    assert _update_stock_quantity("in_stock", 10, product_status="DRAFT") == 0
    assert _update_stock_quantity("in_stock", 10, product_status="ARCHIVED") == 0


# ═════════════════════════════════════════════════════════════════════════════
# Business-rule matrix (publication status × stock) — the required cases
# ═════════════════════════════════════════════════════════════════════════════


def test_rule_published_stock_10_sends_10():
    """Published + stock 10 → stock_quantity = 10."""
    assert _update_stock_quantity("in_stock", 10) == 10


def test_rule_published_stock_0_sends_0():
    """Published + stock 0 (out_of_stock) → stock_quantity = 0."""
    assert _update_stock_quantity("out_of_stock", 0) == 0
    assert _update_stock_quantity("", 0) == 0


def test_rule_published_in_stock_without_exact_qty_keeps_default():
    """Published + in_stock qty 0 keeps the documented Rozetka default 10."""
    assert _update_stock_quantity("in_stock", 0) == ROZETKA_IN_STOCK_QUANTITY


def test_rule_hidden_stock_10_sends_0():
    """Hidden + stock 10 → stock_quantity = 0."""
    assert _update_stock_quantity("in_stock", 10, product_status="HIDDEN") == 0


def test_rule_hidden_stock_0_sends_0():
    """Hidden + stock 0 → stock_quantity = 0."""
    assert _update_stock_quantity("out_of_stock", 0, product_status="HIDDEN") == 0
    assert _update_stock_quantity("", 0, product_status="HIDDEN") == 0


def test_rule_hidden_supplier_stock_positive_sends_0():
    """Hidden + supplier stock > 0 → stock_quantity = 0 (the publication
    override wins over every supplier-stock source)."""
    assert _update_stock_quantity("in_stock", 500, product_status="HIDDEN") == 0
    assert _update_stock_quantity("in_stock", 25, product_status="HIDDEN") == 0


def test_rule_published_supplier_stock_positive_kept():
    """Published + supplier stock > 0 → supplier stock is used as before."""
    assert _update_stock_quantity("in_stock", 25) == 25
    assert _update_stock_quantity("in_stock", 500) == 500


def test_rule_hidden_to_published_restores_calculated_stock():
    """Switch Hidden → Published → the calculated stock appears again."""
    hidden = _update_stock_quantity("in_stock", 25, product_status="HIDDEN")
    published = _update_stock_quantity("in_stock", 25, product_status="PUBLISHED")
    assert hidden == 0
    assert published == 25


def test_rule_published_to_hidden_zeroes_stock():
    """Switch Published → Hidden → the stock becomes 0."""
    published = _update_stock_quantity("in_stock", 25, product_status="PUBLISHED")
    hidden = _update_stock_quantity("in_stock", 25, product_status="HIDDEN")
    assert published == 25
    assert hidden == 0


# ═════════════════════════════════════════════════════════════════════════════
# CREATE payload path — must apply the SAME publication-status override
# ═════════════════════════════════════════════════════════════════════════════


def test_create_payload_hidden_product_uses_0():
    """CREATE payload for a HIDDEN product must carry stock_quantity=0 even
    when the supplier reports in_stock with a positive qty (the raw supplier
    stock must never leak into the payload through a second code path)."""
    payload, _ = build_create_payload(
        _transformed(stock_status="in_stock", stock_qty=25,
                     product_status="HIDDEN"),
        ATTR_SPECS)
    assert payload["stock_quantity"] == 0
    assert payload["available"] is False


def test_create_payload_published_keeps_calculated_stock():
    """CREATE payload for a PUBLISHED product keeps the normal stock rule."""
    payload, _ = build_create_payload(
        _transformed(stock_status="in_stock", stock_qty=25,
                     product_status="PUBLISHED"),
        ATTR_SPECS)
    assert payload["stock_quantity"] == 25
    assert payload["available"] is True


def test_create_payload_hidden_name_price_article_still_exported():
    """HIDDEN products are still exported normally — only the stock is forced
    to 0; name, price, article, category and pictures stay intact."""
    payload, _ = build_create_payload(
        _transformed(stock_status="in_stock", stock_qty=42,
                     product_status="HIDDEN"),
        ATTR_SPECS)
    assert payload["stock_quantity"] == 0
    assert payload["price"] == 2400
    assert payload["name"] == "Test Product"
    assert payload["article"] == "DCL-R80 Plus (Black)"
    assert payload["category_id"] == 80172
    assert payload["pictures"]


# ═════════════════════════════════════════════════════════════════════════════
# Listing-hash pipeline — PUBLISHED ↔ HIDDEN must change the commercial hash
# so the export runner does NOT skip the de-activation/re-activation update.
# ═════════════════════════════════════════════════════════════════════════════


class _FakeResolver:
    """Minimal resolver for compute_listing_hashes (content-hash inputs)."""

    def resolve_category(self, internal_category_id):
        return {"external_category_id": "80172",
                "external_category_name": "Комп'ютерні миші"}

    def resolve_attribute(self, internal_attribute_id, external_category_id=None):
        return None

    def resolve_value(self, internal_value_id, external_category_id=None):
        return None

    def resolve_value_by_text(self, attribute_id, value_text,
                              external_category_id=None):
        return None


def _listing_hashes(product_status, stock_status, stock_qty):
    """(content_hash, commercial_hash) — mirrors what _process_product would
    compute for a product with the given publication/stock state."""
    from app.channels.export_run import compute_listing_hashes

    resolver = _FakeResolver()
    product = {
        "id": 1, "name": "Test Product",
        "description": "Test description", "price": 2400,
        "currency": "UAH", "stock_qty": stock_qty,
        "stock_status": stock_status, "status": product_status,
        "brand": {"id": 1, "name": "Bloody"},
        "sku": "DCL-R80 Plus (Black)", "supplier_sku": None,
        "categories": [{"category_id": 5, "category_name": "Миші"}],
        "attributes": [], "images": [
            {"id": 1, "url": "https://example.com/img.jpg", "path": None,
             "alt": "", "sort_order": 0, "is_primary": True,
             "is_suppressed": False}],
    }
    transformed = {
        "brand": "Bloody", "producer_id": 1980,
        "export_price": 2400.0, "stock_qty": stock_qty,
        "stock_status": stock_status, "currency": "UAH",
        "product_status": product_status,
    }
    return compute_listing_hashes(resolver, product, transformed, None)


def test_commercial_hash_changes_for_published_to_hidden():
    """PUBLISHED in_stock 10 → HIDDEN in_stock 10 MUST change the commercial
    hash even though the raw supplier fields are identical.  Without this the
    export runner reports the product as 'unchanged' and never de-activates
    the existing Rozetka listing (the root cause of the reported bug)."""
    published, hidden = (
        _listing_hashes("PUBLISHED", "in_stock", 10),
        _listing_hashes("HIDDEN", "in_stock", 10),
    )
    assert published[1] != hidden[1]
    # Content is untouched by the status flip — only commercial changes.
    assert published[0] == hidden[0]


def test_commercial_hash_lifecycle_published_hidden_published():
    """Hash lifecycle: PUBLISHED → HIDDEN → PUBLISHED changes back, so the
    stock re-activation update (0 → calculated) is also re-triggered."""
    first, hidden, third = (
        _listing_hashes("PUBLISHED", "in_stock", 10),
        _listing_hashes("HIDDEN", "in_stock", 10),
        _listing_hashes("PUBLISHED", "in_stock", 10),
    )
    assert first[1] != hidden[1]
    assert hidden[1] != third[1]
    assert first[1] == third[1]


def test_commercial_hash_stock_change_still_detected_for_published():
    """A real stock change on a PUBLISHED product still changes the hash
    (existing supplier-stock logic is not broken)."""
    pub10, pub25 = (
        _listing_hashes("PUBLISHED", "in_stock", 10),
        _listing_hashes("PUBLISHED", "in_stock", 25),
    )
    assert pub10[1] != pub25[1]