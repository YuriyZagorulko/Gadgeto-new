"""Prom.ua export selection: persisted limit + selected internal categories.

Single source of truth for BOTH the admin preview and the real feed export,
so the number the UI shows can never drift from what the feed actually writes.

Storage: ``channel_settings`` (per-channel key/value, already used for
``price_markup_*``, ``export_suppliers``, ``prom_commission_mode``).  No
migration is required and no new table is introduced.

Content eligibility (active, visible, price > 0, published, accepted Prom
category mapping) decides whether an offer belongs in the catalogue.
``ELIGIBLE_PREDICATE`` adds ``in_stock`` and is what the export limit and the
admin «Товарів» count use, so unavailable cards do not consume that quota.
``select_product_ids`` then also keeps every content-eligible product that is
not ``in_stock``: the feed sends it with ``available="false"`` instead of
deleting an offer Prom already has.

Deterministic ordering is the existing canonical one: ``DISTINCT ON (p.id) ...
ORDER BY p.id`` (one row per product, lowest product id first).  Categories are
processed in their persisted selection order, so the same configuration always
produces the same set.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Sequence

# ── persisted settings ──────────────────────────────────────────────────────
KEY_LIMIT = "prom_export_limit"
KEY_CATEGORIES = "prom_export_categories"
DEFAULT_LIMIT = 10000
MAX_LIMIT = 1_000_000

# The exact export gates. Kept in ONE place so the feed, the category counts,
# the preview and ``select_product_ids`` can never drift apart.
#
# ``ccm.internal_category_id = pc.category_id`` is the existing Prom category
# semantics: a product must sit DIRECTLY in the category, descendants are not
# implied. This is preserved, not extended.
ELIGIBLE_JOINS = """
    FROM products p
    JOIN product_categories pc ON pc.product_id = p.id
    JOIN channel_category_mappings ccm
      ON ccm.internal_category_id = pc.category_id
     AND ccm.channel_id = %(channel_id)s
     AND ccm.status = 'accepted'
    JOIN channel_external_categories cec
      ON cec.channel_id = ccm.channel_id
     AND cec.external_id = ccm.external_category_id
     AND COALESCE(cec.taxonomy_kind, 'marketplace') = 'marketplace'
"""

# Canonical Prom export eligibility.
#
# PUBLISHED_STATUS / IN_STOCK_STATUS are exactly the two inputs that make
# ``app.channels.rozetka.payload.final_stock_quantity`` return > 0: a product is
# available iff it is PUBLISHED *and* its ``stock_status`` is ``in_stock``
# (DC-Link supplies no exact counts, so ``stock_qty`` is 0 for the whole
# catalogue and must never be the availability signal).
#
# Prom publishes ONLY purchasable offers, so a published-but-out-of-stock
# product is excluded from the real feed as well as from every count.
PUBLISHED_STATUS = "PUBLISHED"
IN_STOCK_STATUS = "in_stock"

# Base = everything a Prom offer needs, EXCEPT availability.
ELIGIBLE_BASE_PREDICATE = f"""
    p.is_active = TRUE
    AND p.is_visible = TRUE
    AND p.price > 0
    AND p.status = '{PUBLISHED_STATUS}'
