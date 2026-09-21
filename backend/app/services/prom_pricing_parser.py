"""Prom.ua commission Excel parser.

Parses the Prom.ua commission XLSX (the file downloaded from the Prom.ua
seller cabinet, e.g. «Комісія Prom.xlsx»).

The real document contains TWO sheets that share the same category columns:

  * «Категорії з комісією за замовле…» — commission PERCENTAGES for the four
    seller modes, stored as FRACTIONS (``0.0931`` == 9.31 %);
  * «Категорії з комісією за перехід» — the same four modes expressed in
    HRYVNIA (headers end with «, грн») for ad-block transitions.  These are
    money amounts, NOT percentages, and must never be imported as a rate.

Only the percentage sheet is used.  A column is accepted only when its header
matches one of the four mode labels EXACTLY (after whitespace normalisation),
so the «…, грн» columns of the second sheet can never be mistaken for rates.
The sheet itself is detected structurally (the first sheet carrying a usable
header row), so sheet names/order/content are not relied upon.

Commission modes (Prom.ua): «Економ», «Єдина» (default), «Більше продажів»,
«Турбо».  The admin UI select stores the chosen mode in the channel settings
(``channel_settings.prom_commission_mode``) and sends it with the upload; the
parser materialises the matching column into ``commission_percent`` rows.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

import openpyxl

logger = logging.getLogger("prom_pricing.parser")

# ── Commission modes ─────────────────────────────────────────────────────────

MODE_ECONOM = "econom"
MODE_UNIFIED = "unified"
MODE_MORE_SALES = "more_sales"
MODE_TURBO = "turbo"

#: Mode key -> exact Prom.ua column header (percentage sheet).
COMMISSION_MODES: dict[str, str] = {
    MODE_ECONOM: "Комісія для режиму «Економ»",
    MODE_UNIFIED: "Єдина комісія",
    MODE_MORE_SALES: "Комісія для «Більше продажів»",
    MODE_TURBO: "Комісія для «Турбо»",
}

#: Ordered mode keys — the order shown in the admin select.
COMMISSION_MODE_ORDER: tuple[str, ...] = (
    MODE_ECONOM, MODE_UNIFIED, MODE_MORE_SALES, MODE_TURBO,
)

#: Prom.ua default: sellers work on the single («Єдина») commission mode.
DEFAULT_COMMISSION_MODE = MODE_UNIFIED

#: Human-readable labels (UI parity with the source document).
COMMISSION_MODE_LABELS: dict[str, str] = {
    MODE_ECONOM: "Комісія для режиму «Економ»",
    MODE_UNIFIED: "Єдина комісія",
    MODE_MORE_SALES: "Комісія для «Більше продажів»",
    MODE_TURBO: "Комісія для «Турбо»",
}

HEADER_MODE_BY_LABEL: dict[str, str] = {
    label: mode for mode, label in COMMISSION_MODES.items()
}

ID_HEADER = "ID категорії"
NAME_HEADER = "Категорія"

# Maximum accepted commission percentage (parity with the Rozetka parser).
MAX_COMMISSION = 99.0


def is_valid_commission_mode(mode: Optional[str]) -> bool:
    """True when `mode` is one of the four supported Prom.ua modes."""
    return bool(mode) and mode in COMMISSION_MODES


def mode_label(mode: str) -> str:
    """Human-readable label for a mode key (falls back to the key itself)."""
    return COMMISSION_MODE_LABELS.get(mode, mode)


def _normalize_header(value) -> str:
    """Normalize a header cell for exact comparison (whitespace/soft hyphen)."""
    if value is None:
        return ""
    return " ".join(str(value).replace("\u00ad", "").split())


def _normalize_category_id(value) -> str:
    """Normalize a supplier category ID to its canonical string form.

    The Prom.ua file stores IDs as ints (``2049``) and strings
    (``'12070905'``) in the same column; floats (``2049.0``) appear when Excel
    reads a numeric cell — all three must produce ``'2049'``.
    """
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if float(value).is_integer() else str(value).strip()
    return str(value).strip()


def _to_percent(value) -> Optional[float]:
    """Convert a Prom.ua commission cell to a percentage.

    Prom.ua publishes commission rates as FRACTIONS (``0.0931`` == 9.31 %), so
    a value in ``(0, 1]`` is scaled by 100.  A value above 1 is already a
    percentage (e.g. ``9.31`` == 9.31 %).  Returns None for non-numeric cells.
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return number
    if number <= 1:
        return number * 100.0
    return number


@dataclass
class PricingRuleRow:
    """One parsed Prom.ua category commission row."""

    row_number: int = 0
    external_category_id: str = ""
    category_name: str = ""
    commission_percent: float = 0.0
    errors: list[str] = field(default_factory=list)

    @property
    def valid(self) -> bool:
        return len(self.errors) == 0


