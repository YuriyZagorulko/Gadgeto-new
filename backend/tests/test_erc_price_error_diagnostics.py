"""A rejected ERC price error must carry the raw price fields.

Job #170 finished FAILED with 747 "Missing or invalid ERC price" errors, and
NONE of their raw payload survived: a rejected item returns ``None`` from
``_normalize_item`` before it ever reaches ``supplier_products``, so ``sprice``,
``RRP_UAH``, ``vendorId`` and friends were unrecoverable.  These tests pin the
diagnostic context added at that rejection site.

Deliberately NOT changed by this file:
  * the rejection rule (``price <= 0`` still rejects);
  * the currency contract;
  * ``RRP_UAH`` is NOT used as a fallback for an invalid ``sprice``;
  * the status policy (``any error => FAILED``).

DB-free: ``calculate_price`` is stubbed exactly like the existing ERC suite.
"""
import json
from types import SimpleNamespace

import pytest

from app.imports import erc as erc_module


@pytest.fixture
def importer(monkeypatch):
    imp = erc_module.ERCImporter.__new__(erc_module.ERCImporter)
    imp.stats = erc_module.ImportStats()
    imp._seen_skus = set()
    imp._vendors = {"1010": "MikroTiK"}
    imp._categories = []
    imp._cached_feed = None
    imp.client = SimpleNamespace(base_url="https://erc.test")
    imp.resolver = SimpleNamespace(resolve_category=lambda external_id: "Мережеве обладнання активне")
    imp._foreign_rate_cached = 44.78
    monkeypatch.setattr(erc_module, "get_usd_rate", lambda: 44.78)
    monkeypatch.setattr(erc_module, "calculate_price",
                        lambda price_uah=None, **k: int(round(price_uah * 100)))
    monkeypatch.setattr(erc_module, "find_markup_multiplier", lambda **k: 1.3)
    monkeypatch.setattr(erc_module, "calculate_old_price",
                        lambda source_old_price_uah=None, markup=None: (
                            int(round(source_old_price_uah * (markup or 1) * 100))
                            if source_old_price_uah else None))
    return imp


def _item(**over):
    item = {
        "code": "BAD", "gname": "Товар", "vendorId": "1010", "vendor": "MikroTiK",
        "categoryId": "102", "subCategoryId": "102.09.09.01",
        "subcategory": "s", "category": "c",
        "sprice": 0, "RRP_UAH": 964.0, "promoRIC": 0.0,
        "vat": 20.0, "stock": True, "quantityinbox": 1,
        "whs": [{"id": "100", "q": "40"}],
    }
    item.update(over)
    return item


def _reject(imp, item):
    """Reject one item and return the error record it produced.

    Uses the LAST error so a single importer can be reused across several
    assertions without the cumulative counter breaking the helper.
    """
    before = len(imp.stats.data_errors)
    assert imp._normalize_item(item) is None
    assert len(imp.stats.data_errors) == before + 1
    assert imp.stats.skipped_unpriced == before + 1
    # A supplier zero-price item is NOT an importer failure.
    assert imp.stats.failed == 0
    assert imp.stats.errors == []
    return imp.stats.data_errors[-1]


# ── rejection rule unchanged ────────────────────────────────────────────────

def test_rejection_rule_is_unchanged(importer):
    err = _reject(importer, _item(sprice=0))
    assert err["sku"] == "BAD"
    assert err["reason"] == "Missing or invalid ERC price"


def test_valid_price_still_passes_and_records_no_error(importer):
    product = importer._normalize_item(_item(code="OK", sprice=16))
    assert product is not None
    assert importer.stats.failed == 0
    assert importer.stats.errors == []
    assert importer.stats.skipped_unpriced == 0
    assert importer.stats.data_errors == []


def test_rrp_is_never_used_as_a_price_fallback(importer):
    """sprice=0 with a healthy RRP_UAH must still be rejected."""
    err = _reject(importer, _item(sprice=0, RRP_UAH=800.0))
    assert err["price_context"]["RRP_UAH"] == 800.0
    assert err["price_context"]["sprice"] == 0