"""

# Availability, expressed the same way ``final_stock_quantity`` does.
_IN_STOCK_CLAUSE = f"    AND p.stock_status = '{IN_STOCK_STATUS}'\n"

# Purchasable offers.  The export LIMIT and the admin "Товарів" count use
# this set, so out-of-stock cards do not push in-stock cards out of the quota.
ELIGIBLE_PREDICATE = f"{ELIGIBLE_BASE_PREDICATE}{_IN_STOCK_CLAUSE}"

# Diagnostic only: published but NOT necessarily available. Used solely to tell
# the user how many products they are deliberately NOT exporting. It must never
# be used to select products.
ELIGIBLE_PUBLISHED_PREDICATE = ELIGIBLE_BASE_PREDICATE

_GATES_FROM = f"{ELIGIBLE_JOINS}    WHERE{ELIGIBLE_PREDICATE}"

# One row per product, canonical category, canonical order.
_DISTINCT_PRODUCTS = f"""
    SELECT DISTINCT ON (p.id)
           p.id, p.sku, p.name, p.price, p.stock_qty, p.stock_status,
           p.status AS product_status,
           p.brand_id, b.name AS brand_name,
           ccm.external_category_id, cec.name AS category_name,
           pc.category_id
      FROM products p
      JOIN product_categories pc ON pc.product_id = p.id
      JOIN channel_category_mappings ccm
        ON ccm.internal_category_id = pc.category_id
       AND ccm.channel_id = %(channel_id)s
       AND ccm.status = 'accepted'
      JOIN channel_external_categories cec
        ON cec.channel_id = ccm.channel_id
       AND cec.external_id = ccm.external_category_id
       AND COALESCE(cec.taxonomy_kind, 'marketplace') = 'marketplace'
      LEFT JOIN brands b ON b.id = p.brand_id
     WHERE p.is_active = TRUE
       AND p.is_visible = TRUE
       AND p.price > 0
