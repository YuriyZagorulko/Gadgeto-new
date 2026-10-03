"""ERC ``sprice`` currency contract.

Why this module exists
======================

ERC's documented catalogue (``API. Загальна інструкція`` v1.40, section 1.5,
method ``specprice/DoExport``, InfoType=6) defines:

    ``sprice``   -> "Ціна"           (no currency is named anywhere)
    ``RRP_UAH``  -> "Ціна \"On-Line RRP UAH\""  (explicitly UAH)

``RRP_UAH`` carries its currency in the field name; ``sprice`` does not, and the
feed publishes **no** currency field, no price-type flag and no per-item
denomination marker.  A read-only forensic audit of the 35,938 stored ERC
records established that ``sprice`` is nevertheless **not uniformly
denominated**: for a fixed set of ``vendorId`` values it is expressed in a
foreign currency, while for every other ``vendorId`` it is already UAH.

Evidence behind the partition (all read-only, reproducible):

* ``vendorId`` and ``vendor`` form a strict bijection over all 35,938 records
  (0 vendorIds with >1 name, 0 names with >1 id), so ``vendorId`` is the stable
  canonical key and vendor *names* are never used for the decision.
* The partition is perfectly vendor-scoped. For every vendorId listed in
  :data:`ERC_FOREIGN_CURRENCY_VENDOR_IDS`, **100 %** of its products carry a
  base price whose magnitude only makes sense after conversion, and **0** of
  them are consistent with the value already being UAH.
* 961 of those products are sold under the *same SKU* by another supplier whose
  feed is unambiguously UAH. The converted value lands within 0.4x-2.5x of that
  independent price for 957 of them (99.6 %); the raw unconverted value does so
  for 1 of them (0.1 %).
* Converting with the project's existing rate keeps the median
  ``RRP_UAH / base`` at ~1.14, i.e. the base price sits a realistic ~11 % below
  the recommended retail price. Every rate in [44, 50] reproduces this; rates
  below ~38 do not.

Deliberately NOT claimed
========================

The audit could **not** determine whether the foreign denomination is USD or EUR:
the data only bounds the effective rate to roughly [44, 50] UAH, a window that
contains both.  ERC's documentation says nothing either way.  This module
therefore uses the neutral term ``FOREIGN`` and a single ``foreign_rate``
conversion factor.  The conversion arithmetic is identical for USD and EUR, so
the ambiguity does not affect any computed price - only the label is
deliberately uncommitted.

Scope
=====

This module decides **only** how to interpret the incoming ``sprice``.  It does
not touch the pricing policy: the converted UAH base price is handed to the
existing :func:`app.imports.pricing_service.calculate_price`, which applies the
existing tiered markup exactly as before.

``RRP_UAH`` is never converted.  It is already UAH by its own documented
contract, and it keeps feeding the unchanged ``old_price`` policy.
"""

from __future__ import annotations

from typing import Optional

# ── Currency classification ──────────────────────────────────────────────────

#: ``sprice`` is already expressed in UAH (the documented-UAH default).
PRICE_CURRENCY_UAH = "UAH"
#: ``sprice`` is expressed in ERC's foreign currency for this vendorId and must
#: be multiplied by the project's conversion rate before markup is applied.
PRICE_CURRENCY_FOREIGN = "FOREIGN"
#: ``sprice`` could not be classified safely. Never auto-converted; the
#: pre-existing (unconverted) behaviour is kept so a single doubtful record can
#: never break the feed.
PRICE_CURRENCY_UNRESOLVED = "UNRESOLVED"


# ── Foreign-currency vendorIds ───────────────────────────────────────────────
#
# 180 ERC ``vendorId`` values whose ``sprice`` is a foreign-currency base price.
# Keys are ERC vendor ids (strings), never vendor names.  Membership was
# established offline from the stored feed snapshot; it is a fixed contract, not
# something recomputed or auto-extended at runtime from price ratios.
ERC_FOREIGN_CURRENCY_VENDOR_IDS = frozenset({
    "0000004", "0000233", "0000310", "1002.15", "1002.18", "1002.20",
    "1002.23", "1002.28", "1007.01", "1007.03", "1007.04", "1007.05",
    "1007.07", "1010", "1016", "1020", "1021", "1028.01",
    "1028.02", "1028.04", "1028.05", "1028.06", "1028.07", "1028.08",
    "1028.09", "1028.10", "1044", "1050.02", "1050.03", "1053.01",
    "1053.02", "1053.04", "1058", "1060", "1061.04", "1061.08",
    "1061.12", "1063", "1064", "1072.01", "1072.02", "1072.04",
    "1072.05", "1072.06", "1073.01", "1073.02", "1075", "1080",
    "1087.01", "1087.02", "1087.03", "1089", "1096", "1100.02",
    "1103", "1106", "1107.01", "1108.01", "1108.03", "1119",
    "1130.01", "1130.02", "1130.04", "1130.05", "1130.06", "1130.08",
    "1130.09", "1130.11", "1130.12", "1130.13", "1137", "1144.01",
    "1158", "1163", "1166.01", "1176.01", "1176.02", "1176.03",
    "1176.06", "1183", "1191", "1202.01", "1202.03", "1202.04",
    "1202.07", "1202.08", "1207", "1212.01", "1212.02", "1212.03",
    "1212.04", "1224", "1242.08", "1242.14", "1243.01", "1243.02",
    "1248.06", "1248.08", "1249", "1250", "1253", "1261",
    "1271.02", "1272", "1273", "1277", "1278.01", "1278.03",
    "1293.01", "1293.07", "1301", "1305", "1310", "1314",
    "1317.01", "1321", "1323", "1324", "1335.01", "1335.02",
    "1337", "1340", "1341", "1347", "1350.01", "1350.02",
    "1350.03", "1350.04", "1350.05", "1362", "1367", "1370",
    "1374", "1376", "1379", "1412", "1416", "1428.01",
    "1428.02", "1429", "1430", "1431", "1435", "1436",
    "1444", "1446", "1449", "1474", "1489", "1492",
    "1501.01", "1505", "1506", "1511", "1518", "1520",
    "1523.01", "1540.01", "1545.01", "1551.01", "1555.01", "1558.01",
    "1562.01", "1567.01", "1572.01", "1578.01", "1593.01", "1595.01",
    "1595.02", "1597.01", "1627.01", "1629.01", "1630.01", "1630.02",
    "1631.01", "1636.01", "1642.02", "1651.01", "1653.01", "9000091",
})


