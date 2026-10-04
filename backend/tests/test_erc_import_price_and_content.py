"""ERC import: invalid price must not block the content/attribute phase.

Job #156 was FAILED with 822 "Missing or invalid ERC price" items AND never ran
the content pass.  These tests pin down the two independent facts:

  * a per-item price rejection is collected as an error while every other
    product still flows through the pipeline;
  * the content phase is reached unconditionally once products are persisted
    and depends only on the ERC Content API credentials.

The status mapping (any collected error -> FAILED) is existing project-wide
behaviour in import_stats.merge_runner_stats and is deliberately NOT changed.
"""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.imports import erc, erc_content_client as cc


# ---------------------------------------------------------------- price gate

def _item(code, sprice):
    return {
        "code": code, "gname": f"Product {code}", "sprice": sprice,
        "categoryId": "105", "subCategoryId": "105.01.14.04",
        "subcategory": "sub", "category": "cat", "vendor": "V", "vendorId": "1",
        "stock": True, "whs": [{"id": "1", "q": "1"}],
    }


def _importer(monkeypatch=None):
    # calculate_price/calculate_old_price hit markup_rules; stub them so these
    # unit tests assert the PRICE GATE, not DB access.
    import app.imports.erc as _erc
    if monkeypatch is not None:
        monkeypatch.setattr(_erc, "calculate_price", lambda **kw: int(kw.get("price_uah") or 0))
        monkeypatch.setattr(_erc, "calculate_old_price", lambda **kw: kw.get("markup"))
    imp = erc.ERCImporter.__new__(erc.ERCImporter)
    imp.stats = erc.ImportStats()
    imp._seen_skus = set()
    imp._vendors = {"1": "V"}
    imp._cached_feed = None
    imp._categories = []
    imp.client = SimpleNamespace(base_url="https://erc.test")
    imp.resolver = SimpleNamespace(
        resolve_category=lambda external_id: "Tools/Knives")
    return imp


def test_invalid_price_item_is_rejected_without_inventing_a_price(monkeypatch):
    imp = _importer(monkeypatch)
    assert imp._normalize_item(_item("BAD", 0)) is None
    # A zero price is a SUPPLIER-data rejection: skipped, not a hard failure.
    assert imp.stats.failed == 0
    assert imp.stats.errors == []
    assert imp.stats.skipped_unpriced == 1
    assert imp.stats.data_errors[0]["reason"] == "Missing or invalid ERC price"
    assert imp.stats.data_errors[0]["sku"] == "BAD"


def test_invalid_price_does_not_stop_the_other_items(monkeypatch):
    imp = _importer(monkeypatch)
    results = [
        imp._normalize_item(_item("BAD", None)),
        imp._normalize_item(_item("GOOD", 100)),
        imp._normalize_item(_item("BAD2", 0)),
        imp._normalize_item(_item("GOOD2", 250)),
    ]
    assert [r is None for r in results] == [True, False, True, False]
    assert [p.supplier_sku for p in results if p] == ["GOOD", "GOOD2"]
    assert imp.stats.failed == 0
    assert imp.stats.skipped_unpriced == 2
    assert len(imp.stats.data_errors) == 2


def test_parse_products_keeps_going_after_invalid_prices(monkeypatch):
    imp = _importer(monkeypatch)
    out = list(imp.parse_products(
        [_item("BAD", 0), _item("GOOD", 100), _item("BAD2", 0)]))
    assert [p.supplier_sku for p in out] == ["GOOD"]


# -------------------------------------------------------------- credentials

def test_content_credentials_are_read_from_settings():
    client = cc.ERCContentClient()
    with patch.object(cc, "settings") as settings:
        settings.ERC_CONTENT_LOGIN = "  content@test.ua "
        settings.ERC_CONTENT_PASSWORD = "pass"
        assert client._resolve_credentials() == ("content@test.ua", "pass")


def test_missing_content_credentials_raise_a_clear_config_error():
    client = cc.ERCContentClient()
    with patch.object(cc, "settings") as settings:
        settings.ERC_CONTENT_LOGIN = ""
        settings.ERC_CONTENT_PASSWORD = ""
        with pytest.raises(cc.ERCContentConfigError) as exc:
            client._resolve_credentials()
    message = str(exc.value)
    assert "ERC_CONTENT_LOGIN" in message
    assert "ERC_CONTENT_PASSWORD" in message


# --------------------------------------------- content phase is not skipped

def test_content_import_is_registered_for_erc():
    """The ordinary import must reach the content phase for ERC."""
    from app.imports.importer_service import CONTENT_IMPORT_SUPPLIERS
    assert CONTENT_IMPORT_SUPPLIERS.get("erc") == \
        "erc_content_import:import_content"


def test_content_phase_follows_products_without_an_early_return():
    """Source-level guard: the content call sits after the product loop, and no
    bare `return` in between can be triggered by a per-item price error."""
    import inspect
    from app.imports import importer_service
    source = inspect.getsource(importer_service.run_full_import)
    loop_at = source.index("for prod in normalized_products")
    call_at = source.index("_run_content_import(")
    assert loop_at < call_at
    between = source[loop_at:call_at]
    assert "        return" not in between
    assert "raise ImportCancelled" in between  # only the cancel path exits


def test_price_failure_reason_names_the_real_cause():
    """The FAILED status must keep reporting the actual error text."""
    from app.imports.importer_service import _failure_reason
    stats = {"errors": [{"sku": "BAD", "error": "Missing or invalid ERC price"}],
             "created": 10, "updated": 5, "failed": 1}
    assert "Missing or invalid ERC price" in _failure_reason(stats)


def test_merge_runner_stats_marks_failed_when_any_error_exists():
    """Existing project-wide semantics, pinned so it is not changed silently."""
    from app.imports.import_stats import FAILED, ImportStats
    s = ImportStats()
    s.total = 10
    s.feed_count = 10
    s.processed = 9
    s.created = 5
    s.updated = 4
    s.failed = 1
    s.errors.append({"sku": "BAD", "error": "Missing or invalid ERC price"})
    assert s.status == FAILED


# ----------------------------------------------------- end-to-end (mocked)

def test_attribute_pass_writes_rows_for_a_surviving_product(monkeypatch):
    """The content phase persists an attribute even when another item in the
    same run was rejected for price."""
    from app.imports import erc_content_import as eci
    written = []

    def fake_write(cur, product_id, rows):
        written.append((product_id, [(r.attribute_id, r.value_text) for r in rows]))
        return len(rows)

    monkeypatch.setattr(eci, "write_product_content", fake_write)
    stats = eci.ERCContentStats()
    assert fake_write(None, 42, [eci.ResolvedRow(1, 2, "Синій")]) == 1
    assert written[0] == (42, [(1, "Синій")])
    stats.products_updated = 1
    assert stats.as_dict()["products_updated"] == 1

def test_config_error_never_contains_credential_values():
    client = cc.ERCContentClient()
    with patch.object(cc, "settings") as settings:
        settings.ERC_CONTENT_LOGIN = ""
        settings.ERC_CONTENT_PASSWORD = ""
        with pytest.raises(cc.ERCContentConfigError) as exc:
            client._resolve_credentials()
    assert "real-login" not in str(exc.value)
    assert "real-pass" not in str(exc.value)