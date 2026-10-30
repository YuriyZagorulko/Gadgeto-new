"""Supplier purchase cost normalization (USD) for YML/XML feed imports.

Royal Toys and IT-Link expose supplier base price in UAH via ``<price>``.
That value is the same input passed to ``calculate_price`` for retail — it is
**not** full landed cost and may not include all taxes/fees (see docs).

FX: ``settings.import_usd_rate`` is **UAH per 1 USD** (see ``get_usd_rate``).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Mapping, Optional

from app.imports.pricing_service import get_usd_rate

UAH_QUANT = Decimal("0.01")
USD_QUANT = Decimal("0.0001")
RATE_QUANT = Decimal("0.000001")

PURCHASE_STATUS_CONFIRMED = "confirmed"
PURCHASE_STATUS_UNCONFIRMED = "unconfirmed"

# Semantics: ``confirmed`` = feed source price parsed and normalized to USD using
# ``import_usd_rate`` at import time. It does NOT assert VAT, delivery, landed
# cost, or ad profitability. Analytics must not treat this as full COGS.

FEED_SOURCE_TAG = "feed_price_uah"


@dataclass(frozen=True)
class SupplierPurchaseCostDraft:
    source_purchase_amount: Optional[Decimal]
    source_purchase_currency: Optional[str]
    purchase_cost_usd: Optional[Decimal]
    purchase_usd_rate: Optional[Decimal]
    purchase_cost_status: str
    purchase_cost_source: str
    purchase_cost_unconfirmed_reason: Optional[str] = None


def get_usd_rate_decimal() -> Decimal:
    """Return configured UAH-per-USD rate as Decimal."""
    return Decimal(str(get_usd_rate())).quantize(RATE_QUANT, ROUND_HALF_UP)


def _decimal_from_feed(value: float | str | int) -> Optional[Decimal]:
    try:
        if isinstance(value, str):
            text = value.strip().replace(",", ".")
        else:
            text = str(value)
        d = Decimal(text)
        return d.quantize(UAH_QUANT, ROUND_HALF_UP)
    except (InvalidOperation, ValueError, TypeError):
        return None


def draft_from_uah_feed_price(price_uah: float | str) -> SupplierPurchaseCostDraft:
    """Build purchase draft from YML ``<price>`` (UAH)."""
    amount = _decimal_from_feed(price_uah)
    if amount is None or amount <= 0:
        return SupplierPurchaseCostDraft(
            source_purchase_amount=None,
            source_purchase_currency="UAH",
            purchase_cost_usd=None,
            purchase_usd_rate=None,
            purchase_cost_status=PURCHASE_STATUS_UNCONFIRMED,
            purchase_cost_source=FEED_SOURCE_TAG,
            purchase_cost_unconfirmed_reason="invalid_source_price",
        )

    try:
        rate = get_usd_rate_decimal()
    except Exception:
        rate = None

    if rate is None or rate <= 0:
        return SupplierPurchaseCostDraft(
            source_purchase_amount=amount,
            source_purchase_currency="UAH",
            purchase_cost_usd=None,
            purchase_usd_rate=None,
            purchase_cost_status=PURCHASE_STATUS_UNCONFIRMED,
            purchase_cost_source=FEED_SOURCE_TAG,
            purchase_cost_unconfirmed_reason="missing_usd_rate",
        )

    usd = (amount / rate).quantize(USD_QUANT, ROUND_HALF_UP)
    return SupplierPurchaseCostDraft(
        source_purchase_amount=amount,
        source_purchase_currency="UAH",
        purchase_cost_usd=usd,
        purchase_usd_rate=rate,
        purchase_cost_status=PURCHASE_STATUS_CONFIRMED,
        purchase_cost_source=FEED_SOURCE_TAG,
    )


def draft_from_usd_feed_price(price_usd: float | str) -> SupplierPurchaseCostDraft:
    amount = _decimal_from_feed(price_usd)
    if amount is None or amount <= 0:
        return SupplierPurchaseCostDraft(
            source_purchase_amount=None,
            source_purchase_currency="USD",
            purchase_cost_usd=None,
            purchase_usd_rate=None,
            purchase_cost_status=PURCHASE_STATUS_UNCONFIRMED,
            purchase_cost_source="feed_price_usd",
            purchase_cost_unconfirmed_reason="invalid_source_price",
        )
    usd = amount.quantize(USD_QUANT, ROUND_HALF_UP)
    return SupplierPurchaseCostDraft(
        source_purchase_amount=usd,
        source_purchase_currency="USD",
        purchase_cost_usd=usd,
        purchase_usd_rate=None,
        purchase_cost_status=PURCHASE_STATUS_CONFIRMED,
        purchase_cost_source="feed_price_usd",
    )


def _norm_db_decimal(val: Any) -> Optional[Decimal]:
    if val is None:
        return None
    if isinstance(val, Decimal):
        return val
    try:
        return Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _state_tuple(row: Mapping[str, Any]) -> tuple:
    return (
        _norm_db_decimal(row.get("source_purchase_amount")),
        (row.get("source_purchase_currency") or "").upper() or None,
        _norm_db_decimal(row.get("purchase_cost_usd")),
        _norm_db_decimal(row.get("purchase_usd_rate")),
        row.get("purchase_cost_status"),
    )


def _draft_tuple(draft: SupplierPurchaseCostDraft) -> tuple:
    return (
        draft.source_purchase_amount,
        (draft.source_purchase_currency or "").upper() or None,
        draft.purchase_cost_usd,
        draft.purchase_usd_rate,
        draft.purchase_cost_status,
    )


def infer_change_reason(
    old: Optional[Mapping[str, Any]],
    draft: SupplierPurchaseCostDraft,
) -> str:
    if old is None or old.get("purchase_cost_status") is None:
        return "initial"
    old_src = _norm_db_decimal(old.get("source_purchase_amount"))
    old_cur = (old.get("source_purchase_currency") or "").upper() or None
    if (
        draft.source_purchase_amount != old_src
        or (draft.source_purchase_currency or "").upper() != old_cur
    ):
        return "source_price"
    if (
        _norm_db_decimal(old.get("purchase_cost_usd")) != draft.purchase_cost_usd
        or _norm_db_decimal(old.get("purchase_usd_rate")) != draft.purchase_usd_rate
    ):
        return "fx_rate"
    return "unchanged"


def purchase_cost_payload(draft: SupplierPurchaseCostDraft) -> dict[str, Any]:
    """Column values for supplier_products UPDATE."""
    from datetime import datetime, timezone

    return {
        "purchase_cost_usd": draft.purchase_cost_usd,
        "source_purchase_amount": draft.source_purchase_amount,
        "source_purchase_currency": draft.source_purchase_currency,
        "purchase_usd_rate": draft.purchase_usd_rate,
        "purchase_cost_recorded_at": datetime.now(timezone.utc),
        "purchase_cost_status": draft.purchase_cost_status,
        "purchase_cost_source": draft.purchase_cost_source,
        "purchase_cost_unconfirmed_reason": draft.purchase_cost_unconfirmed_reason,
    }


def should_write_history(
    old: Optional[Mapping[str, Any]],
    draft: SupplierPurchaseCostDraft,
) -> bool:
    if old is None:
        return True
    if _state_tuple(old) == _draft_tuple(draft):
        return False
    return True
