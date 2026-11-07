"""Production catalog API with PostgreSQL search and filters."""
import json
import logging
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

router = APIRouter()

from app.core.db_connect import get_cursor_dep
from app.services.category_counts import (
    live_in_stock_subtree_counts,
    live_visible_subtree_count,
    live_visible_subtree_counts,
)
from app.services.category_indexability import indexability_fields
from app.services.product_url_alias import resolve_product_alias
from app.search.analytics import record_search_event

logger = logging.getLogger(__name__)


def _record_executed_search(q, page, search_source) -> None:
    """Record one committed search. Never affects the product response.

    Suggestions (``GET /search``) do not call this. Pagination (``page`` > 1)
    and a listing without ``search_source`` do not either, so opening the
    results of a search that was already recorded, or browsing the catalog,
    does not create a second event. A failed insert is logged and ignored.
    """
    if page != 1 or not isinstance(search_source, str) or not search_source:
        return
    if not isinstance(q, str) or not q.strip():
        return
    try:
        record_search_event(q, search_source)
    except Exception:
        logger.warning("search analytics write failed", exc_info=True)

# Canonical storefront availability predicate.
#
# ``products.stock_status`` is the single source of truth for "can this be
# bought right now": the importers and the feed writers maintain it, the admin
# editor exposes it, and the storefront already ranks by it. Availability is
# deliberately NOT re-derived here (``stock_qty > 0`` would disagree with the
# feeds, which treat a tracked-but-zero product as unavailable).
#
# Reused by storefront search AND by the public catalog listing, so the
# "what is available" rule exists in exactly one place. Both the ``COUNT(*)``
# and the paged query share the same ``where``, so totals and pages always
# describe the same available-only dataset.
IN_STOCK_SQL = "p.stock_status = 'in_stock'"

# Shared storefront listing eligibility (must match ``list_products``).
_LISTING_PRODUCT_PREDICATES = (
    "p.is_active = true",
    "p.is_visible = true",
    IN_STOCK_SQL,
)

_CATEGORY_SUBTREE_SQL = """
(pc.category_id IN (
    WITH RECURSIVE cat_tree AS (
        SELECT id FROM categories WHERE id = %s
        UNION ALL
        SELECT k.id FROM categories k JOIN cat_tree ct ON k.parent_id = ct.id
    )
    SELECT id FROM cat_tree
))
"""

_ATTRIBUTE_FILTER_EXISTS_SQL = (
    "EXISTS (SELECT 1 FROM product_attributes paf "
    "WHERE paf.product_id = p.id AND paf.attribute_id = %s "
    "AND COALESCE((SELECT av.value FROM attribute_values av "
    "WHERE av.id = paf.attribute_value_id), paf.value_text) = ANY(%s))"
)


def _parse_attribute_filters(request: Request) -> list[tuple[int, list[str]]]:
    """Read ``f<attribute_id>`` params (same semantics as ``list_products``)."""
    attr_filters: list[tuple[int, list[str]]] = []
    for key in request.query_params.keys():
        if not key.startswith("f") or len(key) < 2 or not key[1:].isdigit():
            continue
        raw_values = request.query_params.getlist(key)
        values = [
            part.strip()
            for v in raw_values
            for part in v.split(",")
            if part.strip()
        ]
        if values and len(attr_filters) < 20:
            attr_filters.append((int(key[1:]), values[:50]))
    return attr_filters


def _listing_scope_conditions(
    *,
    category_id: int | None,
    attr_filters: list[tuple[int, list[str]]],
    exclude_attribute_id: int | None = None,
    brand: Optional[str] = None,
    price_min: Optional[int] = None,
    price_max: Optional[int] = None,
) -> tuple[list[str], list]:
    """WHERE fragments for in-stock storefront listings (products alias ``p``)."""
    conditions = list(_LISTING_PRODUCT_PREDICATES)
    params: list = []
    if category_id is not None:
        conditions.append(_CATEGORY_SUBTREE_SQL)
        params.append(category_id)
    for attr_id, values in attr_filters:
        if exclude_attribute_id is not None and attr_id == exclude_attribute_id:
            continue
        conditions.append(_ATTRIBUTE_FILTER_EXISTS_SQL)
        params.extend([attr_id, values])
    if brand:
        conditions.append(
            "EXISTS (SELECT 1 FROM brands b WHERE lower(b.name) = lower(%s) "
            "AND b.id = p.brand_id)"
        )
        params.append(brand)
    if price_min is not None:
        conditions.append("p.price >= %s")
        params.append(price_min)
    if price_max is not None:
        conditions.append("p.price <= %s")
        params.append(price_max)
    return conditions, params

# In-stock-first rank. Now a sort tiebreaker only — every storefront listing
# is already availability-filtered (see IN_STOCK_SQL). It is kept so the order
# is unchanged and so out-of-stock rows that still reach this query through
# other paths sort last rather than first.
STOCK_ORDER_SQL = "CASE WHEN p.stock_status = 'in_stock' THEN 0 ELSE 1 END"

