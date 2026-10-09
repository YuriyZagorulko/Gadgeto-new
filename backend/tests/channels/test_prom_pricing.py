"""Tests for the Prom.ua commission file flow.

Parses the actual supplier workbook (``/home/yuri/Desktop/my/temp/Комісія
Prom.xlsx`` — present in the dev environment) with every commission mode and
pins the column-selection contract: an identical category must receive a
different rate for each of the four Prom.ua modes.  Parser-only tests are
skipped cleanly when the workbook is absent (CI).

Synthetic-workbook classes keep the parser covered deterministically, the
resolver class pins the no-cursor infrastructure contract, and the
export-pricing classes verify commission compensation, fallback markup and
the channel-aware dispatch (prom vs rozetka).
"""

from decimal import Decimal
from pathlib import Path

import pytest

from app.services.prom_pricing import PromPricingResolver
from app.services.prom_pricing_parser import (
    COMMISSION_MODES,
    DEFAULT_COMMISSION_MODE,
    is_valid_commission_mode,
    mode_label,
    parse_prom_pricing,
)
from app.channels.export_settings import (
    apply_channel_export_settings,
    apply_prom_export_settings,
    calculate_prom_export_price,
    calculate_prom_default_commission_price,
    calculate_rozetka_export_price,
    PROM_DEFAULT_COMMISSION_PERCENT,
)

#: Real supplier workbook (dev machine only).
REAL_WORKBOOK = Path("/home/yuri/Desktop/my/temp/Комісія Prom.xlsx")

#: A category present in the percentage sheet, with fraction-based rates.
#: econom=0.0466 → 4.66 %, unified=0.0931 → 9.31 %,
#: more_sales=0.1164 → 11.64 %, turbo=0.1397 → 13.97 %.
PROBE_CATEGORY_ID = "12070905"
EXPECTED_PROBE_RATES = {
    "econom": 4.66,
    "unified": 9.31,
    "more_sales": 11.64,
    "turbo": 13.97,
}


class TestCommissionModes:
    """The four Prom.ua modes and their exact column headers."""

    def test_default_mode_is_unified(self):
        assert DEFAULT_COMMISSION_MODE == "unified"

    def test_four_modes_with_document_headers(self):
        assert set(COMMISSION_MODES) == {"econom", "unified", "more_sales", "turbo"}
        assert COMMISSION_MODES["econom"] == "Комісія для режиму «Економ»"
        assert COMMISSION_MODES["unified"] == "Єдина комісія"
        assert COMMISSION_MODES["more_sales"] == "Комісія для «Більше продажів»"
        assert COMMISSION_MODES["turbo"] == "Комісія для «Турбо»"

    def test_labels_match_headers(self):
        for mode, header in COMMISSION_MODES.items():
            assert mode_label(mode) == header

    def test_unknown_mode_rejected(self):
        assert not is_valid_commission_mode("grn")
        assert not is_valid_commission_mode("")
        assert not is_valid_commission_mode(None)


@pytest.mark.skipif(not REAL_WORKBOOK.exists(),
                    reason="supplier workbook absent (CI)")
class TestRealWorkbookParsing:
    """Parse the real file once per mode and verify column selection."""

    def _parsed(self, mode):
        result = parse_prom_pricing(str(REAL_WORKBOOK), mode)
        assert result.errors == [], result.errors
        assert result.rows, "expected parsed rules"
        return result

    def test_all_modes_parse_same_category_count(self):
        counts = {m: len(self._parsed(m).rows) for m in COMMISSION_MODES}
        assert len(set(counts.values())) == 1 and list(counts.values())[0] > 0

    @pytest.mark.parametrize("mode,expected", list(EXPECTED_PROBE_RATES.items()))
    def test_mode_selects_own_column(self, mode, expected):
        result = self._parsed(mode)
        by_id = {r.external_category_id: r for r in result.rows}
        assert PROBE_CATEGORY_ID in by_id
        assert by_id[PROBE_CATEGORY_ID].commission_percent == pytest.approx(expected)

    def test_grn_sheet_never_used(self):
        # The money sheet carries no percentage headers — it must never yield
        # rules even though it shares the category columns.
        result = self._parsed("unified")
        assert "перехід" not in (result.sheet_name or "")


