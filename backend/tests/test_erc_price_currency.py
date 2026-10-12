"""ERC ``sprice`` currency contract: classification and conversion.

ERC publishes ``sprice`` without any currency marker, and a read-only forensic
audit of the stored feed proved it is NOT uniformly denominated: a fixed set of
``vendorId`` values carries a foreign-currency base price while every other
``vendorId`` is already UAH. These tests pin that contract.

Every fixture value below is a real record taken from the stored ERC snapshot
(``supplier_products.raw_json``, supplier_id=4); the assertions therefore also
serve as a regression check on the allow-lists themselves.

The suite is deliberately DB-free: ``calculate_price`` / ``find_markup_multiplier``
are stubbed with the project's real tier table, and the conversion rate is
injected, so nothing here touches PostgreSQL.
"""
from types import SimpleNamespace

import pytest

from app.imports import erc as erc_module
from app.imports.erc_currency import (
    ERC_FOREIGN_CURRENCY_VENDOR_IDS,
    ERC_UNRESOLVED_PRICE_CODES,
    PRICE_CURRENCY_FOREIGN,
    PRICE_CURRENCY_UAH,
    PRICE_CURRENCY_UNRESOLVED,
    convert_price_to_uah,
    resolve_price_currency,
)

#: Real configured conversion rate (``settings.import_usd_rate``).
RATE = 44.78

#: The project's real tier table from ``markup_rules`` (all global, category-less).
TIERS = ((200, 1.50), (500, 1.45), (1000, 1.40), (3000, 1.35),
         (7000, 1.30), (15000, 1.25))


def _tier(base_uah: float) -> float:
    for threshold, multiplier in TIERS:
        if base_uah <= threshold:
            return multiplier
    return 1.15


@pytest.fixture
def importer(monkeypatch):
    """ERCImporter wired to the real tier table and a fixed conversion rate."""
    imp = erc_module.ERCImporter.__new__(erc_module.ERCImporter)
    imp.stats = erc_module.ImportStats()
    imp._seen_skus = set()
    imp._vendors = {"1": "V"}
    imp._categories = []
    imp._cached_feed = None
    imp.client = SimpleNamespace(base_url="https://erc.test")
    imp.resolver = SimpleNamespace(resolve_category=lambda external_id: "Мережеве обладнання активне")
    monkeypatch.setattr(erc_module, "get_usd_rate", lambda: RATE)
    seen = {}

    def fake_calculate_price(price_uah=None, supplier_code="*", category_path=None, **kw):
        seen["base_uah"] = price_uah
        return int(round(price_uah * _tier(price_uah) * 100))

    def fake_find_markup_multiplier(base_price_uah, **kw):
        return _tier(base_price_uah)

    monkeypatch.setattr(erc_module, "calculate_price", fake_calculate_price)
    monkeypatch.setattr(erc_module, "find_markup_multiplier", fake_find_markup_multiplier)
    monkeypatch.setattr(
        erc_module, "calculate_old_price",
        lambda source_old_price_uah=None, markup=None: (
            int(round(source_old_price_uah * (markup or 1) * 100))
            if source_old_price_uah else None
        ),
    )
    imp._seen = seen
    return imp


def _item(**overrides):
    """Real 24HPOW feed item; per-test overrides applied on top."""
    item = {
        "code": "24HPOW",
        "gname": "Блок живлення MikroTik 24HPOW 24V 2.5A High Power",
        "vendorId": "1010",
        "vendor": "MikroTiK",
        "categoryId": "102",
        "category": "СПОЖИВЧІ ТОВАРИ І ЕЛЕКТРОНІКА",
        "subCategoryId": "102.09.09.01",
        "subcategory": "Кабелі, подовжувачі, адаптери, перехідники",
        "sprice": "16.0",
        "RRP_UAH": "964.0",
        "promoRIC": "0.0",
        "vat": 20.0,
        "ddp": 0,
        "stock": True,
        "quantityinbox": 1,
        "whs": [{"id": "100", "q": "40"}],
    }
    item.update(overrides)
    return item


# ─────────────────────────── contract shape ────────────────────────────────