# ── Publicly visible product image ───────────────────────────────────────────
#
# `product_images.url` is what the storefront serves (HTML, JSON API,
# OpenGraph via the frontend). For suppliers whose imports run with
# `image_storage_mode = local` the ONLY publicly visible URLs are local
# `/media/...` ones: a failed download leaves the row absent or blank (the
# supplier URL is preserved in `path` for the retry), and legacy rows that
# still carry the supplier CDN URL must not leak into public payloads either.
# Manual (non-supplier) images and suppliers that intentionally hot-link
# (`supplier_url` mode) are not affected — the guard is scoped to supplier
# rows of local-mode suppliers only.
#
# The JSON test is a case-insensitive regex on the raw TEXT column so a
# malformed or NULL config can never break a storefront query; it mirrors
# `app.services.image_storage_mode.effective_image_storage_mode` (which
# lowercases the configured value before comparing).
SUPPLIER_LOCAL_MODE_JSON_SQL = (
    "COALESCE(s.config_json, '') ~* "
    "'\"image_storage_mode\"[[:space:]]*:[[:space:]]*\"local\"'"
)


def publicly_visible_image_sql(image_alias: str, supplier_id_sql: str) -> str:
    """SQL boolean: an image row may be shown on public storefront surfaces.

    ``image_alias`` is the ``product_images`` alias (or table name);
    ``supplier_id_sql`` is the SQL expression for the owning product's
    ``supplier_id`` (e.g. ``p.supplier_id``, or a ``%s`` placeholder bound
    to the product's supplier id).
    """
    return (
        f"NULLIF(BTRIM({image_alias}.url), '') IS NOT NULL "
        f"AND ({image_alias}.is_supplier_image = FALSE "
        f"OR {image_alias}.url LIKE '/media/%%' "
        f"OR NOT EXISTS (SELECT 1 FROM suppliers s "
        f"WHERE s.id = {supplier_id_sql} "
        f"AND {SUPPLIER_LOCAL_MODE_JSON_SQL}))"
    )


@router.get("/categories")
def list_categories(cur=Depends(get_cursor_dep)):
    """Return category tree.

    ``product_count`` keeps its field name for API compatibility but is now the
    **live** visible subtree count (see ``services.category_counts``), not the
    stale ``categories.product_count`` column. It is fetched for the whole tree
    in a single query, so this endpoint stays at two extra statements regardless
    of how many categories exist — no per-node recursive query.

    ``in_stock_product_count`` uses the same in-stock rule as ``IN_STOCK_SQL``
    (for storefront counters such as the ``/catalog`` root cards). ``product_count``
    remains the visible subtree total for sitemap and other existing consumers.

    The tree shape, ordering and ``is_active`` filter are unchanged, so the
    sitemap (which consumes this endpoint) is unaffected.
    """
    cur.execute("""
        SELECT id, name, slug, parent_id, is_active, image,
               COALESCE(seo_title, '') as seo_title
        FROM categories WHERE is_active = true
        ORDER BY COALESCE(sort_order, 0), name
    """)
    cats = cur.fetchall()
    counts = live_visible_subtree_counts(cur)
    in_stock_counts = live_in_stock_subtree_counts(cur)
    cur.connection.close()
    
    # Build tree
    by_id = {}
    for c in cats:
        node = dict(
            c,
            product_count=counts.get(c["id"], 0),
            in_stock_product_count=in_stock_counts.get(c["id"], 0),
            children=[],
        )
        # Single source of truth for indexability (Phase 6). The sitemap, the
        # page metadata and the navigation sidebar all read this same flag, so
        # they cannot disagree. Inventory is not an input to the decision.
        node.update(indexability_fields(c["id"], c["is_active"], c["slug"]))
        by_id[c["id"]] = node
    
    roots = []
    for c in by_id.values():
        if c["parent_id"] and c["parent_id"] in by_id:
            by_id[c["parent_id"]]["children"].append(c)
        else:
            roots.append(c)
    
    return {"items": roots, "total": len(cats)}