@dataclass
class ParseResult:
    """Result of parsing a Prom.ua commission file."""

    commission_mode: str = DEFAULT_COMMISSION_MODE
    sheet_name: Optional[str] = None
    header_row: Optional[int] = None
    rows: list[PricingRuleRow] = field(default_factory=list)
    invalid: list[PricingRuleRow] = field(default_factory=list)
    duplicates: int = 0
    total_rows: int = 0
    unique_categories: set[str] = field(default_factory=set)
    errors: list[str] = field(default_factory=list)


def _find_header(ws, mode: str) -> Optional[tuple[int, int, Optional[int], int]]:
    """Find (header_row, id_col, name_col, mode_col) in a worksheet.

    A sheet is usable only when it carries the category ID header AND the exact
    percentage header of the requested mode.  The «…, грн» money sheet of the
    same document therefore never matches.
    """
    mode_header = COMMISSION_MODES[mode]
    for row_index, row in enumerate(ws.iter_rows(values_only=True), start=1):
        normalized = [_normalize_header(cell) for cell in row]
        id_col = next(
            (i for i, cell in enumerate(normalized) if cell == ID_HEADER), None)
        if id_col is None:
            continue
        mode_col = next(
            (i for i, cell in enumerate(normalized) if cell == mode_header), None)
        if mode_col is None:
            continue
        name_col = next(
            (i for i, cell in enumerate(normalized) if cell == NAME_HEADER), None)
        return row_index, id_col, name_col, mode_col
    return None


def parse_prom_pricing(filepath: str,
                       commission_mode: str = DEFAULT_COMMISSION_MODE) -> ParseResult:
    """Parse the Prom.ua commission XLSX for ONE commission mode.

    Args:
        filepath: Path to the .xlsx document.
        commission_mode: One of ``COMMISSION_MODES`` — the column materialised
            into ``commission_percent`` (default: «Єдина комісія»).

    Returns:
        ParseResult with valid rows, invalid rows, duplicates and stats.
    """
    result = ParseResult(commission_mode=commission_mode)

    if not is_valid_commission_mode(commission_mode):
        result.errors.append(
            f"Невідомий режим комісії: {commission_mode!r}. "
            f"Доступні: {', '.join(COMMISSION_MODE_ORDER)}")
        return result

    try:
        wb = openpyxl.load_workbook(filepath, data_only=True)
    except Exception as exc:
        result.errors.append(f"Не вдалося відкрити файл: {exc}")
        return result

    found = None
    for ws in wb.worksheets:
        located = _find_header(ws, commission_mode)
        if located is not None:
            found = (ws, *located)
            break

    if found is None:
        result.errors.append(
            "Не знайдено аркуш із комісіями за замовленням: потрібні колонки "
            f"'{ID_HEADER}' та '{COMMISSION_MODES[commission_mode]}' "
            "(аркуш із комісією за перехід у грн не використовується)")
        return result

    ws, header_row, id_col, name_col, mode_col = found
    result.sheet_name = ws.title
    result.header_row = header_row

    seen_categories: set[str] = set()
    last_category_id = ""
    last_category_name = ""

    for row_number, row in enumerate(
            ws.iter_rows(min_row=header_row + 1, values_only=True),
            start=header_row + 1):
        raw_id = row[id_col] if id_col < len(row) else None
        raw_name = (row[name_col]
                    if name_col is not None and name_col < len(row) else None)
        raw_commission = row[mode_col] if mode_col < len(row) else None

        category_id = _normalize_category_id(raw_id)
        commission_value = _to_percent(raw_commission)

        # Fully blank tail/section rows carry neither an ID nor a rate.
        if not category_id and commission_value is None:
            continue

        result.total_rows += 1
        rule = PricingRuleRow(row_number=row_number)

        if category_id:
            last_category_id = category_id
            last_category_name = str(raw_name or "").strip()
            rule.external_category_id = category_id
            rule.category_name = last_category_name
        else:
            # Merged-cell layout: the ID belongs to the group above.
            rule.external_category_id = last_category_id
            rule.category_name = last_category_name
            rule.errors.append("Відсутній ID категорії")

        if commission_value is None:
            rule.errors.append("Відсутній відсоток комісії")
        elif commission_value <= 0 or commission_value > MAX_COMMISSION:
            rule.errors.append(
                f"Комісія {commission_value:g}% поза допустимим діапазоном")
        else:
            rule.commission_percent = round(float(commission_value), 6)

        if rule.valid and rule.external_category_id in seen_categories:
            result.duplicates += 1
            rule.errors.append("Дублікат правила")
            result.invalid.append(rule)
            continue

        if rule.valid:
            seen_categories.add(rule.external_category_id)
            result.rows.append(rule)
            result.unique_categories.add(rule.external_category_id)
        else:
            result.invalid.append(rule)

    if not result.rows and not result.errors:
        result.errors.append(
            "Файл не містить жодного рядка з комісією для обраного режиму")

    return result