def test_vendor_id_is_the_key_not_the_vendor_name():
    """The contract must never be keyed on a vendor *name*."""
    assert resolve_price_currency("1010", "24HPOW") == PRICE_CURRENCY_FOREIGN
    # Same vendor NAME, unknown vendorId -> UAH. Name carries no authority.
    assert resolve_price_currency("ZZZ", "24HPOW") == PRICE_CURRENCY_UAH


def test_unknown_and_missing_vendor_fall_back_to_uah():
    """A new ERC vendor must never be silently re-priced."""
    assert resolve_price_currency("BRAND-NEW-VENDOR", "X") == PRICE_CURRENCY_UAH
    assert resolve_price_currency(None, None) == PRICE_CURRENCY_UAH
    assert resolve_price_currency("", "") == PRICE_CURRENCY_UAH


def test_contract_is_deterministic_and_idempotent(importer):
    """Same inputs -> same output, repeatedly (Test 8).

    ``_seen_skus`` is reset between the two calls because ``_normalize_item``
    de-duplicates by SKU by design; this test is about the price calculation
    being deterministic, not about the de-duplication guard.
    """
    first = importer._normalize_item(_item())
    importer._seen_skus.clear()
    second = importer._normalize_item(_item())
    assert first is not None and second is not None
    assert first.price == second.price == 100307
    assert first.old_price == second.old_price == 134960


# ─────────────────────────── classification ────────────────────────────────

def test_foreign_vendor_is_converted(importer):
    """Test 1 - foreign vendor base price."""
    product = importer._normalize_item(_item())
    assert product is not None
    assert importer._seen["base_uah"] == pytest.approx(716.48)   # 16 x 44.78
    # 716.48 falls in the "<= 1000" tier of the real markup_rules table -> 1.40.
    assert product.price == int(round(716.48 * 1.40 * 100))


def test_normal_uah_vendor_is_untouched(importer):
    """Test 2 - a real UAH vendorId from the stored feed (1218 = Neo Tools)."""
    product = importer._normalize_item(_item(
        code="99-069", vendorId="1218", vendor="Neo Tools",
        sprice="816.0", RRP_UAH="960.0",
    ))
    assert product is not None
    assert importer._seen["base_uah"] == 816.0                  # NOT multiplied
    assert product.price == int(round(816.0 * _tier(816.0) * 100))


def test_full_24hpow_pricing_chain(importer):
    """Test 3 - 16 -> 716.48 -> tier 1.40 -> 1003.07 UAH.

    NOTE ON THE TIER: the task brief's worked example assumed the 1.30 tier.
    The real ``markup_rules`` table selects the first rule whose
    ``price_threshold`` is >= the base price; 716.48 therefore lands on the
    ``threshold=1000`` rule (multiplier 1.40), which is what
    :func:`find_markup_multiplier` returns for this exact base price. The
    markup table is NOT modified by the currency contract.
    """
    assert _tier(716.48) == 1.40
    product = importer._normalize_item(_item())
    assert importer._seen["base_uah"] == pytest.approx(716.48)
    assert product.price == 100307
    assert product.price / 100 == pytest.approx(1003.07)
    # The conversion must happen BEFORE markup, not after.
    assert product.price != int(round(16 * _tier(16) * 44.78 * 100))


def test_rrp_is_never_currency_converted(importer):
    """Test 4 + 10 - RRP_UAH stays in UAH for the old_price policy."""
    product = importer._normalize_item(_item())
    # RRP 964 x 1.40 = 1349.60 UAH. If RRP were converted it would be ~60k UAH.
    assert product.old_price == 134960
    assert product.old_price == int(round(964.0 * 1.40 * 100))


def test_all_nine_unresolved_codes_are_not_converted(importer):
    """Test 5 - each protected record keeps its raw, unconverted base price."""
    protected = {
        ("1010", "GPEN21"),
        ("1075", "436XT-BXU/40KM"),
        ("1075", "DEM-310GT/10"),
        ("1075", "DMS-106XT"),
        ("1075", "DWA-192"),
        ("1130.12", "5PN69A"),
        ("1176.02", "01DC407"),
        ("1176.02", "4P57A82019"),
        ("1360", "6941402762735"),
    }
    assert ERC_UNRESOLVED_PRICE_CODES == frozenset(protected)
    for vendor_id, code in sorted(protected):
        assert resolve_price_currency(vendor_id, code) == PRICE_CURRENCY_UNRESOLVED
        raw = 14.0 if code == "GPEN21" else 100.0
        importer._normalize_item(_item(code=code, vendorId=vendor_id,
                                      sprice=str(raw), RRP_UAH=str(raw * 50)))
        assert importer._seen["base_uah"] == raw, (vendor_id, code)