@router.get("/categories/homepage")
def list_homepage_categories(cur=Depends(get_cursor_dep)):
    """Return major root categories for the homepage sidebar.

    Selects root categories that have active products in their subtree,
    ordered by total product count (most important first).
    Each root includes its immediate children for expandable navigation.

    Phase 5: the root selection and ordering previously summed the **stale**
    ``categories.product_count`` column, so a root with no direct assignments
    (every parent — e.g. ``komplektuyuchi`` stores 0 while showing 1,578
    products) was dropped entirely by ``HAVING SUM(product_count) > 0``. Counts
    now come from ``live_visible_subtree_counts()``, so a root is selected on
    what its subtree actually contains. Tree shape, the active-only filter and
    the LIMIT of 8 are unchanged.
    """
    # Live counts for every category in one query (no per-node recursion).
    live_counts = live_visible_subtree_counts(cur)

    # Roots with at least one eligible product somewhere in their subtree.
    cur.execute(
        """
        SELECT id FROM categories
        WHERE parent_id IS NULL AND is_active = true
        ORDER BY COALESCE(sort_order, 0), name
        """
    )
    root_totals = {
        row["id"]: live_counts.get(row["id"], 0)
        for row in cur.fetchall()
    }
    root_totals = {rid: n for rid, n in root_totals.items() if n > 0}
    # Same top-8-by-inventory limit, now ordered by live totals.
    root_ids = [
        rid for rid, _ in sorted(root_totals.items(), key=lambda kv: -kv[1])[:8]
    ]

    if not root_ids:
        cur.connection.close()
        return {"items": [], "total": 0}

    # Fetch root categories
    # Roots and children: `product_count` is overridden with the live subtree
    # count below; the column is no longer selected, so the stale value can
    # never reach a consumer of this endpoint.
    cur.execute("""
        SELECT id, name, slug, parent_id,
               COALESCE(seo_title, '') as seo_title
        FROM categories
        WHERE id = ANY(%s)
        ORDER BY array_position(%s, id)
    """, (root_ids, root_ids))
    roots = cur.fetchall()

    # Fetch immediate children for each root
    cur.execute("""
        SELECT id, name, slug, parent_id,
               COALESCE(seo_title, '') as seo_title
        FROM categories
        WHERE parent_id = ANY(%s) AND is_active = true
        ORDER BY COALESCE(sort_order, 0), name
    """, (root_ids,))
    children = cur.fetchall()

    cur.connection.close()

    # Build tree
    by_id = {}
    for r in roots:
        by_id[r["id"]] = dict(r, product_count=live_counts.get(r["id"], 0), children=[])

    for c in children:
        if c["parent_id"] in by_id:
            by_id[c["parent_id"]]["children"].append(
                dict(c, product_count=live_counts.get(c["id"], 0), children=[])
            )

    # Order roots by importance
    result = [by_id[rid] for rid in root_ids if rid in by_id]

    return {"items": result, "total": len(result)}


@router.get("/categories/{slug}")
def get_category(slug: str, cur=Depends(get_cursor_dep)):
    """Get category detail with breadcrumbs.

    Active-category semantics (Phase 5)
    -----------------------------------
    ``/categories`` has always filtered ``is_active = true`` while this
    endpoint did not, so the two inactive categories were reachable as fully
    indexable 200 pages despite being excluded from the tree and the sitemap.
    The filter is applied here so both public catalog endpoints agree.

    An inactive category is answered with **404**, deliberately:

    * not ``noindex`` — Phase 5 makes no SEO decision;
    * not a redirect  — the target is unknown and inventing one would be worse
      than a clean 404.

    Breadcrumbs under an inactive ancestor
    ---------------------------------------
    Ancestors are collected with the same ``is_active`` rule, so an inactive
    ancestor is *omitted* from the trail and the active category page keeps
    rendering with a shorter breadcrumb. The alternative — emitting the ancestor
    as a link — would point at the 404 this endpoint now returns, creating a
    self-inflicted broken link. Verified: 0 of 472 active categories currently
    have an inactive ancestor, so no live page is affected today; the rule is
    implemented defensively.

    ``product_count`` is the live subtree count
    -------------------------------------------
    The response keeps the field name for API compatibility, but the value is
    now computed from ``product_categories``/``products`` (see
    ``services.category_counts``) instead of the stale ``categories.product_count``
    column. It always equalled what ``GET /products?category=`` returns.
    """
    cur.execute(
        """
        SELECT id, name, slug, parent_id, description, is_active, image,
               seo_title, seo_description
        FROM categories
        WHERE slug = %s AND is_active = true
    """, (slug,))
    cat = cur.fetchone()
    if not cat:
        cur.connection.close()
        raise HTTPException(status_code=404, detail="Category not found")

    # Children: active only, consistent with the tree endpoint and with the 404
    # rule above (an inactive child must not be advertised as a subcategory).
    cur.execute(
        """
        SELECT id, name, slug FROM categories
        WHERE parent_id = %s AND is_active = true
        ORDER BY name
    """, (cat["id"],))
    children = cur.fetchall()

    # Breadcrumbs: ancestors only, active only, root-first.
    breadcrumbs = []
    pid = cat["parent_id"]
    visited = set()
    while pid and pid not in visited:
        visited.add(pid)
        cur.execute(
            "SELECT id, name, slug, parent_id FROM categories "
            "WHERE id = %s AND is_active = true",
            (pid,),
        )
        p = cur.fetchone()
        if p:
            breadcrumbs.insert(0, {"id": p["id"], "name": p["name"], "slug": p["slug"]})
            pid = p["parent_id"]
        else:
            # Inactive (or missing) ancestor: stop the trail here. The category
            # page itself is unaffected — only the breadcrumb is shorter.
            break

    counts = live_visible_subtree_counts(cur)

    cur.connection.close()

    return {
        "id": cat["id"],
        "name": cat["name"],
        "slug": cat["slug"],
        "description": cat["description"] or "",
        "image": cat.get("image") or None,
        "parent_id": cat["parent_id"],
        "children": children,
        # Live subtree count (self + descendants, active+visible products only).
        "product_count": counts.get(cat["id"], 0),
        "seo_title": cat["seo_title"] or "",
        "seo_description": cat["seo_description"] or "",
        "breadcrumbs": breadcrumbs,
        # Single source of truth for indexability (Phase 6). The page emits
        # `noindex, follow` when this is false, and the sitemap omits it, so the
        # two stay synchronised by construction.
        **indexability_fields(cat["id"], cat["is_active"], cat["slug"]),
    }


