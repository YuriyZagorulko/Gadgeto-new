"""Supplier-data rejections must not fail the whole import.

THE BUG
-------
ERC publishes some items with a selling price of 0. ``_normalize_item``
correctly refused to import them, but recorded the refusal as a HARD error::

    price <= 0 -> stats.failed += 1 -> stats.errors -> has_errors -> FAILED

That failed the entire 108-minute job in which 36 002 products were already
committed and the content pass finished with 0 errors - solely because of 747
supplier records (jobs #170 and #171, byte-identical SKU sets).

UNCHANGED: ``price <= 0`` still means the item is NOT imported and no price is
ever substituted (RRP_UAH stays diagnostic only).
CHANGED: that rejection is a supplier-data SKIP (``skipped_unpriced`` /
``data_errors``).
UNCHANGED: importer/infrastructure failures still produce FAILED.

DB-free.
"""
from types import SimpleNamespace

import pytest

from app.imports import erc as erc_module
from app.imports.import_stats import (
    COMPLETED, COMPLETED_WITH_WARNINGS, FAILED, ImportStats,
)


@pytest.fixture
def importer(monkeypatch):
    imp = erc_module.ERCImporter.__new__(erc_module.ERCImporter)
    imp.stats = ImportStats()
    imp._seen_skus = set()
    imp._vendors = {"1010": "MikroTiK"}
    imp._categories = []
    imp._cached_feed = None
    imp.client = SimpleNamespace(base_url="https://erc.test")
    imp.resolver = SimpleNamespace(
        resolve_category=lambda external_id: "Мережеве обладнання активне")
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
        "code": "SKU-1", "gname": "Товар", "vendorId": "1010", "vendor": "MikroTiK",
        "categoryId": "102", "subCategoryId": "102.09.09.01",
        "subcategory": "s", "category": "c",
        "sprice": 16, "RRP_UAH": 964.0, "promoRIC": 0.0,
        "vat": 20.0, "stock": True, "whs": [{"id": "100", "q": "1"}],
    }
    item.update(over)
    return item


def _run_items(imp, items):
    """Drive the same normalisation loop the importer uses.

    ``_normalize_item`` already increments ``stats.processed`` itself for every
    accepted item, so this harness must not add its own increment.
    """
    imp.stats.total = len(items)
    imp.stats.feed_count = len(items)
    for item in items:
        try:
            product = imp._normalize_item(item)
        except Exception as exc:                      # noqa: BLE001
            imp.stats.failed += 1
            imp.stats.errors.append({"stage": "normalize", "error": str(exc)})
            continue
        if product is not None:
            imp._seen_skus.add(product.supplier_sku)
    return imp.stats


class _Runner:
    """Minimal stand-in for ImportRunner during merge_runner_stats."""

    def __init__(self, **kw):
        self.created = 0
        self.updated = 0
        self.skipped = 0
        self.failed = 0
        self.errors = []
        self.warnings = []
        for k, v in kw.items():
            setattr(self, k, v)


# ── Test 1: unpriced item is a skip, not a hard error ───────────────────────

def test_zero_price_item_is_skipped_not_failed(importer):
    stats = _run_items(importer, [_item(code="P1", sprice=0, RRP_UAH=0)])
    assert stats.failed == 0, "a supplier zero-price item must not be a hard failure"
    assert stats.errors == [], stats.errors
    assert stats.skipped == 1
    assert stats.skipped_unpriced == 1
    assert len(stats.data_errors) == 1
    assert stats.data_errors[0]["sku"] == "P1"


def test_zero_price_item_keeps_full_diagnostics(importer):
    stats = _run_items(importer, [_item(code="P1", sprice=0, RRP_UAH=0,
                                        vendor="Keychron", vendorId="1371")])
    entry = stats.data_errors[0]
    assert entry["reason"] == "Missing or invalid ERC price"
    ctx = entry["price_context"]
    assert ctx["sprice"] == 0
    assert ctx["RRP_UAH"] == 0
    assert ctx["vendor"] == "Keychron"
    assert ctx["vendorId"] == "1371"
    assert ctx["price_source"] == "sprice"