# ── the raw distinction that _number() erases ───────────────────────────────

@pytest.mark.parametrize("sprice,label", [
    ("__ABSENT__", "missing key"),
    (None, "explicit null"),
    ("", "empty string"),
    ("   ", "whitespace"),
    ("N/A", "non-numeric string"),
    (0, "zero"),
    (0.0, "zero float"),
    ("0,00", "zero with comma decimals"),
    (-5, "negative"),
])
def test_each_failure_mode_stays_distinguishable(importer, sprice, label):
    item = _item()
    if sprice == "__ABSENT__":
        item.pop("sprice")
    else:
        item["sprice"] = sprice
    ctx = _reject(importer, item)["price_context"]
    if label == "missing key":
        assert "sprice" not in ctx, "absent key must stay absent"
    else:
        assert "sprice" in ctx and ctx["sprice"] == sprice, label


def test_price_source_reports_the_resolved_key(importer):
    """``_get`` prefers an EXACT key, so a present-but-null ``sprice`` still wins."""
    ctx = _reject(importer, _item(sprice=None))["price_context"]
    assert ctx["price_source"] == "sprice"

    item = _item()
    item.pop("sprice")
    item["price"] = 0
    ctx = _reject(importer, dict(item, code="B2"))["price_context"]
    assert ctx["price_source"] == "price"

    item2 = _item()
    item2.pop("sprice")
    item2["Price"] = 0
    ctx = _reject(importer, dict(item2, code="B3"))["price_context"]
    assert ctx["price_source"] == "Price"

    item3 = _item(code="B4", RRP_UAH=10)
    item3.pop("sprice")
    ctx = _reject(importer, item3)["price_context"]
    assert ctx["price_source"] is None


def test_context_uses_the_actual_feed_key_casing(importer):
    """ERC publishes ``promoRIC``; the context must carry the real key."""
    ctx = _reject(importer, _item())["price_context"]
    assert ctx["promoRIC"] == 0.0          # lowercase r, as the feed sends it
    assert "PromoRIC" not in ctx


def test_context_carries_the_expected_fields(importer):
    ctx = _reject(importer, _item())["price_context"]
    for field in ("sprice", "RRP_UAH", "promoRIC", "vendorId", "vendor"):
        assert field in ctx
    assert ctx["vendorId"] == "1010"
    assert ctx["vendor"] == "MikroTiK"


def test_context_excludes_bulk_fields(importer):
    """The whole raw item must never be copied into stats_json.errors."""
    item = _item(description="x" * 5000, pic="http://x/y.jpg",
                 groups=[{"items": [{"id": "1", "values": []}]}], whs=[{"id": 1}])
    ctx = _reject(importer, item)["price_context"]
    assert set(ctx) <= {"sprice", "price", "Price", "RRP_UAH", "promoRIC",
                        "PromoRIC", "vendorId", "vendor", "price_source"}
    assert len(json.dumps(ctx)) < 400


def test_context_is_json_serialisable_for_any_value_type(importer):
    class Weird:
        def __repr__(self):
            return "<weird>"
    ctx = _reject(importer, _item(sprice=0, vendor=Weird()))["price_context"]
    assert json.loads(json.dumps(ctx))["vendor"] == "<weird>"


def test_get_helper_behaviour_is_unchanged():
    """_get was refactored to share _get_with_source; behaviour must match."""
    item = {"a": 1, "B": 2, "c": 3}
    assert erc_module._get(item, "a") == 1
    assert erc_module._get(item, "b") == 2           # case-insensitive
    assert erc_module._get(item, "zz") is None
    assert erc_module._get(item, "zz", default="d") == "d"
    # an EXACT key wins before any case-insensitive lookup
    assert erc_module._get({"K": "exact", "k": "other"}, "K") == "exact"
    # last-wins on duplicate lowercase keys when NO exact match exists
    assert erc_module._get({"Foo": "first", "foo": "last"}, "FOO") == "last"
    assert erc_module._get_with_source({"Foo": 1}, "foo") == (1, "Foo")