@router.get("/categories/{slug}/filters")
def get_category_filters(
    slug: str,
    request: Request,
    brand: Optional[str] = None,
    price_min: Optional[int] = None,
    price_max: Optional[int] = None,
    cur=Depends(get_cursor_dep),
):
    """Get filter configuration for a category.

    Value counts match ``GET /products`` for the same category subtree and query
    params (brand, price bounds, other ``f*`` attribute filters). For each
    attribute, counts exclude that attribute's own ``f*`` param so options
    reflect what a shopper would see after applying the rest of the filters.
    Only in-stock, active, visible products are counted.
    """
    cur.execute("SELECT id, name FROM categories WHERE slug = %s", (slug,))
    cat = cur.fetchone()
    if not cat:
        cur.connection.close()
        raise HTTPException(status_code=404, detail="Category not found")

    attr_filters = _parse_attribute_filters(request)
    
    # Primary: use category_attributes (new architecture)
    # Fallback: use category_filters (legacy, kept for compatibility)
    cur.execute("""
        SELECT a.id, a.name, a.slug as attr_slug,
               COALESCE(ca.sort_order, cf.position, 0) AS position,
               COALESCE(ca.filter_type, cf.filter_type, NULL) AS filter_type
        FROM category_attributes ca
        JOIN attributes a ON a.id = ca.attribute_id
        LEFT JOIN category_filters cf
            ON cf.category_id = ca.category_id AND cf.attribute_id = ca.attribute_id
        WHERE ca.category_id = %s AND ca.filterable = true
        ORDER BY ca.sort_order, a.name
    """, (cat["id"],))
    filters = cur.fetchall()
    
    # If no category_attributes found, fall back to legacy category_filters
    if not filters:
        cur.execute("""
            SELECT a.id, a.name, a.slug as attr_slug, cf.position, cf.filter_type
            FROM category_filters cf
            JOIN attributes a ON a.id = cf.attribute_id
            WHERE cf.category_id = %s AND cf.enabled = true
            ORDER BY cf.position, a.name
        """, (cat["id"],))
        filters = cur.fetchall()
    
    result = []
    for f in filters:
        scope_conditions, scope_params = _listing_scope_conditions(
            category_id=cat["id"],
            attr_filters=attr_filters,
            exclude_attribute_id=f["id"],
            brand=brand,
            price_min=price_min,
            price_max=price_max,
        )
        scope_where = " AND ".join(scope_conditions)
        cur.execute(
            f"""
            SELECT COALESCE(av.value, pa.value_text, '') AS value,
                   count(DISTINCT p.id) AS cnt
            FROM product_attributes pa
            LEFT JOIN attribute_values av ON av.id = pa.attribute_value_id
            JOIN products p ON p.id = pa.product_id
            JOIN product_categories pc ON pc.product_id = p.id
            WHERE pa.attribute_id = %s
              AND COALESCE(av.value, pa.value_text, '') <> ''
              AND {scope_where}
            GROUP BY COALESCE(av.value, pa.value_text, '')
            HAVING count(DISTINCT p.id) > 0
            ORDER BY cnt DESC
            LIMIT 50
            """,
            [f["id"], *scope_params],
        )
        values = cur.fetchall()
        
        result.append({
            "attribute_id": f["id"],
            "attribute_name": f["name"],
            "attribute_slug": f["attr_slug"],
            "filter_type": f["filter_type"] or "multi-select",
            "position": f["position"],
            "values": [{"value": v["value"], "count": v["cnt"]} for v in values],
        })
    
    cur.connection.close()
    
    return {
        "category_id": cat["id"],
        "category_name": cat["name"],
        "category_slug": slug,
        "filters": result,
    }


