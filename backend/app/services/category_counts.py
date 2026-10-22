"""Live category product counts — the single source of truth for "how many
products does this category actually show?".

Background (Phase 4 audit)
-------------------------
``categories.product_count`` is a **stored integer column with no writer in the
application**. It is legacy WordPress-import data and is wrong in both
directions:

* it is *direct-assignment only*, so every parent reads 0
  (``komplektuyuchi`` stores 0 but shows 1,578 products);
* it is *stale*, so it can also overcount (``monitory-2`` stores 54 but shows 0).

It must never be treated as authoritative. Everything in this module is computed
live from ``product_categories`` + ``products`` and never reads that column.

Product eligibility
-------------------
A product is eligible to appear on a category page when **both**:

* ``products.is_active = true``
* ``products.is_visible = true``

There is deliberately **no stock filter** on ``live_visible_*`` helpers:
out-of-stock products stay listed (and stay in the sitemap) because a stock
change does not invalidate the URL. That mirrors the default ``list_products``
behaviour in ``app/api/v1/catalog_new.py``.

For storefront surfaces that must show **in-stock-only** inventory (e.g. the
``/catalog`` root category cards), use ``live_in_stock_subtree_*``. Those
helpers apply the same ``IN_STOCK_SQL`` predicate as catalog search and the
``?in_stock=true`` listing filter: ``p.stock_status = 'in_stock'``.

Descendant scope
---------------
The subtree is "self + every descendant", resolved with a recursive CTE over
``categories.parent_id`` — the pattern already used by the live listing query.
The ``category_closure`` table is **not** populated in this database (noted in
``catalog_new.py``), so it cannot be used.

Descendants are **not** filtered by ``is_active``. That is intentional and
matches ``list_products``: the listing walks the full subtree regardless of
category active state, so counting only active descendants would under-report
what a page renders.

De-duplication
--------------
``COUNT(DISTINCT products.id)`` is used throughout. A product assigned to both
a parent and a descendant category appears on the parent page through more than
one join path; the DISTINCT guarantees it is counted once.
"""

from typing import Dict

# Eligibility predicate for a product, used verbatim in every query below.
# Kept as a module constant so the count and the listing cannot drift apart.
LIVE_PRODUCT_PREDICATE = "p.is_active = true AND p.is_visible = true"

# Must stay aligned with ``IN_STOCK_SQL`` in ``app.api.v1.catalog_new``.
IN_STOCK_PRODUCT_PREDICATE = "p.stock_status = 'in_stock'"

LIVE_IN_STOCK_PRODUCT_PREDICATE = (
    f"{LIVE_PRODUCT_PREDICATE} AND {IN_STOCK_PRODUCT_PREDICATE}"
)

# Closure of (ancestor, descendant) over categories.parent_id.
# ``category_closure`` exists in the schema but holds no rows, so the closure is
# computed on the fly. Includes self (path length 0).
_SUBTREE_CTE = """
WITH RECURSIVE subtree(ancestor_id, descendant_id) AS (
    SELECT c.id, c.id
    FROM categories c
    UNION ALL
    SELECT s.ancestor_id, ch.id
    FROM subtree s
    JOIN categories ch ON ch.parent_id = s.descendant_id
)
"""


def live_visible_subtree_count(cur, category_id: int) -> int:
    """Live, visible, distinct product count for one category and its descendants.

    Returns 0 for an unknown category id (no rows match), which is the correct
    answer for a category that exists but has no eligible inventory.
    """
    cur.execute(
        _SUBTREE_CTE
        + """
        SELECT COUNT(DISTINCT p.id) AS product_count
        FROM subtree s
        JOIN product_categories pc ON pc.category_id = s.descendant_id
        JOIN products p ON p.id = pc.product_id
        WHERE s.ancestor_id = %s AND """
        + LIVE_PRODUCT_PREDICATE,
        (category_id,),
    )
    row = cur.fetchone()
    return int(row["product_count"] or 0) if row else 0


def live_visible_subtree_counts(cur) -> Dict[int, int]:
    """Live counts for **every** category in one query.

    Returns ``{category_id: count}``. Categories with no eligible products are
    absent from the mapping; callers should use ``.get(id, 0)``. This exists so
    endpoints that return the whole tree do not run one recursive query per node.
    """
    cur.execute(
        _SUBTREE_CTE
        + """
        SELECT s.ancestor_id AS id, COUNT(DISTINCT p.id) AS product_count
        FROM subtree s
        JOIN product_categories pc ON pc.category_id = s.descendant_id
        JOIN products p ON p.id = pc.product_id
        WHERE """
        + LIVE_PRODUCT_PREDICATE
        + """
        GROUP BY s.ancestor_id
        """
    )
    return {int(r["id"]): int(r["product_count"] or 0) for r in cur.fetchall()}


def live_in_stock_subtree_count(cur, category_id: int) -> int:
    """Live in-stock, visible, distinct product count for one category subtree."""
    cur.execute(
        _SUBTREE_CTE
        + """
        SELECT COUNT(DISTINCT p.id) AS product_count
        FROM subtree s
        JOIN product_categories pc ON pc.category_id = s.descendant_id
        JOIN products p ON p.id = pc.product_id
        WHERE s.ancestor_id = %s AND """
        + LIVE_IN_STOCK_PRODUCT_PREDICATE,
        (category_id,),
    )
    row = cur.fetchone()
    return int(row["product_count"] or 0) if row else 0


def live_in_stock_subtree_counts(cur) -> Dict[int, int]:
    """In-stock live counts for every category in one query (see ``live_visible_subtree_counts``)."""
    cur.execute(
        _SUBTREE_CTE
        + """
        SELECT s.ancestor_id AS id, COUNT(DISTINCT p.id) AS product_count
        FROM subtree s
        JOIN product_categories pc ON pc.category_id = s.descendant_id
        JOIN products p ON p.id = pc.product_id
        WHERE """
        + LIVE_IN_STOCK_PRODUCT_PREDICATE
        + """
        GROUP BY s.ancestor_id
        """
    )
    return {int(r["id"]): int(r["product_count"] or 0) for r in cur.fetchall()}


def live_visible_descendant_count(cur, category_id: int) -> int:
    """Live count for descendants **excluding** the category itself.

    Useful when a node's own assignments must be reported separately from the
    inventory it inherits from its subtree (the Phase 4 direct-vs-subtree split).
    """
    cur.execute(
        _SUBTREE_CTE
        + """
        SELECT COUNT(DISTINCT p.id) AS product_count
        FROM subtree s
        JOIN product_categories pc ON pc.category_id = s.descendant_id
        JOIN products p ON p.id = pc.product_id
        WHERE s.ancestor_id = %s
          AND s.descendant_id <> s.ancestor_id AND """
        + LIVE_PRODUCT_PREDICATE,
        (category_id,),
    )
    row = cur.fetchone()
    return int(row["product_count"] or 0) if row else 0


def live_visible_direct_count(cur, category_id: int) -> int:
    """Live count for products assigned **directly** to this category only."""
    cur.execute(
        """
        SELECT COUNT(DISTINCT p.id) AS product_count
        FROM product_categories pc
        JOIN products p ON p.id = pc.product_id
        WHERE pc.category_id = %s AND """
        + LIVE_PRODUCT_PREDICATE,
        (category_id,),
    )
    row = cur.fetchone()
    return int(row["product_count"] or 0) if row else 0