def test_import_does_not_fail_only_because_of_unpriced_items(importer):
    stats = _run_items(importer, [
        _item(code="OK1", sprice=16), _item(code="OK2", sprice=20),
        _item(code="P1", sprice=0, RRP_UAH=0),
    ])
    stats.updated = 2
    assert stats.processed == 2 and stats.skipped_unpriced == 1
    assert stats.status == COMPLETED_WITH_WARNINGS
    assert stats.status != FAILED


def test_summary_reports_an_aggregate_unpriced_warning(importer):
    stats = _run_items(importer, [_item(code=f"P{i}", sprice=0) for i in range(747)])
    summary = stats.to_summary_dict()
    assert summary["skipped_unpriced"] == 747
    assert summary["failed"] == 0
    assert summary["has_errors"] is False
    assert summary["has_data_skips"] is True
    assert len(summary["data_errors"]) == 747
    lines = [w for w in summary["warnings"] if "без ціни" in w]
    assert len(lines) == 1 and "747" in lines[0]


# ── Test 2: RRP_UAH must never become the price ─────────────────────────────

def test_rrp_is_never_used_as_a_price_fallback(importer):
    stats = _run_items(importer, [_item(code="P1", sprice=0, RRP_UAH=5000)])
    assert stats.processed == 0
    assert stats.skipped_unpriced == 1
    entry = stats.data_errors[0]
    assert entry["price_context"]["RRP_UAH"] == 5000
    assert entry["price_context"]["price_source"] == "sprice"
    # nothing imported, so no price could have been fabricated from RRP
    assert stats.failed == 0 and stats.errors == []


def test_rrp_gt_zero_items_are_classified_identically(importer):
    """The 9 RRP>0 records take exactly the same path as the 738 RRP=0 ones."""
    stats = _run_items(importer, [
        _item(code="A", sprice=0, RRP_UAH=7040),      # an RRP>0 record
        _item(code="B", sprice=0, RRP_UAH=0),         # an RRP=0 record
    ])
    assert stats.skipped_unpriced == 2
    assert stats.failed == 0
    assert stats.errors == []
    a, b = stats.data_errors
    assert (a["sku"], b["sku"]) == ("A", "B")
    assert a["reason"] == b["reason"] == "Missing or invalid ERC price"
    assert a["price_context"]["RRP_UAH"] == 7040
    assert b["price_context"]["RRP_UAH"] == 0


# ── Test 3: mixed import -> COMPLETED_WITH_WARNINGS ─────────────────────────

def test_mixed_import_100_valid_plus_10_unpriced(importer):
    items = [_item(code=f"V{i}", sprice=16) for i in range(100)]
    items += [_item(code=f"P{i}", sprice=0, RRP_UAH=0) for i in range(10)]
    stats = _run_items(importer, items)
    stats.updated = 100
    assert stats.processed == 100
    assert stats.skipped_unpriced == 10
    assert stats.failed == 0
    assert stats.status == COMPLETED_WITH_WARNINGS
    assert stats.status != FAILED
    summary = stats.merge_runner_stats(_Runner(created=0, updated=100))
    assert summary["status"] == COMPLETED_WITH_WARNINGS
    assert summary["skipped"] == 10


def test_counts_still_add_up_to_total(importer):
    items = [_item(code=f"V{i}", sprice=16) for i in range(100)]
    items += [_item(code=f"P{i}", sprice=0) for i in range(10)]
    items += [_item(code=f"U{i}", subCategoryId="999.999.999.999") for i in range(5)]
    stats = _run_items(importer, items)
    assert stats.processed + stats.skipped + stats.failed == stats.total


# ── Test 4: a database/system error still FAILS ────────────────────────────

def test_system_error_alongside_unpriced_items_is_failed(importer):
    items = [_item(code=f"V{i}", sprice=16) for i in range(100)]
    items += [_item(code=f"P{i}", sprice=0) for i in range(10)]
    stats = _run_items(importer, items)
    stats.updated = 100
    assert stats.status == COMPLETED_WITH_WARNINGS
    # now a PostgreSQL/persistence error arrives
    stats.failed += 1
    stats.errors.append({"error": "duplicate key value violates unique constraint"})
    assert stats.status == FAILED