class TestPromPricingResolver:
    """Infrastructure contract: without a DB cursor the resolver holds no
    rules and must never adjust a price (callers fall back to the configured
    markup).  Rule loading itself is covered via the DB round-trip below."""

    def test_no_cursor_means_no_rules(self):
        """Constructible without a DB — reports no rules, never prices."""
        resolver = PromPricingResolver()
        assert resolver.has_rules is False

    def test_calculate_export_price_returns_none(self):
        """Without rules the resolver never produces a price."""
        resolver = PromPricingResolver()
        assert resolver.calculate_export_price("100", 100000) is None

    def test_calculate_export_price_none_with_brand(self):
        """Brand argument accepted (API parity) but result stays None."""
        resolver = PromPricingResolver()
        assert resolver.calculate_export_price("100", 100000, brand="Logitech") is None

    def test_non_db_cursor_ignored(self):
        """A cursor without ``execute`` is treated like no cursor at all."""
        resolver = PromPricingResolver(cur=object(), channel_id=42)
        assert resolver.channel_id == 42
        assert resolver.has_rules is False

    def test_zero_and_negative_prices_return_none(self):
        """Even edge-case inputs never yield a price."""
        resolver = PromPricingResolver()
        assert resolver.calculate_export_price("100", 0) is None
        assert resolver.calculate_export_price("100", -100) is None


def _build_workbook(tmp_path: Path) -> Path:
    """Create a synthetic Prom.ua workbook shaped like the real one.

    Two sheets: a percentage sheet (the one the parser must use) with all four
    mode columns, and a money sheet («…, грн») which must never match.
    """
    import openpyxl

    wb = openpyxl.Workbook()

    # ── Percentage sheet ────────────────────────────────────────────────────
    ws = wb.active
    ws.title = "Категорії з комісією за замовле"
    ws.append(["Опис документа"])
    ws.append([])
    ws.append([])
    ws.append([
        "Категорія 0 рівня", "Категорія 1 рівня", None, None, None,
        "Рівень категорії", "ID категорії", "Категорія",
        "Комісія для режиму «Економ»", "Єдина комісія",
        "Комісія для «Більше продажів»", "Комісія для «Турбо»",
        "Комісія за перехід в рекламних блоках («Турбо»), грн",
    ])
    #            0       1            2-4      5       6       7
    ws.append(["т", "Категорія A", None, None, None, 2, "1077", "Категорія A",
               0.0466, 0.0931, 0.1164, 0.1397, 1.71])
    ws.append(["т", "Категорія B", None, None, None, 2, "2049", "Категорія B",
               0.03, 0.06, 0.075, 0.09, 2.08])
    # Trailing blank rows (present in the real file).
    ws.append([None] * 13)
    ws.append([None] * 13)

    # ── Money sheet (грн) — shares the category columns, no rate headers ────
    ws2 = wb.create_sheet("Категорії з комісією за перехід")
    ws2.append(["Опис документа"])
    ws2.append([])
    ws2.append([])
    ws2.append([
        "Категорія 0 рівня", None, None, None, None, "Рівень категорії",
        "ID категорії", "Категорія",
        "Комісія для режиму «Економ», грн", "Єдина комісія, грн",
        "Комісія для «Більше продажів», грн",
    ])
    ws2.append(["т", None, None, None, None, 3, "1077", "Категорія A",
                0.53, 1.05, 1.31])

    path = tmp_path / "Комісія Prom.xlsx"
    wb.save(path)
    return path


