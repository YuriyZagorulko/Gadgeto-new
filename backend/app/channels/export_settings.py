"""Channel export settings — pricing and stock rules (Phase 6.3).

Single source of truth for:
  * loading per-channel export settings from `channel_settings`
  * computing the authoritative export price (markup + rounding)
  * deciding whether a product passes the stock rules
  * Rozetka/Prom.ua pricing: category rule → commission, fallback → markup

The SAME functions are used by:
  * POST /export/channels/{code}/export/preview
  * POST /export/channels/{code}/export        (real background run)

The frontend never computes authoritative prices.

Rozetka pricing model:
  - `products.price` already contains the business markup from import.
  - For Rozetka export we must NOT apply an additional global business markup.
  - Instead: if a Rozetka category pricing rule exists, apply commission
    compensation only (price / (1 - commission)).
  - If no rule exists, fall back to the configured default markup (e.g. 30%).

Prom.ua pricing model — identical semantics, independent rule storage:
  - the commission rate comes from the imported Prom.ua commission file for the
    mode selected on the channel page (default «Єдина комісія»);
  - a saved rate means commission compensation only (price / (1 - commission));
  - without a rule the same default markup fallback applies.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional


# ── Defaults ─────────────────────────────────────────────────────────────────

MARKUP_TYPE_PERCENTAGE = "percentage"
MARKUP_TYPE_FIXED = "fixed"

DEFAULT_EXPORT_SETTINGS: dict = {
    "price_markup_type": MARKUP_TYPE_PERCENTAGE,  # "percentage" | "fixed"
    "price_markup_value": 0.0,
    "price_rounding": 0,                          # step (UAH); 0 = disabled
    "min_stock_for_export": 1,
    "export_out_of_stock": False,
}

#: Prom.ua fallback commission applied when a product's category has no
#: confirmed commission rule.  Unlike Rozetka, Prom.ua ALWAYS charges a
#: commission, so an unmapped category must still be grossed up — pricing it
#: with the generic (default 0 %) markup would hand over the commission to the
#: seller.  25 % is the conservative policy default agreed with the business.
PROM_DEFAULT_COMMISSION_PERCENT = 25.0

#: Rozetka fallback commission — a deliberate, CONSERVATIVE BUSINESS POLICY
#: chosen by the owner, NOT a claim that ordinary categories are charged 30 %.
#: It is derived from Rozetka's own active import (max physical-goods rate is
#: 25 %; 35 % applies only to warranty services, 30 % only to pyrotechnics) and
#: then raised by the owner to a safer ceiling.  It MUST stay independent of
#: PROM_DEFAULT_COMMISSION_PERCENT — the equal-ish numbers are coincidence.
ROZETKA_DEFAULT_COMMISSION_PERCENT = 30.0


_TRUE_VALUES = {"true", "1", "yes", "on", "так"}
_NUM_RE = re.compile(r"-?\d+(?:[.,]\d+)?")


# ── Parsing helpers ──────────────────────────────────────────────────────────

def parse_float(value, default: float = 0.0) -> float:
    """Parse a possibly-string number ('15', '15,5') keeping only the numeric
    part; returns `default` when nothing usable is found."""
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return float(value)
    m = _NUM_RE.search(str(value))
    if not m:
        return default
    try:
        return float(m.group(0).replace(",", "."))
    except ValueError:
        return default


def parse_bool(value, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    s = str(value).strip().lower()
    if s in _TRUE_VALUES:
        return True
    if s in {"false", "0", "no", "off", "ні", ""}:
        return False
    return default


def load_export_settings(cur, channel_id: int) -> dict:
    """Load export settings for a channel from channel_settings, falling back
    to documented defaults for missing keys.

    Raises ValueError on an unknown markup type so callers can surface a clear
    configuration error instead of exporting with wrong prices.
    """
    settings = dict(DEFAULT_EXPORT_SETTINGS)
    cur.execute(
        "SELECT key, value FROM channel_settings WHERE channel_id = %s",
        (channel_id,),
    )
    stored = {r["key"]: r["value"] for r in cur.fetchall()}
    if "price_markup_type" in stored and stored["price_markup_type"] not in (
            "", MARKUP_TYPE_PERCENTAGE, MARKUP_TYPE_FIXED):
        raise ValueError(
            f"Невірний тип націнки: {stored['price_markup_type']!r} "
            f"(очікується '{MARKUP_TYPE_PERCENTAGE}' або '{MARKUP_TYPE_FIXED}')")
    if "price_markup_type" in stored and stored["price_markup_type"]:
        settings["price_markup_type"] = stored["price_markup_type"]
    settings["price_markup_value"] = parse_float(stored.get("price_markup_value"), 0.0)
    settings["price_rounding"] = int(parse_float(stored.get("price_rounding"), 0.0))
    settings["min_stock_for_export"] = int(parse_float(stored.get("min_stock_for_export"), 1))
    settings["export_out_of_stock"] = parse_bool(stored.get("export_out_of_stock"))
    return settings


# ── Pricing ──────────────────────────────────────────────────────────────────

def calculate_export_price(base_price, settings: dict) -> float:
    """Compute the final export price from the internal base price.

    IMPORTANT: `base_price` is stored in minor units (kopiykas) — e.g.
    175_408 means 1_754.08 UAH.  This function converts to major units
    *before* applying markup so the Rozetka API receives a correct UAH price.

    Rules (server-side authority):
      percentage: base * (1 + value / 100)
      fixed:      base + value
    followed by optional rounding to the nearest multiple of `price_rounding`
    (ROUND_HALF_UP; 0 disables rounding).  Never negative.

    NOTE: This is the GENERIC markup calculator. For Rozetka export use
    `calculate_rozetka_export_price()` which applies category-specific
    commission rules with fallback to this markup only when no rule exists.
    """
    base = Decimal(str(parse_float(base_price))) / Decimal('100')
    markup_value = Decimal(str(settings.get("price_markup_value", 0.0)))

    if settings.get("price_markup_type") == MARKUP_TYPE_FIXED:
        price = base + markup_value
    else:
        price = base * (Decimal("1") + markup_value / Decimal("100"))

    step = int(settings.get("price_rounding") or 0)
    if step > 0:
        quantum = Decimal(step)
        price = (price / quantum).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * quantum

    if price < 0:
        price = Decimal("0")
    return float(price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def calculate_commission_export_price(
    base_price,
    ext_cat_id: Optional[str],
    pricing_resolver,
    settings: dict,
    brand: Optional[str] = None,
    *,
    default_commission_percent: Optional[float] = None,
    fallback_percent: Optional[float] = None,
) -> float:
    """Compute an export price from a marketplace commission rule.

    Shared implementation for both selling channels (Rozetka and Prom.ua):
    in both cases the marketplace commission is the channel's share of the
    final price, so a category rule means commission compensation only.

    Logic:
      1. If a category pricing rule exists for ext_cat_id:
         apply commission compensation only: price / (1 - commission).
      2. If no rule exists (or no category is mapped):
         fall back to the configured default markup (e.g. 30%).

    Args:
        base_price: products.price in kopecks (minor units).
        ext_cat_id: external (channel) category ID (may be None).
        pricing_resolver: channel pricing resolver (Rozetka/Prom.ua).
        settings: Export settings dict with fallback markup config.
        brand: Optional brand name for rule matching.

    Returns:
        Final export price in UAH (major units).
    """
    base_kopecks = int(parse_float(base_price))

    # 1. EXPLICIT per-category fallback policy wins over everything.
    #    A category designated "uncertain" must be priced at the marketplace
    #    fallback even when a resolver would happily return a lower rate —
    #    otherwise the designation would be silently ignored.
    if fallback_percent:
        return calculate_default_commission_price(base_price, fallback_percent)

    # 2. Confirmed category rule: commission compensation only (no markup).
    if ext_cat_id and pricing_resolver and pricing_resolver.has_rules:
        commission_kopecks = pricing_resolver.calculate_export_price(
            str(ext_cat_id), base_kopecks, brand)
        if commission_kopecks is not None:
            return commission_kopecks / 100.0

    # 3. No rule anywhere: the CHANNEL fallback policy, never the generic markup
    #    (price_markup_value defaults to 0.0 and would silently drop the cut).
    if default_commission_percent:
        return calculate_default_commission_price(
            base_price, default_commission_percent)

    return calculate_export_price(base_price, settings)


def calculate_rozetka_export_price(
    base_price,
    ext_cat_id: Optional[str],
    pricing_resolver,
    settings: dict,
    brand: Optional[str] = None,
    *,
    fallback_percent: Optional[float] = None,
) -> float:
    """Compute the Rozetka export price using category-specific commission rules.

    `products.price` already contains the business markup from import, so we
    must NOT apply an additional global business markup when a category rule
    exists.  See `calculate_commission_export_price` for the shared logic.

    Args:
        base_price: products.price in kopecks (minor units).
        ext_cat_id: Rozetka external category ID (may be None).
        pricing_resolver: RozetkaPricingResolver instance.
        settings: Export settings dict with fallback markup config.
        brand: Optional brand name for rule matching.

    Returns:
        Final export price in UAH (major units).
    """
    return calculate_commission_export_price(
        base_price, ext_cat_id, pricing_resolver, settings, brand,
        default_commission_percent=ROZETKA_DEFAULT_COMMISSION_PERCENT,
        fallback_percent=fallback_percent)


def calculate_default_commission_price(base_price, commission_percent) -> float:
    """Gross up a base price by a fallback commission rate.

    Shared by every channel so the fallback always uses the SAME compensation
    semantics as a confirmed rule: ``cost / (1 - commission)``.  Deliberately
    NOT ``cost * (1 + commission)`` — with a 30 % commission the seller keeps
    70 % of the final price, so multiplying under-recovers
    (100 UAH -> 130 UAH price -> 91 UAH net).

    Args:
        base_price: products.price in kopecks (minor units).
        commission_percent: fallback rate in percent, e.g. ``30.0``.

    Returns:
        Price in UAH (major units), rounded to whole kopecks (ROUND_HALF_UP).
    """
    base_kopecks = Decimal(str(parse_float(base_price)))
    if base_kopecks <= 0:
        return 0.0
    rate = Decimal(str(commission_percent)) / Decimal("100")
    divisor = Decimal("1") - rate
    if divisor <= 0:
        return 0.0
    price = base_kopecks / divisor
    return float(price.quantize(Decimal("1"), rounding=ROUND_HALF_UP) / Decimal("100"))


def calculate_rozetka_default_commission_price(base_price) -> float:
    """Rozetka fallback price: gross up by ROZETKA_DEFAULT_COMMISSION_PERCENT."""
    return calculate_default_commission_price(
        base_price, ROZETKA_DEFAULT_COMMISSION_PERCENT)


def calculate_prom_default_commission_price(base_price) -> float:
    """Gross up the base price by the Prom.ua fallback commission (25 %).

    Uses the SAME compensation semantics as a confirmed rule
    (``cost / (1 - commission)``) so an unmapped category is priced consistently
    with a mapped one.  Deliberately NOT ``cost * 1.25``: with a 25 % commission
    the seller keeps only 75 % of the final price, so multiplying by 1.25 leaves
    the commission unpaid (100 UAH cost -> 125 UAH price -> 93.75 UAH net).

    Returns:
        Price in UAH (major units), rounded to whole kopecks (ROUND_HALF_UP).
    """
    return calculate_default_commission_price(
        base_price, PROM_DEFAULT_COMMISSION_PERCENT)


def calculate_prom_export_price(
    base_price,
    ext_cat_id: Optional[str],
    pricing_resolver,
    settings: dict,
    brand: Optional[str] = None,
    *,
    fallback_percent: Optional[float] = None,
) -> float:
    """Compute the Prom.ua export price using the saved category commission.

    Prom.ua commission is the marketplace's share of the price exactly like
    Rozetka's, so a confirmed category rule is compensated in the price
    (``price / (1 - commission)``).

    FALLBACK POLICY: when the category has no confirmed Prom.ua rule (unmapped
    category, or the resolver simply has no rule for it), Prom.ua is charged
    ``PROM_DEFAULT_COMMISSION_PERCENT`` using the SAME compensation formula, i.e.
    ``cost / (1 - 0.25)`` — deliberately NOT ``cost * 1.25``, which would
    under-recover the commission.

    The generic ``price_markup_value`` fallback is intentionally NOT used here:
    it defaults to ``0.0`` and would otherwise silently replace the 25 % policy
    with a much smaller (or zero) uplift.  ``settings`` is still accepted so
    every existing caller keeps compiling and passing it unchanged.

    NOTE: this does not change Rozetka pricing — ``calculate_rozetka_export_price``
    keeps using the shared ``calculate_commission_export_price`` markup fallback.

    Args:
        base_price: products.price in kopecks (minor units).
        ext_cat_id: Prom.ua external category ID (may be None when unmapped).
        pricing_resolver: PromPricingResolver instance.
        settings: Export settings dict (kept for signature compatibility).
        brand: Optional brand name for rule matching.

    Returns:
        Final export price in UAH (major units).
    """
    # An explicit per-category fallback policy overrides even a resolved rule.
    if fallback_percent:
        return calculate_default_commission_price(base_price, fallback_percent)

    base_kopecks = int(parse_float(base_price))

    if ext_cat_id and pricing_resolver and pricing_resolver.has_rules:
        commission_kopecks = pricing_resolver.calculate_export_price(
            str(ext_cat_id), base_kopecks, brand)
        if commission_kopecks is not None:
            # Confirmed rule: commission compensation only (no global markup).
            return commission_kopecks / 100.0

    # No confirmed Prom.ua commission for this category -> policy fallback 25 %.
    return calculate_prom_default_commission_price(base_price)




def apply_export_settings(transformed: dict, settings: dict) -> dict:
    """Apply export settings onto a transformed product payload IN PLACE
    (adds `export_price` next to the untouched base fields).

    Preview and real export both call this — they cannot diverge.

    NOTE: This is the GENERIC applicator. For Rozetka export use
    `apply_rozetka_export_settings()` which uses category-specific pricing.
    """
    transformed["export_price"] = calculate_export_price(
        transformed.get("price") or 0, settings)
    return transformed


def apply_rozetka_export_settings(
    transformed: dict,
    settings: dict,
    pricing_resolver,
    brand: Optional[str] = None,
    *,
    fallback_percent: Optional[float] = None,
) -> dict:
    """Apply Rozetka-specific export settings onto a transformed product payload
    IN PLACE (adds `export_price` next to the untouched base fields).

    Uses category-specific commission rules with fallback to default markup
    when no rule exists. Does NOT apply global business markup when a rule
    exists (products.price already contains the business markup).

    Args:
        transformed: Product payload dict with at least 'price' key.
        settings: Export settings dict with fallback markup config.
        pricing_resolver: RozetkaPricingResolver instance.
        brand: Optional brand name for rule matching.

    Returns:
        The modified transformed dict.
    """
    ext_cat_id = transformed.get("external_category_id")
    transformed["export_price"] = calculate_rozetka_export_price(
        transformed.get("price") or 0,
        ext_cat_id,
        pricing_resolver,
        settings,
        brand,
        fallback_percent=fallback_percent,
    )
    return transformed


def apply_prom_export_settings(
    transformed: dict,
    settings: dict,
    pricing_resolver,
    brand: Optional[str] = None,
    *,
    fallback_percent: Optional[float] = None,
) -> dict:
    """Apply Prom.ua-specific export settings onto a payload IN PLACE.

    Uses the SAVED Prom.ua category commission rules (the commission mode
    selected on the channel «Основні» page) with fallback to the configured
    default markup when no rule exists.  Mirrors `apply_rozetka_export_settings`
    so preview and the real export cannot diverge.

    Args:
        transformed: Product payload dict with at least 'price' key.
        settings: Export settings dict with fallback markup config.
        pricing_resolver: PromPricingResolver instance.
        brand: Optional brand name for rule matching.

    Returns:
        The modified transformed dict.
    """
    ext_cat_id = transformed.get("external_category_id")
    transformed["export_price"] = calculate_prom_export_price(
        transformed.get("price") or 0,
        ext_cat_id,
        pricing_resolver,
        settings,
        brand,
        fallback_percent=fallback_percent,
    )
    return transformed


# ── Channel-aware pricing dispatch ───────────────────────────────────────────

ROZETKA_CHANNEL_CODE = "rozetka"
PROM_CHANNEL_CODE = "prom"
GOOGLE_CHANNEL_CODE = "google"


def get_pricing_resolver(cur, channel_code: str, channel_id: int):
    """Build the commission resolver of a selling channel.

    Single decision point shared by the export preview and the export engine,
    so a channel is never priced with another channel's rules:

      * ``prom``   -> PromPricingResolver  (``prom_category_pricing_rules``)
      * ``google`` -> ``None`` — see ``calculate_google_export_price``
      * otherwise  -> RozetkaPricingResolver (``rozetka_category_pricing_rules``)

    ``google`` MUST be matched EXPLICITLY.  Before this branch existed the
    dispatch was ``prom`` vs "everything else", so a new channel code would
    have fallen through to the Rozetka resolver and been priced with Rozetka's
    commission compensation — which for Google is a correctness bug, because
    Google requires the feed price to equal the storefront price.
    """
    normalized = (channel_code or "").strip().lower()
    if normalized == PROM_CHANNEL_CODE:
        from app.services.prom_pricing import PromPricingResolver
        return PromPricingResolver(cur, channel_id)
    if normalized == GOOGLE_CHANNEL_CODE:
        # Google has no commission model in this project: the feed publishes
        # the storefront price unchanged.
        return None
    from app.services.rozetka_pricing import RozetkaPricingResolver
    return RozetkaPricingResolver(cur, channel_id)


def calculate_google_export_price(
    price_kopecks: int,
    settings: Optional[dict] = None,
) -> float:
    """Google price = the storefront price, in UAH, with NO adjustment.

    Deliberately accepts and ignores ``settings``: the generic export settings
    carry a markup/commission model that is correct for marketplaces taking a
    cut, and applying it to Google would make the feed price differ from the
    landing-page price — the single most common cause of Merchant Center
    disapprovals.  The parameter is kept so this function is a drop-in
    replacement for the other ``calculate_*_export_price`` helpers.
    """
    try:
        return round(int(price_kopecks or 0) / 100.0, 2)
    except (TypeError, ValueError):
        return 0.0


def apply_channel_export_settings(
    transformed: dict,
    settings: dict,
    pricing_resolver,
    channel_code: str,
    brand: Optional[str] = None,
    *,
    fallback_percent: Optional[float] = None,
) -> dict:
    """Apply channel-specific pricing to a payload IN PLACE (channel dispatch).

    Both channels share the same pricing semantics (category commission rule,
    otherwise the configured markup) but keep independent rule storages, so the
    resolver and the applicator are selected by channel code.
    """
    normalized = (channel_code or "").strip().lower()
    if normalized == PROM_CHANNEL_CODE:
        return apply_prom_export_settings(
            transformed, settings, pricing_resolver, brand,
            fallback_percent=fallback_percent)
    if normalized == GOOGLE_CHANNEL_CODE:
        # Google: storefront price verbatim, no commission, no markup.
        transformed["export_price"] = calculate_google_export_price(
            transformed.get("price") or 0,
        )
        return transformed
    return apply_rozetka_export_settings(
        transformed, settings, pricing_resolver, brand,
        fallback_percent=fallback_percent)


# ── Stock rules ──────────────────────────────────────────────────────────────

EXCLUDED_BY_STOCK_RULE = "EXCLUDED_BY_STOCK_RULE"


def stock_exclusion_reason(stock_qty, settings: dict) -> Optional[str]:
    """All products are exported regardless of stock quantity.

    The only difference is stock_quantity in the Rozetka payload:
    in_stock → 10, out_of_stock → 0.  This function always returns None
    (no exclusion) because stock-based filtering is no longer applied.
    """
    return None