def test_postgres_exception_makes_the_job_failed():
    stats = ImportStats(total=10, feed_count=10, processed=10, updated=10)
    for i in range(3):
        stats.record_data_skip(f"P{i}", "Missing or invalid ERC price")
    assert stats.status == COMPLETED_WITH_WARNINGS
    stats.errors.append({"error": "psycopg2.errors.UniqueViolation: duplicate key"})
    assert stats.status == FAILED


# ── Test 5: API / network failure still FAILS ──────────────────────────────

def test_api_network_exception_makes_the_job_failed():
    stats = ImportStats(total=5, feed_count=5, processed=5, updated=5)
    stats.record_data_skip("P1", "Missing or invalid ERC price")
    assert stats.status == COMPLETED_WITH_WARNINGS
    stats.errors.append({"stage": "dictionary",
                         "error": "Connection timed out to api.erc.ua"})
    assert stats.status == FAILED


def test_nothing_persisted_is_still_failed():
    """A feed that produced zero persisted rows is a genuine failure."""
    stats = ImportStats(total=10, feed_count=10)
    for i in range(10):
        stats.record_data_skip(f"P{i}", "Missing or invalid ERC price")
    assert stats.created == 0 and stats.updated == 0
    assert stats.status == FAILED


# ── Test 6: parser exception still FAILS ───────────────────────────────────

def test_parser_exception_makes_the_job_failed(importer):
    """An unexpected exception in normalisation is a system failure."""

    def _boom(item):
        raise ValueError("unexpected parser failure")

    importer.stats.total = 3
    importer.stats.feed_count = 3
    importer._normalize_item = _boom
    stats = _run_items(importer, [_item(code=f"V{i}") for i in range(3)])
    stats.updated = 3
    assert stats.failed == 3
    assert stats.status == FAILED


def test_non_dict_item_still_fails_the_job(importer):
    stats = _run_items(importer, [_item(code="V1"), "not-an-object"])
    stats.updated = 1
    assert stats.failed == 1
    assert stats.status == FAILED


# ── Test 7: currency contract untouched ────────────────────────────────────

def test_valid_priced_item_is_still_imported(importer):
    stats = _run_items(importer, [_item(code="OK", sprice=16, RRP_UAH=964)])
    assert stats.processed == 1
    assert stats.skipped_unpriced == 0
    assert stats.failed == 0
    assert stats.data_errors == []


def test_clean_import_is_plain_completed(importer):
    stats = _run_items(importer, [_item(code=f"V{i}", sprice=16) for i in range(10)])
    stats.updated = 10
    assert stats.status == COMPLETED


# ── Test 8: status mapping / merge behaviour ────────────────────────────────

def test_completed_with_warnings_maps_to_succeeded_in_db():
    """The DB enum has no COMPLETED_WITH_WARNINGS; it persists as SUCCEEDED."""
    stats = ImportStats(total=36962, feed_count=36962, processed=36002)
    stats.record_data_skip("0.600.8B6.101", "Missing or invalid ERC price")
    summary = stats.merge_runner_stats(
        _Runner(created=0, updated=36002, skipped=213))
    assert summary["status"] == COMPLETED_WITH_WARNINGS
    db_status = "FAILED" if summary["status"] == FAILED else "SUCCEEDED"
    assert db_status == "SUCCEEDED"


def test_merge_runner_stats_preserves_data_errors():
    stats = ImportStats(total=3, feed_count=3, processed=3)
    for i in range(2):
        stats.record_data_skip(f"P{i}", "Missing or invalid ERC price")
    summary = stats.merge_runner_stats(_Runner(created=0, updated=3))
    assert len(summary["data_errors"]) == 2
    assert summary["status"] == COMPLETED_WITH_WARNINGS
    # runner-level failures still dominate
    summary2 = stats.merge_runner_stats(_Runner(created=0, updated=3, failed=1))
    assert summary2["status"] == FAILED


def test_data_skip_does_not_touch_hard_error_fields():
    stats = ImportStats()
    stats.record_data_skip("P1", "Missing or invalid ERC price",
                           price_context={"sprice": 0})
    assert stats.failed == 0
    assert stats.errors == []
    assert stats.has_errors is False
    assert stats.has_data_skips is True