"""


def _sanitize_limit(value: Any) -> int:
    """Positive integer, falling back to the default for anything unusable."""
    try:
        limit = int(str(value).strip())
    except (TypeError, ValueError, AttributeError):
        return DEFAULT_LIMIT
    if limit < 1:
        return DEFAULT_LIMIT
    return min(limit, MAX_LIMIT)


def load_selection(cur, channel_id: int) -> Dict[str, Any]:
    """Load the persisted limit + ordered category selection for a channel.

    ``category_ids`` is EMPTY when nothing was ever configured, which means
    "no category restriction" — the pre-existing export behaviour, capped by
    the limit. It deliberately does NOT mean "export nothing".
    """
    cur.execute(
        "SELECT key, value FROM channel_settings "
        "WHERE channel_id = %s AND key = ANY(%s)",
        (channel_id, [KEY_LIMIT, KEY_CATEGORIES]),
    )
    stored = {r["key"]: r["value"] for r in cur.fetchall()}

    limit = _sanitize_limit(stored.get(KEY_LIMIT))

    raw = stored.get(KEY_CATEGORIES)
    category_ids: List[int] = []
    if raw:
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            parsed = []
        if isinstance(parsed, list):
            seen = set()
            for value in parsed:
                try:
                    cid = int(value)
                except (TypeError, ValueError):
                    continue
                if cid > 0 and cid not in seen:
                    seen.add(cid)
                    category_ids.append(cid)   # persisted order == export order
    return {"limit": limit, "category_ids": category_ids}


def save_selection(cur, channel_id: int, limit: Any,
                   category_ids: Sequence[Any]) -> None:
    """Persist limit + ordered category selection (idempotent upsert)."""
    clean_ids: List[int] = []
    seen = set()
    for value in (category_ids or []):
        try:
            cid = int(value)
        except (TypeError, ValueError):
            raise ValueError("Некоректний ідентифікатор категорії")
        if cid <= 0:
            raise ValueError("Некоректний ідентифікатор категорії")
        if cid not in seen:                     # duplicates are impossible
            seen.add(cid)
            clean_ids.append(cid)

    payload = [
        (KEY_LIMIT, str(_sanitize_limit(limit)), False),
        (KEY_CATEGORIES, json.dumps(clean_ids), False),
    ]
    for key, value, is_secret in payload:
        cur.execute(
            """INSERT INTO channel_settings
                   (channel_id, key, value, is_secret, created_at, updated_at)
               VALUES (%s, %s, %s, %s, NOW(), NOW())
               ON CONFLICT (channel_id, key)
               DO UPDATE SET value = EXCLUDED.value, updated_at = NOW()""",
            (channel_id, key, value, is_secret),
        )


def count_eligible_by_category(cur, channel_id: int,
                               category_ids: Sequence[int]) -> Dict[int, int]:
    """Eligible product count per internal category, using the export gates.

    Runs as database aggregation — no product rows are loaded into Python.
    """
    ids = list(dict.fromkeys(int(c) for c in (category_ids or [])))
    if not ids:
        return {}
    cur.execute(
        f"""SELECT t.category_id AS category_id, count(*) AS eligible
              FROM (SELECT DISTINCT ON (p.id) p.id, pc.category_id
                      {_GATES_FROM}
                        AND pc.category_id = ANY(%(ids)s)
                     ORDER BY p.id) t
             GROUP BY t.category_id""",
        {"channel_id": channel_id, "ids": ids},
    )
    return {int(r["category_id"]): int(r["eligible"]) for r in cur.fetchall()}


def count_eligible_total(cur, channel_id: int) -> int:
    """Total exportable products for the channel (no category restriction)."""
    cur.execute(
        f"""SELECT count(*) AS eligible
              FROM (SELECT DISTINCT ON (p.id) p.id
                      {_GATES_FROM}
                    ORDER BY p.id) t""",
        {"channel_id": channel_id},
    )
    return int(cur.fetchone()["eligible"])


# ── global category aggregation (the whole catalogue, never a page) ───────

# The category table orders by the single "Товарів" column, which is the
# export-eligible count aggregated over the COMPLETE product dataset.  The
# maximum is therefore the true maximum and can never be an artefact of which
# products happened to be on the current preview page.
def list_categories_global(
    cur, channel_id: int, *, search: str = "", selected_ids: Sequence[int] = (),
    page: int = 1, page_size: int = 25, direction: str = "desc",
    sort_by: str = "exportable",
) -> Dict[str, Any]:
    """Categories with two independent counts, aggregated globally.

    ONE query. Both counts are computed over the COMPLETE dataset and only
    then ordered, windowed and paginated — so a category that happens to sit
    outside the current page can still be the largest one when sorted.

    ``product_count`` ("Товарів")
        The canonical export-eligible count: published AND in stock, see
        ``ELIGIBLE_PREDICATE``.  This is exactly the population the Prom feed
        can publish, before the global export limit is applied.

    ``total_count`` ("Всего товарів")
        Informational only: how many products are assigned to the category at
        all, regardless of stock, publication, price or Prom mapping.  It can
        therefore be far larger than ``product_count`` (a parent category with
        no accepted mapping has a large total and zero exportable).  It MUST
        never influence which products are exported.

    Neither count is capped by the global export limit: the limit is applied
    later, per category, by :func:`allocate`.
    """
    # Whitelist BOTH the column and the direction so neither can ever be
    # interpolated from user input.
    sort_col = "total_count" if sort_by == "total" else "product_count"
    dir_sql = "ASC" if str(direction).lower() == "asc" else "DESC"
    page = max(1, int(page or 1))
    page_size = max(1, min(500, int(page_size or 25)))
    selected = [int(c) for c in dict.fromkeys(selected_ids or [])]

    params: Dict[str, Any] = {
        "channel_id": channel_id,
        "selected": selected,
        "page_size": page_size,
        "offset": (page - 1) * page_size,
    }
    search_sql = ""
    if search:
        params["search"] = f"%{search.strip()}%"
        search_sql = "    AND c.name ILIKE %(search)s"

    cur.execute(
        f"""WITH published AS (
                SELECT DISTINCT ON (p.id) p.id, pc.category_id, p.stock_status
                {ELIGIBLE_JOINS}
                WHERE{ELIGIBLE_PUBLISHED_PREDICATE}
                ORDER BY p.id
            ),
            counts AS (
                SELECT category_id,
                       count(*) FILTER (WHERE stock_status = '{IN_STOCK_STATUS}')
                           AS in_stock_count,
                       count(*) AS published_count
                  FROM published
                 GROUP BY category_id
            ),
            totals AS (
                -- Informational only: plain membership, with no status, stock,
                -- price or Prom-mapping filter. Covered by idx_pc_category.
                SELECT pc.category_id, count(DISTINCT pc.product_id) AS total_count
                  FROM product_categories pc
                 GROUP BY pc.category_id
            )
            SELECT c.id, c.name, c.parent_id, c.is_active,
                   COALESCE(cnts.in_stock_count, 0) AS product_count,
                   COALESCE(cnts.published_count, 0)
                     - COALESCE(cnts.in_stock_count, 0) AS out_of_stock_count,
                   COALESCE(tot.total_count, 0) AS total_count,
                   (c.id = ANY(%(selected)s)) AS is_selected,
                   count(*) OVER () AS total_categories
              FROM categories c
              LEFT JOIN counts cnts ON cnts.category_id = c.id
              LEFT JOIN totals tot ON tot.category_id = c.id
             WHERE c.is_active = TRUE
             {search_sql}
             ORDER BY is_selected DESC, {sort_col} {dir_sql},
                      c.name ASC, c.id ASC
             LIMIT %(page_size)s OFFSET %(offset)s""",
        params,
    )
    rows = cur.fetchall()
    if rows:
        total = int(rows[0]["total_categories"])
    else:
        # A page past the end returns no rows, so the window function cannot
        # supply the total. Fall back to a bounded COUNT over the same
        # filtered set, otherwise the pager would report "1 of 1".
        cur.execute(
            f"""SELECT count(*) AS n
                  FROM categories c
                 WHERE c.is_active = TRUE
                 {search_sql}""",
            params,
        )
        total = int(cur.fetchone()["n"])
    return {
        "items": [
            {
                "id": int(r["id"]),
                "parent_id": r["parent_id"],
                "name": r["name"],
                "product_count": int(r["product_count"]),
                "out_of_stock_count": int(r["out_of_stock_count"]),
                "total_count": int(r["total_count"]),
                "selected": bool(r["is_selected"]),
            }
            for r in rows
        ],
        "total_categories": total,
        "page": page,
        "page_size": page_size,
    }


def allocate(available: Dict[int, int], category_ids: Sequence[int],
             limit: int) -> Dict[int, int]:
    """Fill each category in selection order until the limit is exhausted.

    Returns {category_id: export_count}. The last category that does not fit is
    truncated to the remaining capacity, so the sum never exceeds ``limit``.
    """
    remaining = max(0, int(limit))
    out: Dict[int, int] = {}
    for cid in dict.fromkeys(int(c) for c in (category_ids or [])):
        if remaining <= 0:
            break
        want = int(available.get(cid, 0))
        take = min(want, remaining)
        if take <= 0:
            continue
        out[cid] = take
        remaining -= take
    return out


def build_preview(cur, channel_id: int) -> Dict[str, Any]:
    """Allocation preview. Same gates and same ordering as the real export."""
    selection = load_selection(cur, channel_id)
    limit = selection["limit"]
    category_ids = selection["category_ids"]

    if not category_ids:
        # No category selection => keep the established behaviour: every
        # eligible product, capped by the limit.
        total_available = count_eligible_total(cur, channel_id)
        return {
            "limit": limit,
            "total_available": total_available,
            "total_selected": min(total_available, limit),
            "truncated": total_available > limit,
            "categories": [],
        }

    available = count_eligible_by_category(cur, channel_id, category_ids)
    quotas = allocate(available, category_ids, limit)

    cur.execute(
        "SELECT id, name, parent_id, is_active FROM categories WHERE id = ANY(%s)",
        (list(dict.fromkeys(category_ids)),),
    )
    meta = {int(r["id"]): r for r in cur.fetchall()}

    rows = []
    for cid in category_ids:
        info = meta.get(cid)
        rows.append({
            "category_id": cid,
            "name": (info["name"] if info else f"#{cid}"),
            "path_exists": info is not None,
            "is_active": bool(info["is_active"]) if info else False,
            "available": int(available.get(cid, 0)),
            "export_count": int(quotas.get(cid, 0)),
        })

    total_available = sum(r["available"] for r in rows)
    total_selected = sum(r["export_count"] for r in rows)
    return {
        "limit": limit,
        "total_available": total_available,
        "total_selected": total_selected,
        "truncated": total_available > total_selected,
        "categories": rows,
    }


def published_unavailable_ids(cur, channel_id: int,
                             category_ids: Optional[Sequence[int]] = None,
                             ) -> List[int]:
    """Content-eligible products that are not ``in_stock``.

    They stay in the feed with ``available="false"``.  Products that fail
    publication, price, visibility or the accepted category mapping are not
    returned: absence of stock is not a reason to invent a new offer, and it
    is not a reason to drop one that already qualifies.
    """
    extra = ""
    params: Dict[str, Any] = {"channel_id": channel_id}
    if category_ids:
        extra = " AND pc.category_id = ANY(%(ids)s)"
        params["ids"] = [int(c) for c in dict.fromkeys(category_ids)]
    cur.execute(
        f"""SELECT DISTINCT p.id
            {ELIGIBLE_JOINS}
            WHERE{ELIGIBLE_PUBLISHED_PREDICATE}
              AND p.stock_status <> '{IN_STOCK_STATUS}'
              {extra}
            ORDER BY p.id""",
        params,
    )
    return [int(r["id"]) for r in cur.fetchall()]


def _with_published_unavailable(cur, channel_id: int, selected: List[int],
                                category_ids: Optional[Sequence[int]],
                                ) -> List[int]:
    extra = published_unavailable_ids(cur, channel_id, category_ids)
    return sorted(set(selected) | set(extra))


def select_product_ids(cur, channel_id: int) -> List[int]:
    """The exact product ids the feed will export, in canonical order.

    With no category selection this is every eligible product capped at the
    limit (existing behaviour). With a selection it is the per-category quota
    allocation, still ordered by product id. The LIMIT is applied in SQL.
    """
    selection = load_selection(cur, channel_id)
    limit = selection["limit"]
    category_ids = selection["category_ids"]

    if not category_ids:
        cur.execute(
            f"""SELECT t.id
                  FROM (SELECT DISTINCT ON (p.id) p.id
                          {_GATES_FROM}
                        ORDER BY p.id) t
                 ORDER BY t.id
                 LIMIT %(limit)s""",
            {"channel_id": channel_id, "limit": limit},
        )
        selected = [int(r["id"]) for r in cur.fetchall()]
        return _with_published_unavailable(cur, channel_id, selected, None)

    available = count_eligible_by_category(cur, channel_id, category_ids)
    quotas = allocate(available, category_ids, limit)
    if not quotas:
        return _with_published_unavailable(cur, channel_id, [], category_ids)

    quota_rows = ", ".join(["(%s::int, %s::int)"] * len(quotas))
    values: List[Any] = []
    for cid, quota in quotas.items():
        values.extend([cid, quota])
    # The WITH ... VALUES clause precedes the SELECT in the statement text, so its
    # placeholders bind BEFORE the channel_id placeholder.
    params: List[Any] = [*values, channel_id]
    cur.execute(
        f"""WITH quota(category_id, quota) AS (VALUES {quota_rows})
            SELECT t.id
              FROM (SELECT DISTINCT ON (p.id)
                           p.id, pc.category_id,
                           ROW_NUMBER() OVER (
                               PARTITION BY pc.category_id ORDER BY p.id) AS rn
                      FROM products p
                      JOIN product_categories pc ON pc.product_id = p.id
                      JOIN channel_category_mappings ccm
                        ON ccm.internal_category_id = pc.category_id
                       AND ccm.channel_id = %s
                       AND ccm.status = 'accepted'
                      JOIN channel_external_categories cec
                        ON cec.channel_id = ccm.channel_id
                       AND cec.external_id = ccm.external_category_id
                       AND COALESCE(cec.taxonomy_kind, 'marketplace') = 'marketplace'
                     WHERE p.is_active = TRUE
                       AND p.is_visible = TRUE
                       AND p.price > 0
                       AND p.status = 'PUBLISHED'
                       AND p.stock_status = 'in_stock'
                     ORDER BY p.id) t
              JOIN quota q ON q.category_id = t.category_id
             WHERE t.rn <= q.quota
             ORDER BY t.id""",
        params,
    )
    selected = [int(r["id"]) for r in cur.fetchall()]
    return _with_published_unavailable(
        cur, channel_id, selected, category_ids,
    )