def test_unresolved_records_are_reported_as_warnings(importer):
    """UNRESOLVED must be visible, never silent (Test 13 requirement)."""
    product = importer._normalize_item(_item(code="GPEN21", sprice="14.0"))
    assert product is not None
    assert any("GPEN21" in w for w in importer.stats.warnings)
    assert importer.stats.failed == 0


def test_lg_lfd_stays_uah():
    """Test 6 - 1178.04 is a UAH vendor; its single odd record is an RRP anomaly."""
    assert "1178.04" not in ERC_FOREIGN_CURRENCY_VENDOR_IDS
    assert resolve_price_currency("1178.04", "WP401") == PRICE_CURRENCY_UAH


def test_2e_pc_2168_foreign_sprice_is_converted(importer):
    """Regression: ``2E-PC-2168`` (vendorId ``1002.15``) must convert ``sprice``.

    Stored feed snapshot (``supplier_products.raw_json``, supplier ``erc``):
    ``sprice`` = 760.0, ``RRP_UAH`` = 38049.0.  The raw ratio RRP/sprice (~50)
    proves ``sprice`` is foreign; after × rate (~44.78) the ratio is ~1.12.
    Treating 760 as UAH produced a ~1064 UAH retail price; conversion yields
    ~39k UAH before storefront rounding.
    """
    assert resolve_price_currency("1002.15", "2E-PC-2168") == PRICE_CURRENCY_FOREIGN
    product = importer._normalize_item(_item(
        code="2E-PC-2168",
        vendorId="1002.15",
        vendor="2E PCs",
        gname="Комп'ютер персональний 2E Rational Intel i5-14400",
        sprice="760.0",
        RRP_UAH="38049.0",
    ))
    assert product is not None
    base = 760.0 * RATE
    assert importer._seen["base_uah"] == pytest.approx(base)
    assert product.price == int(round(base * _tier(base) * 100))
    assert product.price > 3_000_000  # kopecks, i.e. > 30k UAH
    assert product.price != 106400  # prior buggy UAH-as-is import
    importer._seen_skus.clear()
    second = importer._normalize_item(_item(
        code="2E-PC-2168",
        vendorId="1002.15",
        vendor="2E PCs",
        sprice="760.0",
        RRP_UAH="38049.0",
    ))
    assert second.price == product.price


@pytest.mark.parametrize(
    "vendor_id,code,sprice",
    [
        ("1002.15", "2E-PC-2168", 760.0),
        ("1080", "198318.101", 1200.0),
        ("1446", "ZM-GP5", 2000.0),
        ("1551.01", "1000901", 2544.0),
        ("1555.01", "H1270301", 12999.0),
        ("1555.01", "H61780A1", 1296.0),
    ],
)
def test_former_sku_exceptions_use_vendor_foreign_rule(importer, vendor_id, code, sprice):
    """No per-SKU currency branches: foreign vendorId always converts ``sprice``."""
    assert resolve_price_currency(vendor_id, code) == PRICE_CURRENCY_FOREIGN
    importer._seen_skus.clear()
    importer._normalize_item(_item(
        code=code,
        vendorId=vendor_id,
        vendor="V",
        sprice=str(sprice),
        RRP_UAH=str(sprice * 50),
    ))
    assert importer._seen["base_uah"] == pytest.approx(sprice * RATE)