@router.get("/products")
def list_products(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    category: Optional[str] = None,
    brand: Optional[str] = None,
    price_min: Optional[int] = None,
    price_max: Optional[int] = None,
    q: Optional[str] = Query(None, max_length=100),
    in_stock: Optional[bool] = None,
    sort: Optional[str] = None,
    search_source: Optional[str] = None,
    cur=Depends(get_cursor_dep),
):
    """List products with filtering.

    Filter semantics:
    - different attributes (``f<attribute_id>`` params) combine with AND;
    - multiple values within one attribute combine with OR (ANY);
    - ``q`` matches product name / SKU / brand name;
    - ``price_min``/``price_max`` are integer kopiykas (minor units),
      matching the canonical API price representation.
    Attribute filters are read dynamically from the query string, so the
    storefront never needs backend changes when admins configure new
    category filters.

    Availability
    ------------
    This endpoint serves both the catalog (category/browsing) and the search
    page, and only currently available products are ever returned:

    * the condition is part of ``conditions``, so it applies to the ``COUNT(*)``
      as well as the page query, and to both before ``LIMIT``/``OFFSET``;
    * consequently ``total`` counts only buyable products, the pages partition
      exactly that set, and no page is padded with unavailable rows;
    * the predicate is the canonical ``IN_STOCK_SQL``; because stock lives on
      the per-supplier product row, a product another supplier can fulfil is
      still listed — only the unfulfillable row is dropped.
    * product detail pages and sitemap entries are unaffected: an
      out-of-stock product keeps its own live URL.
    """
    conditions = ["p.is_active = true", "p.is_visible = true"]
    params = []

    # Keyword search: name / SKU / brand name.
    #
    # The three match sources are combined as an id-set UNION rather than an OR
    # over one wide predicate. With ``OR`` the brand branch alone made the planner
    # estimate ~9k rows instead of the handful actually matching, so it gave up
    # on the trigram indexes and filtered the whole in-stock set (17k+ rows read
    # per keystroke). As separate UNION branches each side keeps its own bitmap
    # scan, so ``idx_products_name_trgm`` / ``idx_products_sku_trgm`` are used
    # and ``lower(col) LIKE`` matches their indexed expression exactly.
    #
    # The id set is identical to the former OR: name matches UNION sku matches
    # UNION products whose brand matches. Availability, visibility and sorting
    # stay in the outer query, so pagination and ``total`` are unchanged.
    if q and q.strip():
        like = f"%{q.strip()}%"
        conditions.append(
            "p.id IN ("
            "SELECT id FROM products WHERE lower(name) LIKE lower(%s)"
            " UNION SELECT id FROM products WHERE lower(sku) LIKE lower(%s)"
            " UNION SELECT bp.id FROM products bp"
            " JOIN brands bb ON bb.id = bp.brand_id"
            " WHERE lower(bb.name) LIKE lower(%s)"
            ")"
        )
        params.extend([like, like, like])
        # Search answers "what can I buy", not "what ever existed": a shopper
        # searching for a part cannot act on an unavailable one. Reuses the
        # canonical predicate. The availability term below is skipped when this
        # branch already added it, so the WHERE never holds a duplicate.
        conditions.append(IN_STOCK_SQL)

    # Category-specific attribute filters: f<attribute_id>=value[,value...]
    # (repeated params are also accepted). Invalid keys are ignored; values
    # are always parameterized.
    attr_filters = _parse_attribute_filters(request)
    for attr_id, values in attr_filters:
        conditions.append(_ATTRIBUTE_FILTER_EXISTS_SQL)
        params.extend([attr_id, values])

    if category:
        cur.execute("SELECT id FROM categories WHERE slug = %s", (category,))
        c = cur.fetchone()
        if c:
            conditions.append(_CATEGORY_SUBTREE_SQL)
            params.append(c["id"])
        else:
            cur.connection.close()
            _record_executed_search(q, page, search_source)
            return {"items": [], "total": 0, "page": page, "page_size": page_size, "total_pages": 0}
    
    if brand:
        conditions.append("EXISTS (SELECT 1 FROM brands b WHERE lower(b.name) = lower(%s) AND b.id = p.brand_id)")
        params.append(brand)
    
    if price_min is not None:
        conditions.append("p.price >= %s")
        params.append(price_min)
    if price_max is not None:
        conditions.append("p.price <= %s")
        params.append(price_max)
    # Availability is unconditional on this endpoint.
    #
    # This is the public storefront listing (`/api/v1/products`), used by catalog
    # browsing *and* search, and it previously applied the availability predicate
    # only when a keyword (`q`) was present. Plain category browsing therefore
    # returned unavailable products — e.g. `/catalog/kompyutery?page=108` was
    # 20/20 rows with the "Немає в наявності" badge.
    #
    # The rule is the existing canonical one, not a new definition: a product is
    # available when its supplier feed/import row says `stock_status =
    # 'in_stock'`. Stock is per supplier row (`products.supplier_id`), so a
    # product one supplier cannot fulfil is still listed via any other supplier
    # that has it in stock — nothing is hidden merely because one supplier is out.
    #
    # The predicate is added to `conditions` before the WHERE is built, and the
    # same `where` feeds both the COUNT(*) and the paged query, so it is applied
    # strictly before sorting/pagination and the total always matches the pages.
    #
    # `in_stock` is still accepted for API compatibility (the product page sends
    # `in_stock=true` for related products) but no longer changes the result.
    if IN_STOCK_SQL not in conditions:
        conditions.append(IN_STOCK_SQL)

    # Select-list alias of the in-stock-first rank; required because ORDER BY
    # under SELECT DISTINCT may only reference projected columns.
    STOCK_ORDER_ALIAS = "stock_order"
    # Aliases reference the projected select-list columns so the statement stays
    # valid under ``SELECT DISTINCT`` (PostgreSQL: "for SELECT DISTINCT, ORDER BY
    # expressions must appear in select list").
    order = f"{STOCK_ORDER_ALIAS}, p.created_at DESC"
    if sort == "price_asc":
        order = f"{STOCK_ORDER_ALIAS}, p.price ASC"
    elif sort == "price_desc":
        order = f"{STOCK_ORDER_ALIAS}, p.price DESC"
    elif sort == "name":
        order = f"{STOCK_ORDER_ALIAS}, p.name ASC"
    elif sort == "newest":
        order = f"{STOCK_ORDER_ALIAS}, p.created_at DESC"
    
    # Default: in-stock first, then images, then newest
    if not sort:
        order = f"{STOCK_ORDER_ALIAS}, img_count DESC, p.created_at DESC"
    
    where = " AND ".join(conditions)
    offset = (page - 1) * page_size
    
    count_query = f"""
        SELECT count(DISTINCT p.id) FROM products p
        LEFT JOIN product_categories pc ON pc.product_id = p.id
        LEFT JOIN brands b ON b.id = p.brand_id
        WHERE {where}
    """
    cur.execute(count_query, params)
    total = cur.fetchone()["count"]
    
    # ``SELECT DISTINCT`` requires every ORDER BY expression to be part of the
    # select list, so the in-stock-first rank is projected as ``stock_order`` and
    # referenced by alias. ``img_count`` is already projected below and is
    # reused instead of repeating its correlated subquery in the default order.
    query = f"""
        SELECT DISTINCT p.id, p.sku, p.name, p.slug, p.price, p.old_price,
               p.stock_status, p.stock_qty, p.created_at,
               {STOCK_ORDER_SQL} AS {STOCK_ORDER_ALIAS},
               (SELECT pi.url FROM product_images pi
                WHERE pi.product_id = p.id AND pi.is_suppressed = FALSE
                  AND {publicly_visible_image_sql("pi", "p.supplier_id")}
                ORDER BY pi.sort_order, pi.id LIMIT 1) as image,
               (SELECT c.name FROM product_categories pc2 JOIN categories c ON c.id = pc2.category_id WHERE pc2.product_id = p.id LIMIT 1) as category,
               COALESCE(b.name, '') as brand_name,
               (SELECT count(*) FROM product_images pi
                WHERE pi.product_id = p.id AND pi.is_suppressed = FALSE
                  AND {publicly_visible_image_sql("pi", "p.supplier_id")}) as img_count
        FROM products p
        LEFT JOIN product_categories pc ON pc.product_id = p.id
        LEFT JOIN brands b ON b.id = p.brand_id
        WHERE {where}
        ORDER BY {order}
        LIMIT %s OFFSET %s
    """
    cur.execute(query, params + [page_size, offset])
    items = cur.fetchall()
    
    cur.connection.close()
    _record_executed_search(q, page, search_source)

    return {
        "items": [{
            "id": i["id"],
            "sku": i["sku"] or "",
            "name": i["name"] or "",
            "slug": i["slug"] or "",
            "price": i["price"] or 0,
            "old_price": i["old_price"],
            "stock_status": i["stock_status"] or "out_of_stock",
            "brand": i["brand_name"] or "",  
            "image": i["image"] or "",
            "category": i["category"] or "",
        } for i in items],
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": max(1, (total + page_size - 1) // page_size),
    }


