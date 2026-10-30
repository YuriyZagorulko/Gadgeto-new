"""Unit tests for supplier purchase cost normalization (Stage 7.2)."""

from decimal import Decimal

import pytest

from app.imports import supplier_purchase_cost as spc


@pytest.fixture
def rate_44_3(monkeypatch):
    monkeypatch.setattr(spc, "get_usd_rate", lambda: 44.3)
    monkeypatch.setattr(spc, "get_usd_rate_decimal", lambda: Decimal("44.3"))


def test_usd_feed_price_no_conversion(rate_44_3):
    draft = spc.draft_from_usd_feed_price("10.50")
    assert draft.purchase_cost_usd == Decimal("10.5000")
    assert draft.source_purchase_currency == "USD"
    assert draft.purchase_usd_rate is None
    assert draft.purchase_cost_status == spc.PURCHASE_STATUS_CONFIRMED


def test_uah_converts_with_gadgeto_rate(rate_44_3):
    draft = spc.draft_from_uah_feed_price(443)
    assert draft.source_purchase_amount == Decimal("443.00")
    assert draft.source_purchase_currency == "UAH"
    assert draft.purchase_usd_rate == Decimal("44.3")
    assert draft.purchase_cost_usd == Decimal("10.0000")


def test_uah_rate_direction_is_uah_per_usd(rate_44_3):
    """Higher UAH price → higher USD cost at fixed rate."""
    low = spc.draft_from_uah_feed_price(100)
    high = spc.draft_from_uah_feed_price(200)
    assert float(high.purchase_cost_usd) == pytest.approx(
        float(low.purchase_cost_usd) * 2, rel=1e-3
    )


def test_missing_rate_unconfirmed(monkeypatch):
    monkeypatch.setattr(spc, "get_usd_rate_decimal", lambda: Decimal("0"))
    draft = spc.draft_from_uah_feed_price(100)
    assert draft.purchase_cost_usd is None
    assert draft.purchase_cost_status == spc.PURCHASE_STATUS_UNCONFIRMED
    assert draft.purchase_cost_unconfirmed_reason == "missing_usd_rate"
    assert draft.source_purchase_amount == Decimal("100.00")


def test_invalid_price_unconfirmed(rate_44_3):
    draft = spc.draft_from_uah_feed_price(0)
    assert draft.purchase_cost_usd is None
    assert draft.purchase_cost_unconfirmed_reason == "invalid_source_price"


def test_should_not_write_duplicate_history(rate_44_3):
    draft = spc.draft_from_uah_feed_price(443)
    old = {
        "source_purchase_amount": draft.source_purchase_amount,
        "source_purchase_currency": "UAH",
        "purchase_cost_usd": draft.purchase_cost_usd,
        "purchase_usd_rate": draft.purchase_usd_rate,
        "purchase_cost_status": draft.purchase_cost_status,
    }
    assert spc.should_write_history(old, draft) is False


def test_fx_rate_change_writes_history(rate_44_3):
    draft_a = spc.draft_from_uah_feed_price(443)
    old = {
        "source_purchase_amount": draft_a.source_purchase_amount,
        "source_purchase_currency": "UAH",
        "purchase_cost_usd": Decimal("9.0000"),
        "purchase_usd_rate": Decimal("40.0"),
        "purchase_cost_status": spc.PURCHASE_STATUS_CONFIRMED,
    }
    assert spc.should_write_history(old, draft_a) is True
    assert spc.infer_change_reason(old, draft_a) == "fx_rate"


def test_source_price_change_reason(rate_44_3):
    old = {
        "source_purchase_amount": Decimal("400.00"),
        "source_purchase_currency": "UAH",
        "purchase_cost_usd": Decimal("9.0271"),
        "purchase_usd_rate": Decimal("44.3"),
        "purchase_cost_status": spc.PURCHASE_STATUS_CONFIRMED,
    }
    draft = spc.draft_from_uah_feed_price(443)
    assert spc.infer_change_reason(old, draft) == "source_price"


def test_cleanup_without_archive(tmp_path, monkeypatch):
    from app.core.config import settings
    from app.imports import importer_service as svc

    monkeypatch.setattr(settings, "SUPPLIER_FEEDS_DIR", str(tmp_path))
    feed = tmp_path / "royaltoys" / "royaltoys_1.xml"
    feed.parent.mkdir(parents=True)
    feed.write_text("<yml_catalog/>", encoding="utf-8")
    assert not (tmp_path / "archive").exists()
    svc._cleanup_supplier_temp_files("royaltoys", job_id=1)
    assert not feed.exists()
    assert not (tmp_path / "archive").exists()