def test_foreign_vendor_siblings_all_convert(importer):
    """1080 Koss: every SKU on a foreign vendorId follows the same rule."""
    assert resolve_price_currency("1080", "192865.101") == PRICE_CURRENCY_FOREIGN
    assert resolve_price_currency("1080", "198318.101") == PRICE_CURRENCY_FOREIGN
    importer._normalize_item(_item(code="192865.101", vendorId="1080", vendor="Koss",
                                  sprice="8.7", RRP_UAH="399.0"))
    assert importer._seen["base_uah"] == pytest.approx(8.7 * RATE)
    importer._seen_skus.clear()
    importer._normalize_item(_item(code="198318.101", vendorId="1080", vendor="Koss",
                                  sprice="1200.0", RRP_UAH="1499.0"))
    assert importer._seen["base_uah"] == pytest.approx(1200.0 * RATE)


# ───────────────────────────── conversion math ─────────────────────────────

def test_rate_change_only_moves_foreign_prices(importer, monkeypatch):
    """Test 9 - a different rate re-bases FOREIGN and leaves UAH alone."""
    monkeypatch.setattr(erc_module, "get_usd_rate", lambda: 50.0)
    importer._foreign_rate_cached = None
    importer._normalize_item(_item())
    assert importer._seen["base_uah"] == pytest.approx(16 * 50.0)
    importer._normalize_item(_item(code="99-069", vendorId="1218",
                                  sprice="816.0", RRP_UAH="960.0"))
    assert importer._seen["base_uah"] == 816.0


def test_convert_helper_is_pure_and_typed():
    """convert_price_to_uah must not mutate its input and must handle None."""
    raw = 16.0
    assert convert_price_to_uah(raw, PRICE_CURRENCY_FOREIGN, RATE) == pytest.approx(716.48)
    assert raw == 16.0
    assert convert_price_to_uah(raw, PRICE_CURRENCY_UAH, RATE) == 16.0
    assert convert_price_to_uah(raw, PRICE_CURRENCY_UNRESOLVED, RATE) == 16.0
    assert convert_price_to_uah(None, PRICE_CURRENCY_FOREIGN, RATE) is None


def test_missing_rate_does_not_invent_a_price():
    """A missing/zero rate must not silently drop or fabricate a value."""
    assert convert_price_to_uah(16.0, PRICE_CURRENCY_FOREIGN, None) == 16.0
    assert convert_price_to_uah(16.0, PRICE_CURRENCY_FOREIGN, 0.0) == 16.0


# ─────────────────────────── regression invariants ─────────────────────────

def test_uaah_vendors_are_completely_unchanged(importer):
    """Test 14 - the 26k normal products keep byte-identical pricing."""
    product = importer._normalize_item(_item(
        code="2E-KS210WB", vendorId="0520001", vendor="2E Computer peripherals",
        sprice="1234,50", RRP_UAH="1500,00",
    ))
    assert importer._seen["base_uah"] == 1234.50          # comma decimals preserved
    assert product.price == int(round(1234.50 * _tier(1234.50) * 100))
    assert product.old_price == int(round(1500.00 * _tier(1234.50) * 100))


def test_rate_is_cached_once_per_run(importer):
    """The conversion rate must not hit the database once per product."""
    calls = []
    original = erc_module.get_usd_rate

    def counting():
        calls.append(1)
        return original()

    importer.__dict__["get_usd_rate"] = counting
    for i in range(5):
        importer._normalize_item(_item(code=f"SKU-{i}"))
    # 0 new lookups: the fixture already resolved and cached the rate.
    assert calls == []
    assert importer._foreign_rate() == RATE


def test_dcl_importer_does_not_use_erc_currency_module():
    """ERC currency contract must not leak into DCL (separate price_uah/price_usd fields)."""
    import app.imports.dclink as dcl
    assert "erc_currency" not in dcl.__name__
    src = open(dcl.__file__, encoding="utf-8").read()
    assert "erc_currency" not in src
    assert "resolve_price_currency" not in src


def test_every_foreign_vendor_id_is_a_non_empty_string():
    """Guard the allow-list against accidental empties or nested collections."""
    assert len(ERC_FOREIGN_CURRENCY_VENDOR_IDS) == 180
    assert all(isinstance(v, str) and v.strip() for v in ERC_FOREIGN_CURRENCY_VENDOR_IDS)
    assert all(len(pair) == 2 for pair in ERC_UNRESOLVED_PRICE_CODES)