@router.get("/products/{slug}")
def get_product(slug: str, cur=Depends(get_cursor_dep)):
    """Get product detail with attributes, images, breadcrumbs."""
    cur.execute("""
        SELECT p.*, b.name as brand_name
        FROM products p
        LEFT JOIN brands b ON b.id = p.brand_id
        WHERE p.slug = %s
    """, (slug,))
    p = cur.fetchone()
    if not p:
        cur.connection.close()
        raise HTTPException(status_code=404, detail="Product not found")
    
    # Attributes (enum values and free-text, e.g. cable length).
    cur.execute("""
        SELECT a.id, a.name, COALESCE(av.value, pa.value_text) AS value
        FROM product_attributes pa
        JOIN attributes a ON a.id = pa.attribute_id
        LEFT JOIN attribute_values av ON av.id = pa.attribute_value_id
        WHERE pa.product_id = %s
        ORDER BY a.name
    """, (p["id"],))
    attrs = cur.fetchall()
    
    # Images — public storefront surface: for suppliers whose imports run
    # with `image_storage_mode = local` only local `/media/...` rows are
    # visible (a failed download leaves no public URL; legacy supplier-CDN
    # rows are neutralized at import time, and this filter is the second
    # line of defence for rows imported before the fix).
    cur.execute(
        """
        SELECT pi.id, pi.url, pi.sort_order, pi.is_primary
        FROM product_images pi
        JOIN products p2 ON p2.id = pi.product_id
        WHERE pi.product_id = %s AND pi.is_suppressed = FALSE
          AND NULLIF(BTRIM(pi.url), '') IS NOT NULL
          AND (pi.is_supplier_image = FALSE
               OR pi.url LIKE '/media/%%'
               OR NOT EXISTS (SELECT 1 FROM suppliers s
                              WHERE s.id = p2.supplier_id
                                AND COALESCE(s.config_json, '')
                                    ~* '"image_storage_mode"[[:space:]]*:[[:space:]]*"local"'))
        ORDER BY pi.sort_order
    """,
        (p["id"],),
    )
    images = cur.fetchall()
    
    # Categories + breadcrumbs
    cur.execute("""
        SELECT c.id, c.name, c.slug
        FROM product_categories pc
        JOIN categories c ON c.id = pc.category_id
        WHERE pc.product_id = %s
    """, (p["id"],))
    categories = cur.fetchall()
    
    breadcrumbs = []
    if categories:
        c = categories[0]
        breadcrumbs.append({"id": c["id"], "name": c["name"], "slug": c["slug"]})
        pid = None
        cur.execute("SELECT parent_id FROM categories WHERE id = %s", (c["id"],))
        r = cur.fetchone()
        if r: pid = r["parent_id"]
        visited = set()
        while pid and pid not in visited:
            visited.add(pid)
            cur.execute("SELECT id, name, slug, parent_id FROM categories WHERE id = %s", (pid,))
            parent = cur.fetchone()
            if parent:
                breadcrumbs.insert(0, {"id": parent["id"], "name": parent["name"], "slug": parent["slug"]})
                pid = parent["parent_id"]
            else:
                break
    
    from app.services.product_variations import load_variation_group_for_product

    variation_group = load_variation_group_for_product(cur, p["id"])

    cur.connection.close()

    # Serve exactly what is stored. This used to fall back to the retired
    # WooCommerce-era title template when a product had no seo_title, which
    # could re-emit legacy-format metadata for a newly created product.
    # The page-level fallback (stripBrandSuffix(seo_title) || name) in
    # frontend/src/app/[locale]/product/[slug]/page.tsx already covers the
    # empty case, so the API stays a faithful pass-through like the sibling
    # seo_description below.
    seo_title = p.get("seo_title") or ""
    
    return {
        "id": p["id"],
        "sku": p["sku"] or "",
        "name": p["name"],
        "slug": p["slug"],
        "description": p.get("description") or "",
        "short_description": p.get("short_description") or "",
        "price": p["price"] or 0,
        "old_price": p.get("old_price"),
        "currency": "UAH",
        "stock_status": p.get("stock_status") or "out_of_stock",
        "stock_qty": p.get("stock_qty"),
        "brand": p.get("brand_name") or "",
        "category": breadcrumbs[-1]["name"] if breadcrumbs else "",
        "breadcrumbs": breadcrumbs,
        "images": [{"id": i["id"], "url": i["url"], "sort_order": i.get("sort_order", 0), "is_primary": i.get("is_primary", False)} for i in images],
        "attributes": [{"id": a["id"], "name": a["name"], "value": a["value"]} for a in attrs],
        "seo_title": seo_title,
        "seo_description": p.get("seo_description") or "",
        "variation_group": variation_group,
    }


