"""Prom.ua pricing/commission resolver.

Commission is Prom.ua's share of the selling price, so the export price uses
the SAME semantics as Rozetka:

    export_price = cost / (1 - commission_decimal)

The rate is taken from the ACTIVE Prom.ua commission import
(``prom_category_pricing_rules`` joined with
``prom_pricing_imports.is_active = true``).  That rule set was materialised
from the commission mode selected on the admin page («Основні» → завантаження
комісій), therefore the resolver always prices with the currently selected
Prom.ua mode — «Єдина комісія» by default.

Category matching is deliberately shared with the Rozetka resolver (same
algorithm, no duplicated/diverging logic):

    exact category → parent → grandparent → … → root → None

A category without a rule (and without a mapped ancestor) resolves to None so
the caller falls back to the configured default markup.  Nothing is invented:
with no active import the resolver reports ``has_rules = False`` and never
adjusts a price.
"""

from __future__ import annotations

import logging
from typing import Optional

from app.services.rozetka_pricing import PricingRule, RozetkaPricingResolver

logger = logging.getLogger("prom_pricing.resolver")

#: ``channel_settings`` key holding the selected Prom.ua commission mode.
COMMISSION_MODE_SETTING_KEY = "prom_commission_mode"


class PromPricingResolver(RozetkaPricingResolver):
    """Resolves the Prom.ua commission rule for a category.

    API mirrors the Rozetka resolver:
      ``has_rules``          — whether any Prom.ua rules are loaded;
      ``resolve(ext_cat_id, base_kopecks, brand)``
                             — best matching PricingRule or None;
      ``calculate_export_price(ext_cat_id, base_kopecks, brand)``
                             — commission-adjusted price in kopecks or None.

    The resolver is constructible without a database cursor (infrastructure /
    unit-test usage): in that case it holds no rules and never modifies a
    price.
    """

    def __init__(self, cur=None, channel_id: int = 0) -> None:
        self._cur = cur
        self.channel_id = channel_id
        self._rules: list[PricingRule] = []
        # {external_category_id: parent_external_id}
        self._parents: dict[str, Optional[str]] = {}
        if cur is None or not hasattr(cur, "execute"):
            return
        self._load(cur, channel_id)

    def _load(self, cur, channel_id: int) -> None:
        """Load the active Prom.ua commission rules + category hierarchy."""
        cur.execute("""
            SELECT r.external_category_id, r.commission_percent
            FROM prom_category_pricing_rules r
            JOIN prom_pricing_imports i ON i.id = r.import_id
            WHERE i.is_active = true
            ORDER BY r.external_category_id
        """)
        for row in cur.fetchall():
            self._rules.append(PricingRule(
                external_category_id=str(row["external_category_id"]),
                commission_percent=float(row["commission_percent"]),
            ))

        # Prom.ua category hierarchy (channel_external_categories) so a child
        # category without its own rate inherits the nearest mapped ancestor.
        cur.execute("""
            SELECT external_id, parent_external_id
            FROM channel_external_categories
            WHERE channel_id = %s
        """, (channel_id,))
        for row in cur.fetchall():
            self._parents[row["external_id"]] = row["parent_external_id"]
