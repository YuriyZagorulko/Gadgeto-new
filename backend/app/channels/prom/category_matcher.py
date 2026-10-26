"""Prom.ua category auto-matcher.

For each active local category (with in-stock products), searches for a
matching Prom.ua external category by name (exact + fuzzy), and records
candidate mappings as ``pending`` in channel_category_mappings.

Uses Rozetka external category names as a secondary hint for matching.
"""

import logging
from difflib import SequenceMatcher
from typing import Optional

import psycopg2
import psycopg2.extras

from app.core.db_connect import DB

logger = logging.getLogger("prom.matcher")

PROM_CHANNEL_ID = 2

# Minimum similarity ratio for fuzzy name matching
_MIN_SIMILARITY = 0.7

# Confidence tiers
_EXACT_CONFIDENCE = 1.0
_HIGH_CONFIDENCE = 0.9
_MEDIUM_CONFIDENCE = 0.75
_LOW_CONFIDENCE = 0.6


def run_auto_match(
    channel_id: int = PROM_CHANNEL_ID,
    min_products: int = 1,
) -> dict:
    """Auto-match active local categories to Prom.ua external categories.

    Args:
        channel_id: Target channel (default=2 for Prom.ua).
        min_products: Minimum number of products a category must have.

    Returns:
        Stats dict with matched_count, skipped_count, errors.
    """
    conn = psycopg2.connect(DB)
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        local_cats = _load_local_categories(cur, min_products)
        prom_cats = _load_prom_categories(cur, channel_id)
        rozetka_hints = _load_rozetka_hints(cur)

        if not prom_cats:
            logger.warning("No Prom.ua external categories found — run taxonomy refresh first")
            return {"matched": 0, "skipped": 0, "total_local": len(local_cats)}

        matched = 0
        skipped = 0
        already_mapped = _load_existing_mappings(cur, channel_id)

        for local_id, local_name in local_cats:
            if local_id in already_mapped:
                skipped += 1
                continue

            best = _find_best_match(local_name, prom_cats, rozetka_hints, local_id=local_id)
            if best is None:
                skipped += 1
                continue

            ext_id, ext_name, confidence = best
            _insert_mapping(cur, channel_id, local_id, ext_id, ext_name, confidence)
            matched += 1

        conn.commit()
        return {
            "matched": matched,
            "skipped": skipped,
            "total_local": len(local_cats),
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def _load_local_categories(cur, min_products: int) -> list[tuple[int, str]]:
    """Return (id, name) for active categories with in-stock products."""
    cur.execute(
        """SELECT c.id, c.name
           FROM categories c
           JOIN product_categories pc ON pc.category_id = c.id
           JOIN products p ON p.id = pc.product_id
           WHERE p.is_active = TRUE
             AND p.price > 0
             AND p.stock_status = 'in_stock'
             AND c.is_active = TRUE
           GROUP BY c.id, c.name
           HAVING COUNT(DISTINCT p.id) >= %s
           ORDER BY COUNT(DISTINCT p.id) DESC""",
        (min_products,),
    )
    return [(r["id"], r["name"].strip()) for r in cur.fetchall()]


def _load_prom_categories(cur, channel_id: int) -> dict[str, str]:
    """Return {external_id: name} for the channel."""
    cur.execute(
        "SELECT external_id, name FROM channel_external_categories "
        "WHERE channel_id = %s AND COALESCE(taxonomy_kind, 'marketplace') = 'marketplace'",
        (channel_id,),
    )
    return {r["external_id"]: r["name"].strip() for r in cur.fetchall()}


def _load_rozetka_hints(cur) -> dict[str, str]:
    """Return {internal_category_id: rozetka_external_name} for rozetka mappings.

    This provides the Rozetka external category name as a search hint.
    """
    cur.execute(
        """SELECT ccm.internal_category_id, cec.name AS ext_name
           FROM channel_category_mappings ccm
           JOIN channel_external_categories cec
             ON cec.channel_id = ccm.channel_id
            AND cec.external_id = ccm.external_category_id
           WHERE ccm.channel_id = 1 AND ccm.status = 'accepted'""",
    )
    return {str(r["internal_category_id"]): r["ext_name"].strip() for r in cur.fetchall()}


def _load_existing_mappings(cur, channel_id: int) -> set[int]:
    """Return set of internal_category_ids already mapped for this channel."""
    cur.execute(
        "SELECT internal_category_id FROM channel_category_mappings WHERE channel_id = %s",
        (channel_id,),
    )
    return {r["internal_category_id"] for r in cur.fetchall()}


def _find_best_match(
    local_name: str,
    prom_cats: dict[str, str],
    rozetka_hints: dict[str, str],
    local_id: Optional[int] = None,
) -> Optional[tuple[str, str, float]]:
    """Find the best Prom.ua category match for a local category name.

    Strategy:
    1. Exact match by name -> confidence 1.0
    2. Rozetka hint match (use Rozetka external name to search Prom) -> high confidence
    3. Substring match (one name contains the other) -> medium confidence
    4. Fuzzy similarity -> low confidence
    """
    local_lower = local_name.lower().strip()

    # 1. Exact match
    for ext_id, ext_name in prom_cats.items():
        if ext_name.lower().strip() == local_lower:
            return (ext_id, ext_name, _EXACT_CONFIDENCE)

    # 2. Try Rozetka hint
    hint = rozetka_hints.get(local_id) if local_id else None
    if hint:
        hint_lower = hint.lower().strip()
        for ext_id, ext_name in prom_cats.items():
            if ext_name.lower().strip() == hint_lower:
                return (ext_id, ext_name, _HIGH_CONFIDENCE)
            # Rozetka hint contains Prom name or vice versa
            if hint_lower in ext_name.lower() or ext_name.lower() in hint_lower:
                return (ext_id, ext_name, _MEDIUM_CONFIDENCE)

    # 3. Substring match (local name contains prom name or vice versa)
    for ext_id, ext_name in prom_cats.items():
        ext_lower = ext_name.lower().strip()
        if len(local_lower) >= 4 and len(ext_lower) >= 4:
            if local_lower in ext_lower or ext_lower in local_lower:
                return (ext_id, ext_name, _MEDIUM_CONFIDENCE)

    # 4. Fuzzy similarity for short names
    for ext_id, ext_name in prom_cats.items():
        ext_lower = ext_name.lower().strip()
        ratio = SequenceMatcher(None, local_lower, ext_lower).ratio()
        if ratio >= _MIN_SIMILARITY:
            return (ext_id, ext_name, round(ratio * _LOW_CONFIDENCE, 2))

    # Try Rozetka hint again with fuzzy matching
    if hint:
        hint_lower = hint.lower().strip()
        for ext_id, ext_name in prom_cats.items():
            ext_lower = ext_name.lower().strip()
            ratio = SequenceMatcher(None, hint_lower, ext_lower).ratio()
            if ratio >= _MIN_SIMILARITY:
                return (ext_id, ext_name, round(ratio * _LOW_CONFIDENCE, 2))

    return None


def _insert_mapping(
    cur,
    channel_id: int,
    internal_category_id: int,
    external_category_id: str,
    external_category_name: str,
    confidence: float,
) -> None:
    """Insert a pending mapping candidate."""
    cur.execute(
        """INSERT INTO channel_category_mappings
               (channel_id, internal_category_id, external_category_id,
                external_category_name, status, confidence, source,
                created_at, updated_at)
           VALUES (%s, %s, %s, %s, 'pending', %s, 'auto_matcher', NOW(), NOW())
           ON CONFLICT (channel_id, internal_category_id)
           DO UPDATE SET
               external_category_id = EXCLUDED.external_category_id,
               external_category_name = EXCLUDED.external_category_name,
               status = EXCLUDED.status,
               confidence = EXCLUDED.confidence,
               source = EXCLUDED.source,
               updated_at = NOW()""",
        (channel_id, internal_category_id, external_category_id,
         external_category_name, confidence),
    )


__all__ = ["run_auto_match", "_find_best_match"]
