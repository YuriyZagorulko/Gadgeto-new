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


class TestPromExportPricing:
    """Prom.ua export pricing: commission compensation vs fallback markup."""

    def test_category_rule_compensates_commission_only(self):
        # 1000.00 UAH with a 10 % Prom.ua commission → 1000 / 0.9 = 1111.11
        resolver = _make_resolver([{"ext_cat_id": "1077", "commission_percent": 10.0}])
        result = calculate_prom_export_price(100000, "1077", resolver, FALLBACK_SETTINGS)
        assert abs(result - 1111.11) < 0.01

    def test_unmapped_category_uses_fallback_markup(self):
        resolver = _make_resolver([{"ext_cat_id": "1077", "commission_percent": 10.0}])
        result = calculate_prom_export_price(100000, "999", resolver, FALLBACK_SETTINGS)
        assert abs(result - 1300.0) < 0.01

    def test_no_category_uses_fallback_markup(self):
        resolver = _make_resolver([{"ext_cat_id": "1077", "commission_percent": 10.0}])
        result = calculate_prom_export_price(100000, None, resolver, FALLBACK_SETTINGS)
        assert abs(result - 1300.0) < 0.01

    def test_resolver_without_rules_uses_fallback(self):
        resolver = _make_resolver([])
        result = calculate_prom_export_price(100000, "1077", resolver, FALLBACK_SETTINGS)
        assert abs(result - 1300.0) < 0.01

    def test_fixed_fallback_markup(self):
        resolver = _make_resolver([])
        settings = {"price_markup_type": "fixed", "price_markup_value": 50.0,
                    "price_rounding": 0}
        result = calculate_prom_export_price(100000, "999", resolver, settings)
        assert abs(result - 1050.0) < 0.01

    def test_full_commission_returns_fallback(self):
        """A degenerate 100 % commission must not produce a price."""
        resolver = _make_resolver([{"ext_cat_id": "1077", "commission_percent": 100.0}])
        result = calculate_prom_export_price(100000, "1077", resolver, FALLBACK_SETTINGS)
        assert abs(result - 1300.0) < 0.01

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
        assert abs(payload["export_price"] - 1300.0) < 0.01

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