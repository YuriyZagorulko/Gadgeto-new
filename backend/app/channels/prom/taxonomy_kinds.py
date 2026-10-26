"""Prom.ua external category kinds stored in ``channel_external_categories``."""

from __future__ import annotations

#: Marketplace portal category (YML ``categoryId`` / ``portal_category_id``).
TAXONOMY_KIND_MARKETPLACE = "marketplace"

#: Seller cabinet product group from Public API ``GET /groups/list``.
TAXONOMY_KIND_SELLER_GROUP = "seller_group"

#: SQL fragment — append after ``channel_external_categories`` join alias ``cec``.
MARKETPLACE_CEC_FILTER = (
    " AND COALESCE(cec.taxonomy_kind, 'marketplace') = 'marketplace'"
)

__all__ = [
    "MARKETPLACE_CEC_FILTER",
    "TAXONOMY_KIND_MARKETPLACE",
    "TAXONOMY_KIND_SELLER_GROUP",
]