class TestParserSyntheticWorkbook:
    """Deterministic parser tests not dependent on the dev-machine file."""

    def _by_id(self, path, mode):
        result = parse_prom_pricing(str(path), mode)
        assert result.errors == [], result.errors
        return {r.external_category_id: r for r in result.rows}, result

    def test_parses_all_rows_from_percentage_sheet(self, tmp_path):
        path = _build_workbook(tmp_path)
        by_id, result = self._by_id(path, "unified")
        assert result.sheet_name == "Категорії з комісією за замовле"
        assert set(by_id) == {"1077", "2049"}
        # Fraction cell 0.0931 → 9.31 %
        assert by_id["1077"].commission_percent == pytest.approx(9.31)
        assert by_id["1077"].category_name == "Категорія A"

    def test_blank_tail_rows_skipped(self, tmp_path):
        path = _build_workbook(tmp_path)
        _, result = self._by_id(path, "unified")
        assert result.total_rows == 2
        assert result.invalid == []

    @pytest.mark.parametrize("mode,percent", [
        ("econom", 4.66), ("unified", 9.31),
        ("more_sales", 11.64), ("turbo", 13.97),
    ])
    def test_column_selection(self, tmp_path, mode, percent):
        path = _build_workbook(tmp_path)
        by_id, _ = self._by_id(path, mode)
        assert by_id["1077"].commission_percent == pytest.approx(percent)

    def test_invalid_mode_reported(self, tmp_path):
        path = _build_workbook(tmp_path)
        result = parse_prom_pricing(str(path), "nope")
        assert result.errors and not result.rows

    def test_missing_mode_column_reported(self, tmp_path):
        """A workbook without the requested column fails with a clean error."""
        import openpyxl

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Категорії з комісією за замовле"
        ws.append(["Категорія 0 рівня", None, "ID категорії", "Категорія",
                   "Єдина комісія"])
        ws.append(["т", None, "1077", "Категорія A", 0.0931])
        path = tmp_path / "no_turbo.xlsx"
        wb.save(path)

        result = parse_prom_pricing(str(path), "turbo")
        assert result.errors, "missing turbo column must be reported"
        assert not result.rows