@router.get("/search")
def search_products(
    q: str = Query(..., min_length=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    cur=Depends(get_cursor_dep),
):
    """Search products by full-text search.

    Search results contain only currently available products: the same
    canonical predicate (``IN_STOCK_SQL``) the ``?in_stock=true`` filter and
    the ``list_products`` search branch use, applied to all four statements —
    the full-text ``COUNT(*)``, the trigram fallback ``COUNT(*)`` and both
    page queries. It therefore applies *before* ranking, ``LIMIT``/``OFFSET``
    and the returned ``total``, so an unavailable product can neither occupy a
    slot on a page nor inflate the result count, and a query whose matches are
    all unavailable returns an empty page instead of falling back to them.

    Browsing (``GET /api/v1/products`` without ``q``) is unaffected and still
    lists out-of-stock products. This endpoint is the type-ahead: it does not
    record search analytics. A committed search is recorded only by
    ``GET /products`` when the results page sends ``search_source``.
    """
    offset = (page - 1) * page_size

    # Both branches below select only in-stock rows, so the former
    # "in-stock first" rank is constant here and was dropped: the remaining
    # sort keys (rank / price) are now the real ones. Browsing keeps its rank —
    # see ``STOCK_ORDER_SQL``.

    # Use full-text search. ``products`` is aliased as ``p`` so the canonical
    # availability predicate is usable verbatim in every statement below.
    cur.execute(f"""
        SELECT count(*) FROM products p
        WHERE p.search_vector_tsv @@ plainto_tsquery('simple', %s)
          AND p.is_active = true AND p.is_visible = true
          AND {IN_STOCK_SQL}
    """, (q,))
    total = cur.fetchone()["count"]
    
    if total == 0:
        # Fallback to trigram
        cur.execute(f"""
            SELECT count(*) FROM products p
            WHERE lower(p.name) LIKE lower('%%' || %s || '%%')
              AND p.is_active = true AND p.is_visible = true
              AND {IN_STOCK_SQL}
        """, (q,))
        total = cur.fetchone()["count"]
        
        cur.execute(f"""
            SELECT p.id, p.sku, p.name, p.slug, p.price, p.old_price, p.stock_status,
                   (SELECT pi.url FROM product_images pi WHERE pi.product_id = p.id AND pi.is_suppressed = FALSE
                     AND {publicly_visible_image_sql("pi", "p.supplier_id")}
                    ORDER BY pi.sort_order, pi.id LIMIT 1) as image
            FROM products p
            WHERE lower(p.name) LIKE lower('%%' || %s || '%%')
              AND p.is_active = true AND p.is_visible = true
              AND {IN_STOCK_SQL}
            ORDER BY p.price ASC
            LIMIT %s OFFSET %s
        """, (q, page_size, offset))
    else:
        cur.execute(f"""
            SELECT p.id, p.sku, p.name, p.slug, p.price, p.old_price, p.stock_status,
                   ts_rank(p.search_vector_tsv, plainto_tsquery('simple', %s)) as rank,
                   (SELECT pi.url FROM product_images pi WHERE pi.product_id = p.id AND pi.is_suppressed = FALSE
                     AND {publicly_visible_image_sql("pi", "p.supplier_id")}
                    ORDER BY pi.sort_order, pi.id LIMIT 1) as image
            FROM products p
            WHERE p.search_vector_tsv @@ plainto_tsquery('simple', %s)
              AND p.is_active = true AND p.is_visible = true
              AND {IN_STOCK_SQL}
            ORDER BY rank DESC
            LIMIT %s OFFSET %s
        """, (q, q, page_size, offset))
    
    items = cur.fetchall()
    cur.connection.close()
    
    return {
        "query": q,
        "items": [{
            "id": i["id"],
            "sku": i["sku"] or "",
            "name": i["name"] or "",
            "slug": i["slug"] or "",
            "price": i["price"] or 0,
            "old_price": i.get("old_price"),
            "stock_status": i.get("stock_status") or "out_of_stock",
            "image": i.get("image") or "",
        } for i in items],
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": max(1, (total + page_size - 1) // page_size),
    }


@router.get("/sitemap/entries")
def sitemap_entries(
    offset: int = Query(0, ge=0),
    limit: int = Query(5000, ge=1, le=10000),
    cur=Depends(get_cursor_dep),
):
    """Read-only sitemap feed: canonical slugs of every public product.

    Unlike ``/products`` this endpoint applies NO stock filtering on purpose:
    an out-of-stock product keeps a valid, canonical product URL (its page
    reflects current availability), so it must remain discoverable to
    crawlers and must not silently drop out of the sitemap. Used by the
    frontend sitemap routes (``/sitemap/products-N.xml``); read-only, no
    business logic involved.
    """
    conditions = "is_active = true AND is_visible = true AND slug IS NOT NULL AND slug <> ''"
    cur.execute(f"SELECT count(*) AS total FROM products WHERE {conditions}")
    total = cur.fetchone()["total"]

    cur.execute(f"""
        SELECT slug, COALESCE(imported_at, created_at) AS updated
        FROM products
        WHERE {conditions}
        ORDER BY id
        LIMIT %s OFFSET %s
    """, (limit, offset))
    rows = cur.fetchall()
    cur.connection.close()

    return {
        "total": total,
        "items": [{
            "slug": r["slug"],
            # Date precision only (YYYY-MM-DD): valid W3C lastmod, avoids
            # asserting a timezone the DB value may not carry.
            "updated": r["updated"].strftime("%Y-%m-%d") if r["updated"] else None,
        } for r in rows],
    }


# ---------------------------------------------------------------------------
# Product URL aliases (historical URLs, task: safe url_aliases handling)
# ---------------------------------------------------------------------------


@router.get("/resolve-alias")
def resolve_alias(
    slug: str = Query(..., min_length=1, max_length=255),
    cur=Depends(get_cursor_dep),
):
    """Resolve a historical product URL to its final current product URL.

    This is the endpoint ``import_runner``'s comment has always promised. It is
    consumed by the storefront middleware to emit a single 301 for a renamed
    product URL, and by the audit tooling to classify every alias.

    Contract:

    * ``target`` is the final current slug, or ``null``. ``null`` means "do not
      redirect" — the caller must fall through to the normal product route,
      which yields the product page (200) or a 404.
    * ``status`` explains the outcome (see ``services.product_url_alias``):
      ``VALID_DIRECT``, ``VALID_CHAIN``, ``BROKEN_TARGET``,
      ``CURRENT_SLUG``, ``CURRENT_SLUG_CONFLICT``, ``CYCLE``,
      ``DEPTH_EXCEEDED``, ``NO_ALIAS``.

    Deliberately minimal in what it exposes: it reveals whether a slug resolves
    and to where, and nothing about the product itself, so it cannot be used to
    enumerate the catalogue.

    Connection lifetime is owned by ``get_cursor_dep`` (a ``managed_cursor``
    context that always closes, including on error), so this handler must not
    close the connection itself.
    """
    resolution = resolve_product_alias(cur, slug)
    return {
        "slug": resolution.slug,
        "target": resolution.target_slug,
        "status": resolution.status,
        "depth": resolution.depth,
        "redirect": resolution.target_slug is not None,
    }