# ── Per-SKU exceptions inside foreign-currency vendorIds ─────────────────────
#
# A handful of records inside the vendorIds above carry a base price that is
# demonstrably already UAH (their raw value sits in the normal UAH band relative
# to their own RRP_UAH, and converting it would move the price by more than an
# order of magnitude).  They are listed by (vendorId, code) so they are never
# converted even though their vendorId is foreign.
#
# All six share a data-completeness signature (absent EAN/barcode, ``tnvd``
# "null", null dimensions, zero weight) - but that correlation is NOT used as a
# rule: the contract is an explicit allow-list.
ERC_UAH_PRICED_SKU_EXCEPTIONS = frozenset({
    ("1002.15", "2E-PC-2168"),
    ("1080", "198318.101"),
    ("1446", "ZM-GP5"),
    ("1551.01", "1000901"),
    ("1555.01", "H1270301"),
    ("1555.01", "H61780A1"),
})


# ── Unresolved records inside foreign-currency vendorIds ─────────────────────
#
# For these the feed is internally inconsistent: neither the raw value nor the
# raw value converted by any rate in the validated [44, 50] window produces a
# base price consistent with the record's own ``RRP_UAH``.  They must never be
# auto-converted.  Keyed by (vendorId, code).
ERC_UNRESOLVED_PRICE_CODES = frozenset({
    ("1010", "GPEN21"),
    ("1075", "436XT-BXU/40KM"),
    ("1075", "DEM-310GT/10"),
    ("1075", "DMS-106XT"),
    ("1075", "DWA-192"),
    ("1130.12", "5PN69A"),
    ("1176.02", "01DC407"),
    ("1176.02", "4P57A82019"),
    ("1360", "6941402762735"),
})


def resolve_price_currency(
    vendor_id: Optional[str],
    code: Optional[str] = None,
) -> str:
    """Return the ERC ``sprice`` currency contract for one feed item.

    Deterministic and side-effect free: the answer depends only on the pair
    ``(vendor_id, code)`` and the two explicit allow-lists above.  No database
    access, no price-ratio inspection, no category/name/brand/EAN heuristics.

    Resolution order:

    1. ``(vendorId, code)`` in :data:`ERC_UNRESOLVED_PRICE_CODES`
       -> ``UNRESOLVED`` (checked first so it always wins).
    2. ``(vendorId, code)`` in :data:`ERC_UAH_PRICED_SKU_EXCEPTIONS`
       -> ``UAH``.
    3. ``vendorId`` in :data:`ERC_FOREIGN_CURRENCY_VENDOR_IDS` -> ``FOREIGN``.
    4. otherwise -> ``UAH``.

    A missing/unknown ``vendorId`` therefore falls back to ``UAH``, i.e. the
    historical behaviour, so a newly appearing ERC vendor can never be silently
    re-priced.
    """
    vid = (vendor_id or "").strip()
    sku = (code or "").strip()
    key = (vid, sku)
    if vid and sku and key in ERC_UNRESOLVED_PRICE_CODES:
        return PRICE_CURRENCY_UNRESOLVED
    if vid and sku and key in ERC_UAH_PRICED_SKU_EXCEPTIONS:
        return PRICE_CURRENCY_UAH
    if vid in ERC_FOREIGN_CURRENCY_VENDOR_IDS:
        return PRICE_CURRENCY_FOREIGN
    return PRICE_CURRENCY_UAH


def convert_price_to_uah(
    raw_price: Optional[float],
    currency: str,
    foreign_rate: Optional[float] = None,
) -> Optional[float]:
    """Return the ERC base price in UAH, or ``None`` for no usable price.

    ``FOREIGN`` multiplies by ``foreign_rate`` (the project's configured
    conversion rate).  ``UAH`` and ``UNRESOLVED`` pass the value through
    untouched - ``UNRESOLVED`` deliberately keeps the pre-existing behaviour
    rather than guessing, so the caller stays free to report it.

    Idempotent by construction: the same inputs always yield the same output,
    and the function never mutates ``raw_price``.
    """
    if raw_price is None:
        return None
    value = float(raw_price)
    if currency == PRICE_CURRENCY_FOREIGN:
        if not foreign_rate or foreign_rate <= 0:
            # No usable rate: refuse to invent a price, keep the raw value so
            # the item is not silently dropped by the caller's price gate.
            return value
        return value * float(foreign_rate)
    return value
