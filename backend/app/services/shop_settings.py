"""Shop settings shared by the public API and the admin API.

The ``min_order_amount`` setting stores the minimum order sum in UAH as a
string (e.g. ``"500"`` or ``"499.99"``). The value ``"0"``, an empty/invalid
value or a missing row means the restriction is disabled. All arithmetic uses
Decimal or integer kopiykas — never float.
"""
from __future__ import annotations

import re
from decimal import Decimal, ROUND_HALF_UP

MIN_ORDER_AMOUNT_KEY = "min_order_amount"

# Non-negative UAH amount with at most two decimal places.
_UAH_RE = re.compile(r"^\d+(\.\d{1,2})?$")


def parse_min_order_amount_uah(raw) -> Decimal | None:
    """Parse a stored setting value into UAH.

    Returns None when the restriction is disabled: missing/empty/zero value,
    or an invalid value (negative, non-numeric, more than two decimals) — an
    invalid stored value never blocks checkout.
    """
    if raw is None:
        return None
    s = str(raw).strip()
    if not s or not _UAH_RE.match(s):
        return None
    amount = Decimal(s)
    if amount <= 0:
        return None
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def min_order_amount_to_kop(amount: Decimal | None) -> int:
    """UAH Decimal -> integer kopiykas (0 = disabled)."""
    if amount is None:
        return 0
    return int((amount * 100).to_integral_exact())


def read_min_order_amount_uah(cur) -> Decimal | None:
    """Read ``min_order_amount`` using an existing cursor; None = disabled."""
    cur.execute("SELECT value FROM settings WHERE key = %s", (MIN_ORDER_AMOUNT_KEY,))
    row = cur.fetchone()
    if not row:
        return None
    return parse_min_order_amount_uah(row["value"])


def validate_min_order_amount_value(value) -> str:
    """Validate an admin-provided ``min_order_amount`` value (UAH string).

    Returns the normalized (trimmed) string. Raises ValueError with a
    Ukrainian message on empty / negative / non-numeric input or on more
    than two decimal places.
    """
    s = (value or "").strip()
    if not s:
        raise ValueError("Введіть мінімальну суму замовлення (0 — вимкнути обмеження)")
    if not _UAH_RE.match(s):
        raise ValueError("Лише додатне число або 0, максимум 2 знаки після коми")
    return s