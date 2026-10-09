"""Category-level marketplace fallback commission policy.

A channel's export price normally comes from the ACTIVE commission import of that
marketplace, resolved through the real category hierarchy
(``exact -> parent -> ... -> root``).

That model is not enough for categories whose mapping is *uncertain*: such a
category may still resolve to a plausible-looking rate (e.g. 10 %) inherited from
a parent, and silently exporting at that rate defeats the whole point of marking
the category uncertain.

This module provides the missing, **auditable** layer:

    channel_category_fallback_policies(channel_id, internal_category_id,
                                       fallback_percent, reason, ...)

A policy row means: "for THIS channel and THIS internal category, price with THIS
percentage, regardless of what the resolver returns."  It is:

* **channel-scoped** — a Rozetka policy never affects Prom.ua or Google;
* **category-scoped** — no product-level overrides, by design;
* **persistent and traceable** — reason and audit reference are stored, so the
  decision can be reviewed later;
* **never a mapping** — a policy does not satisfy the external-category
  requirement.  A product whose category has no ``external_category_id`` still
  fails validation and stays out of the export.

**Important**: The ``reason`` field determines whether a policy is *active*.  Only
``WRONG_MAPPING_UNRESOLVED``, ``NO_SAFE_CATEGORY``, ``SPLIT_REQUIRED``, and
``MEDIUM_CONFIDENCE`` are active fallback reasons.  ``ACCEPTED_ROZETKA_MAPPING``
is audit/traceability-only and must NOT activate fallback.
"""

from __future__ import annotations

import logging
from typing import Iterable, Optional

logger = logging.getLogger("fallback_policy")

#: Reason codes recorded on policy rows (kept small and stable for auditing).
#: Only the following reasons are *active* fallback reasons.  ACCEPTED_ROZETKA_MAPPING
#: is audit/traceability-only and must NOT activate fallback.
REASON_ACTIVE_FALLBACK = frozenset({
    "WRONG_MAPPING_UNRESOLVED",
    "NO_SAFE_CATEGORY",
    "SPLIT_REQUIRED",
    "MEDIUM_CONFIDENCE",
})

REASON_ACCEPTED_ROZETKA_MAPPING = "ACCEPTED_ROZETKA_MAPPING"

VALID_REASONS = frozenset({
    REASON_ACCEPTED_ROZETKA_MAPPING,
    *REASON_ACTIVE_FALLBACK,
})


def load_fallback_policies(cur, channel_id: int) -> dict:
    """Return ``{internal_category_id: (fallback_percent, reason)}`` for one channel.

    Returns an empty dict when the table is absent (fresh database before the
    migration) so pricing degrades to the channel default instead of crashing.

    Note: psycopg2 returns rows as tuples, so we index by position rather than
    by name to avoid ``TypeError`` when ``cur.description`` is absent.
    """
    if cur is None or not hasattr(cur, "execute"):
        return {}
    try:
        cur.execute(
            """
            SELECT internal_category_id, fallback_percent, reason
              FROM channel_category_fallback_policies
             WHERE channel_id = %s
            """,
            (channel_id,),
        )
        result = {}
        for r in cur.fetchall():
            cid = int(r[0])
            pct = float(r[1])
            reason = r[2]
            result[cid] = (pct, reason)
        return result
    except Exception as exc:  # table missing / connection error
        logger.warning("fallback policies unavailable for channel %s: %s",
                       channel_id, exc)
        return {}


def resolve_fallback_percent(policies, internal_category_ids) -> Optional[float]:
    """Pick the fallback rate for a product from its internal categories.

    The ``reason`` field determines whether a policy is *active*.  Only the
    following reasons are active fallback reasons:

    * ``WRONG_MAPPING_UNRESOLVED`` — category had wrong mapping, fallback applies
    * ``NO_SAFE_CATEGORY`` — no confirmed category, conservative fallback
    * ``SPLIT_REQUIRED`` — mixed category, split not yet applied, fallback applies
    * ``MEDIUM_CONFIDENCE`` — category uncertain, fallback applies

    ``ACCEPTED_ROZETKA_MAPPING`` is audit/traceability-only and must NOT
    activate fallback, even though a ``fallback_percent`` value is stored.

    The **most conservative** (highest) **active** percentage wins, so a product
    never escapes the policy because one of its categories happens to have a
    lower effective commission or an ACCEPTED_ROZETKA_MAPPING entry.

    Args:
        policies: mapping produced by :func:`load_fallback_policies`.
            Values are ``(fallback_percent, reason)`` tuples.
        internal_category_ids: the product's internal category ids.

    Returns:
        The applicable percentage, or ``None`` when no active policy applies.
    """
    if not policies or not internal_category_ids:
        return None
    best: Optional[float] = None
    for cid in internal_category_ids:
        try:
            entry = policies.get(int(cid))
        except (TypeError, ValueError):
            continue
        if entry is None:
            continue
        pct, reason = entry
        # Skip ACCEPTED_ROZETKA_MAPPING — audit/traceability only
        if reason == REASON_ACCEPTED_ROZETKA_MAPPING:
            continue
        # Only active reasons produce a fallback
        if reason not in REASON_ACTIVE_FALLBACK:
            continue
        if pct is not None and (best is None or pct > best):
            best = pct
    return best