def _make_resolver(rules):
    """Mock pricing resolver shaped like the Rozetka export-pricing tests.

    Applies the shared commission-compensation formula
    (``price / (1 - commission)``) for a matching category, None otherwise.
    """
    from unittest.mock import MagicMock

    resolver = MagicMock()
    resolver.has_rules = bool(rules)
    resolver._rules = rules

    def calculate_price(ext_cat_id, base_kopecks, brand=None):
        from decimal import Decimal, ROUND_HALF_UP

        for r in rules:
            if r.get("ext_cat_id") == ext_cat_id:
                rate = Decimal(str(r["commission_percent"])) / Decimal("100")
                divisor = Decimal("1") - rate
                if divisor <= 0:
                    return None
                price = Decimal(str(base_kopecks)) / divisor
                return int(price.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        return None

    resolver.calculate_export_price = calculate_price
    return resolver


FALLBACK_SETTINGS = {
    "price_markup_type": "percentage",
    "price_markup_value": 30.0,
    "price_rounding": 0,
}

#: Prom.ua no longer uses `FALLBACK_SETTINGS` when a category has no confirmed
#: rule: rev. 063 introduced the 25 % fallback-commission policy, so 1000.00 UAH
#: grosses up to 1000 / 0.75 = 1333.33 UAH instead of 1000 * 1.30 = 1300.00.
PROM_FALLBACK_OF_1000 = 1333.33



class TestPromExportPricing:
    """Prom.ua export pricing: commission compensation vs fallback markup."""

    def test_category_rule_compensates_commission_only(self):
        # 1000.00 UAH with a 10 % Prom.ua commission → 1000 / 0.9 = 1111.11
        resolver = _make_resolver([{"ext_cat_id": "1077", "commission_percent": 10.0}])
        result = calculate_prom_export_price(100000, "1077", resolver, FALLBACK_SETTINGS)
        assert abs(result - 1111.11) < 0.01

    def test_unmapped_category_uses_25_percent_fallback(self):
        """rev. 063: no rule for the category -> 25 % fallback, not the markup."""
        resolver = _make_resolver([{"ext_cat_id": "1077", "commission_percent": 10.0}])
        result = calculate_prom_export_price(100000, "999", resolver, FALLBACK_SETTINGS)
        assert abs(result - PROM_FALLBACK_OF_1000) < 0.01

    def test_no_category_uses_25_percent_fallback(self):
        resolver = _make_resolver([{"ext_cat_id": "1077", "commission_percent": 10.0}])
        result = calculate_prom_export_price(100000, None, resolver, FALLBACK_SETTINGS)
        assert abs(result - PROM_FALLBACK_OF_1000) < 0.01

    def test_resolver_without_rules_uses_25_percent_fallback(self):
        resolver = _make_resolver([])
        result = calculate_prom_export_price(100000, "1077", resolver, FALLBACK_SETTINGS)
        assert abs(result - PROM_FALLBACK_OF_1000) < 0.01

    def test_configured_markup_is_not_used_as_prom_fallback(self):
        """The generic markup must never leak into Prom.ua pricing."""
        resolver = _make_resolver([])
        result = calculate_prom_export_price(100000, "999", resolver, FALLBACK_SETTINGS)
        assert result != 1300.0

    def test_fixed_markup_is_not_used_as_prom_fallback(self):
        resolver = _make_resolver([])
        settings = {"price_markup_type": "fixed", "price_markup_value": 50.0,
                    "price_rounding": 0}
        result = calculate_prom_export_price(100000, "999", resolver, settings)
        assert abs(result - PROM_FALLBACK_OF_1000) < 0.01

    def test_full_commission_uses_25_percent_fallback(self):
        """A degenerate 100 % commission must not produce a price."""
        resolver = _make_resolver([{"ext_cat_id": "1077", "commission_percent": 100.0}])
        result = calculate_prom_export_price(100000, "1077", resolver, FALLBACK_SETTINGS)
        assert abs(result - PROM_FALLBACK_OF_1000) < 0.01

    def test_apply_prom_export_settings_adds_export_price(self):
        resolver = _make_resolver([{"ext_cat_id": "1077", "commission_percent": 10.0}])
        payload = {"price": 100000, "external_category_id": "1077"}
        apply_prom_export_settings(payload, FALLBACK_SETTINGS, resolver, "Samsung")
        assert abs(payload["export_price"] - 1111.11) < 0.01


class TestChannelPricingDispatch:
    """Channel-aware dispatch: prom rules never leak into rozetka and back."""

    PROM_RULES = [{"ext_cat_id": "1077", "commission_percent": 10.0}]
    RZ_RULES = [{"ext_cat_id": "1077", "commission_percent": 50.0}]

    def test_prom_branch_uses_prom_rates(self):
        payload = {"price": 100000, "external_category_id": "1077"}
        apply_channel_export_settings(payload, FALLBACK_SETTINGS,
                                      _make_resolver(self.PROM_RULES), "prom")
        assert abs(payload["export_price"] - 1111.11) < 0.01

    def test_rozetka_branch_uses_rozetka_rates(self):
        payload = {"price": 100000, "external_category_id": "1077"}
        apply_channel_export_settings(payload, FALLBACK_SETTINGS,
                                      _make_resolver(self.RZ_RULES), "rozetka")
        assert abs(payload["export_price"] - 2000.0) < 0.01

    def test_prom_payload_priced_by_rozetka_resolver_diverges(self):
        """Same rules keyed to the other channel must not satisfy prom."""
        payload = {"price": 100000, "external_category_id": "1077"}
        # Rozetka-style 50 % rate in a prom run: prom applies ITS resolver —
        # here simulated by giving the prom branch a resolver WITHOUT the rate.
        apply_channel_export_settings(payload, FALLBACK_SETTINGS,
                                      _make_resolver([]), "prom")
        assert abs(payload["export_price"] - PROM_FALLBACK_OF_1000) < 0.01

    def test_get_pricing_resolver_returns_prom_resolver_for_prom(self):
        class _FakeCur:
            def execute(self, *_a, **_k):
                pass

            def fetchall(self):
                return []

        from app.channels.export_settings import get_pricing_resolver
        from app.services.prom_pricing import PromPricingResolver
        from app.services.rozetka_pricing import RozetkaPricingResolver

        assert isinstance(get_pricing_resolver(_FakeCur(), "prom", 2),
                          PromPricingResolver)
        assert isinstance(get_pricing_resolver(_FakeCur(), "rozetka", 1),
                          RozetkaPricingResolver)
        assert get_pricing_resolver(_FakeCur(), "prom", 2).channel_id == 2

class TestPromFallbackCommission:
    """Prom.ua 25 % fallback policy (rev. 063).

    A confirmed category rule is compensated with ``cost / (1 - commission)``.
    Without one, the SAME gross-up is applied with the policy fallback rate —
    never ``cost * 1.25`` and never the generic ``price_markup_value``.
    """

    class _Resolver:
        """Minimal stand-in for PromPricingResolver / RozetkaPricingResolver."""

        def __init__(self, price=None, has_rules=True):
            self._price = price
            self.has_rules = has_rules

        def calculate_export_price(self, ext_cat_id, base_price, brand=None):
            return self._price

    #: Export settings with the generic markup fallback switched OFF.
    NO_MARKUP = {
        "price_markup_type": "percentage",
        "price_markup_value": 0.0,
        "price_rounding": 0,
    }

    #: The same, but with a markup that must never leak into Prom.ua pricing.
    OTHER_MARKUP = {
        "price_markup_type": "percentage",
        "price_markup_value": 30.0,
        "price_rounding": 0,
    }

    def test_policy_rate_is_25_percent(self):
        assert PROM_DEFAULT_COMMISSION_PERCENT == 25.0

    # ── Case 1: confirmed mapping keeps using its own commission ────────────
    def test_confirmed_mapping_uses_commission_compensation(self):
        # Product 106566: 147.06 UAH in the real Prom category 71106 @ 19.81 %
        resolver = self._Resolver(price=18339)
        price = calculate_prom_export_price(14706, "71106", resolver, self.NO_MARKUP)
        assert price == 183.39

    def test_confirmed_mapping_ignores_fallback_rate(self):
        resolver = self._Resolver(price=18339)
        assert calculate_prom_export_price(
            14706, "71106", resolver, self.NO_MARKUP) != 196.08

    # ── Case 2: missing mapping -> 25 % fallback ────────────────────────────
    def test_no_rule_for_category_uses_25_percent_fallback(self):
        resolver = self._Resolver(price=None)
        assert calculate_prom_export_price(
            10000, "999999", resolver, self.NO_MARKUP) == 133.33

    def test_no_external_category_uses_25_percent_fallback(self):
        resolver = self._Resolver(price=None)
        assert calculate_prom_export_price(
            10000, None, resolver, self.NO_MARKUP) == 133.33

    def test_empty_external_category_uses_25_percent_fallback(self):
        resolver = self._Resolver(price=None)
        assert calculate_prom_export_price(
            10000, "", resolver, self.NO_MARKUP) == 133.33

    def test_resolver_without_rules_uses_25_percent_fallback(self):
        resolver = self._Resolver(price=None, has_rules=False)
        assert calculate_prom_export_price(
            10000, "71106", resolver, self.NO_MARKUP) == 133.33

    def test_none_resolver_uses_25_percent_fallback(self):
        assert calculate_prom_export_price(
            10000, "71106", None, self.NO_MARKUP) == 133.33

    # ── Case 3: the generic markup must NOT silently replace the fallback ───
    def test_zero_default_markup_does_not_replace_fallback(self):
        resolver = self._Resolver(price=None)
        price = calculate_prom_export_price(
            10000, "999999", resolver, self.NO_MARKUP)
        assert price == 133.33
        assert price != 100.0  # markup 0 % would have produced this

    def test_smaller_default_markup_does_not_replace_fallback(self):
        resolver = self._Resolver(price=None)
        price = calculate_prom_export_price(
            10000, "999999", resolver, self.OTHER_MARKUP)
        assert price == 133.33
        assert price != 130.0  # markup 30 % would have produced this

    def test_fixed_markup_does_not_replace_fallback(self):
        resolver = self._Resolver(price=None)
        price = calculate_prom_export_price(10000, "999999", resolver, {
            "price_markup_type": "fixed",
            "price_markup_value": 10.0,
            "price_rounding": 0,
        })
        assert price == 133.33

    # ── Case 4: gross-up, not multiplication ───────────────────────────────
    def test_fallback_is_gross_up_not_multiplication(self):
        base = 10000  # 100.00 UAH
        price = calculate_prom_default_commission_price(base)
        assert price == 133.33
        assert price != 125.0  # cost * 1.25 would under-recover the commission

    def test_fallback_recovers_the_base_price_after_commission(self):
        base = 10000
        price = calculate_prom_default_commission_price(base)
        net = (Decimal(str(price)) * (Decimal("1") - Decimal("25") / Decimal("100")))
        assert abs(float(net) - 100.00) <= 0.01

    # ── Case 5: rounding / Decimal correctness ──────────────────────────────
    def test_fallback_rounds_to_whole_kopecks(self):
        # 10000 / 0.75 = 13333.333... -> 13333 kopecks -> 133.33 UAH
        assert calculate_prom_default_commission_price(10000) == 133.33

    def test_fallback_has_no_one_kopeck_float_drift(self):
        assert calculate_prom_default_commission_price(10001) == 133.35
        assert calculate_prom_default_commission_price(10002) == 133.36

    def test_fallback_accepts_string_prices(self):
        assert calculate_prom_default_commission_price("14706") == 196.08

    def test_fallback_accepts_comma_decimal_separator(self):
        assert calculate_prom_default_commission_price("14706,5") == 196.09

    def test_zero_and_negative_base_prices(self):
        assert calculate_prom_default_commission_price(0) == 0.0
        assert calculate_prom_default_commission_price(-1000) == 0.0

    def test_unmapped_reference_product(self):
        # Product 106566 with no Prom category: 147.06 / 0.75 = 196.08
        resolver = self._Resolver(price=None)
        assert calculate_prom_export_price(
            14706, None, resolver, self.NO_MARKUP) == 196.08

    # ── Regression guard: Rozetka must be untouched ────────────────────────
    def test_rozetka_still_uses_configured_markup_fallback(self):
        resolver = self._Resolver(price=None)
        assert calculate_rozetka_export_price(
            10000, None, resolver, self.OTHER_MARKUP) == 130.0

    def test_rozetka_still_uses_commission_when_rule_exists(self):
        resolver = self._Resolver(price=12195)
        assert calculate_rozetka_export_price(
            10000, "X", resolver, self.NO_MARKUP) == 121.95

    def test_prom_and_rozetka_fallbacks_deliberately_differ(self):
        resolver = self._Resolver(price=None)
        prom = calculate_prom_export_price(
            10000, "999999", resolver, self.OTHER_MARKUP)
        rozetka = calculate_rozetka_export_price(
            10000, "999999", resolver, self.OTHER_MARKUP)
        assert prom == 133.33
        assert rozetka == 130.0
        assert prom != rozetka

    # ── The fallback must be visible to the Prom payload applicator ─────────
    def test_apply_prom_export_settings_uses_fallback(self):
        from app.channels.export_settings import apply_prom_export_settings
        resolver = self._Resolver(price=None)
        payload = apply_prom_export_settings(
            {"price": 10000, "external_category_id": None},
            self.NO_MARKUP,
            resolver,
        )
        assert payload["export_price"] == 133.33
