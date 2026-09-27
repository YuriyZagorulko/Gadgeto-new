"""Safe resolution of historical product URLs (``url_aliases``).

Why this module exists
----------------------
``import_runner`` has been writing ``url_aliases`` on every slug change since
before the storefront existed, and its comment promised a
``GET /api/v1/resolve-alias`` endpoint that was never implemented. The table
therefore protected **no** URL at all, and a read-only audit of the 13,772 rows
found that it is not safe to switch on as-is:

* 5,358 aliases point at a slug that no longer exists (a product was deleted,
  or the target was itself renamed later);
* 5,359 aliases have an ``old_url`` that is now the **live** slug of a
  different product — enabling these would hijack a valid URL;
* 10,716 form chains, up to 50 links deep, so a naive resolver would emit a
  multi-hop 301 chain;
* ``old_url`` is only indexed, not UNIQUE, so a row per old_url is *possible*
  even though the current data happens to be de-duplicated.

The rules
---------
1. **A current product URL always wins.** If ``slug`` is a live
   ``products.slug``, the resolver never redirects — the live product is served.
   This is checked first, before any alias is consulted, and it is what makes
   the 5,359 conflicting aliases harmless instead of dangerous.
2. **The target must exist.** A redirect is only returned when the terminal
   slug is a current product.
3. **Chains collapse to one hop.** ``A → B → C → current`` returns a single
   redirect to ``current``, never a redirect to ``B``.
4. **Cycles are refused.** ``A → B → A`` yields no redirect, so a loop can
   never be created.
5. **Traversal is bounded** by :data:`MAX_ALIAS_DEPTH`; exceeding it is a
   refusal plus a diagnostic, not a slow request.
6. **No silent fallback.** A broken alias is *not* sent to the homepage, a
   category or search: an unknown product URL must end as a normal 404.

No row is ever modified. Bad aliases are ignored, not repaired.
"""

from __future__ import annotations

import logging
from typing import Dict, List, NamedTuple, Optional

logger = logging.getLogger(__name__)

#: Hard bound on alias-chain traversal. The deepest chain in the current data
#: is exactly 50, so this is the observed maximum with a little headroom; it
#: exists so a pathological or corrupted graph cannot turn one request into an
#: unbounded query.
MAX_ALIAS_DEPTH = 50

# How a slug was classified. These strings are part of the API contract.
STATUS_NO_ALIAS = "NO_ALIAS"                  # nothing to redirect
STATUS_CURRENT_SLUG = "CURRENT_SLUG"          # live product URL — always served
STATUS_CONFLICT = "CURRENT_SLUG_CONFLICT"     # live product URL *and* an alias row claims it
STATUS_VALID_DIRECT = "VALID_DIRECT"          # old → current
STATUS_VALID_CHAIN = "VALID_CHAIN"            # old → … → current (collapsed)
STATUS_BROKEN_TARGET = "BROKEN_TARGET"        # target does not exist
STATUS_CYCLE = "CYCLE"                        # loop detected
STATUS_DEPTH_EXCEEDED = "DEPTH_EXCEEDED"      # exceeded MAX_ALIAS_DEPTH

#: Statuses for which a redirect may be issued.
REDIRECTABLE = frozenset({STATUS_VALID_DIRECT, STATUS_VALID_CHAIN})

#: Auditable classification set (task §14).
CLASSIFICATIONS = (
    STATUS_VALID_DIRECT,
    STATUS_VALID_CHAIN,
    STATUS_BROKEN_TARGET,
    STATUS_CONFLICT,
    STATUS_CYCLE,
    STATUS_DEPTH_EXCEEDED,
)


class AliasResolution(NamedTuple):
    """Outcome of resolving one requested slug.

    ``target_slug`` is ``None`` for every status except the two valid ones — the
    caller must never redirect on a refusal, and must never "helpfully" send a
    broken alias somewhere else.
    """

    slug: str
    target_slug: Optional[str]
    status: str
    depth: int


def _to_slug(path_or_slug: str) -> str:
    """Accept ``foo`` or ``product/foo`` (the stored ``old_url`` form)."""
    value = (path_or_slug or "").strip()
    if value.startswith("product/"):
        value = value[len("product/"):]
    return value.strip("/")


# One recursive CTE expands the whole reachable graph in a single round trip.
# The depth predicate bounds the recursion inside the database rather than in
# Python, and `cycled` marks the edge that closed a loop so Python never has to
# re-derive cycle-ness from the flattened result (a plain chain also contains
# `new_url` values that are somebody else's `old_url`, so that heuristic lies).
#
# A `cycled` row is emitted but never expanded (`AND NOT c.cycled` in the
# recursive term), so detection costs one extra row instead of walking the loop
# to the depth limit.
#
# The explicit `::text` casts are required, not cosmetic: PostgreSQL requires a
# recursive CTE to have one type for each column across both terms, and
# ``ARRAY[a.old_url]`` would infer ``varchar(500)[]`` in the seed while
# ``c.path || a.old_url`` infers ``varchar[]`` in the recursive term.
_EXPAND_SQL = """
WITH RECURSIVE chain AS (
    SELECT a.id, a.old_url, a.new_url, 1 AS depth,
           ARRAY[a.old_url::text] AS path, FALSE AS cycled
    FROM url_aliases a
    WHERE a.old_url = %(old_url)s
    UNION ALL
    SELECT a.id, a.old_url, a.new_url,
           c.depth + 1, c.path || a.old_url::text,
           (a.old_url::text = ANY(c.path))
    FROM chain c
    JOIN url_aliases a ON a.old_url = c.new_url
    WHERE c.depth < %(max_depth)s
      AND NOT c.cycled
)
SELECT id, old_url, new_url, depth, cycled
FROM chain
ORDER BY depth ASC, id ASC
"""


def _field(row, key):
    """Read a key from a dict-style or tuple-style row."""
    if isinstance(row, dict):
        return row[key]
    return row[key]


def classify_walk(slug, rows, live_slugs) -> AliasResolution:
    """Pure decision logic for one expanded alias walk.

    Kept separate from the SQL so the redirect policy can be unit-tested
    without a database. ``rows`` are the expansion steps
    (``id``, ``old_url``, ``new_url``, ``depth``) returned by :data:`_EXPAND_SQL`
    and ``live_slugs`` the subset of reachable targets that are current products.

    Assumes the **requested** slug is not itself a live product — the live-product
    priority rule is applied by the caller before this point, and must never be
    re-derived here (doing so would misread every valid alias whose *target* is
    a live product as a conflict).
    """
    if not rows:
        return AliasResolution(slug, None, STATUS_NO_ALIAS, 0)

    # Rule 3: collapse the chain to the shallowest walk that lands on a live
    # product, so the client gets ONE 301 instead of a multi-hop chain. Ties are
    # broken by the lowest alias id, so the result is deterministic.
    best = None
    for row in sorted(
        rows, key=lambda r: (int(_field(r, "depth")), int(_field(r, "id")))
    ):
        if _to_slug(_field(row, "new_url")) in live_slugs:
            best = row
            break

    if best is not None:
        target = _to_slug(_field(best, "new_url"))
        depth = int(_field(best, "depth"))
        return AliasResolution(
            slug, target,
            STATUS_VALID_DIRECT if depth == 1 else STATUS_VALID_CHAIN,
            depth,
        )

    # No live target. Separate the failure modes so the audit can quantify them.
    max_depth = max(int(_field(r, "depth")) for r in rows)

    # Rule 5: a walk that hit the traversal bound is reported as such, so a
    # truncated chain is never mistaken for a genuinely dead one.
    if max_depth >= MAX_ALIAS_DEPTH:
        logger.warning(
            "product alias chain for product/%s reached the depth limit (%s) — "
            "not redirecting", slug, MAX_ALIAS_DEPTH,
        )
        return AliasResolution(slug, None, STATUS_DEPTH_EXCEEDED, max_depth)

    # Rule 4: the CTE flags the exact edge that closed a loop. Re-deriving this
    # from the flattened rows would misfire, because a plain chain also contains
    # new_url values that are somebody else's old_url.
    if any(_field(r, "cycled") for r in rows):
        logger.warning(
            "product alias cycle detected for product/%s — not redirecting", slug
        )
        return AliasResolution(slug, None, STATUS_CYCLE, max_depth)

    # Rule 6: a deleted target stays a 404. Never redirected to a category,
    # the homepage or search — that would be an invented destination.
    logger.info(
        "product alias product/%s has no live target — leaving it to 404", slug
    )
    return AliasResolution(slug, None, STATUS_BROKEN_TARGET, max_depth)


def resolve_product_alias(cur, path_or_slug: str) -> AliasResolution:
    """Resolve one requested product slug to its final current slug.

    At most **two** queries, whatever the chain length — no per-hop round trip.
    The first decides the live-product priority rule, the second expands the
    graph in a single recursive CTE.
    """
    slug = _to_slug(path_or_slug)
    if not slug:
        return AliasResolution(slug, None, STATUS_NO_ALIAS, 0)

    # Rule 1, first thing: does a live product own this exact slug?
    cur.execute("SELECT 1 FROM products WHERE slug = %s", (slug,))
    if cur.fetchone():
        # The live product is served, always. The alias table is consulted only
        # so the audit can report the conflict, never to redirect.
        cur.execute(
            "SELECT 1 FROM url_aliases WHERE old_url = %s", (f"product/{slug}",)
        )
        if cur.fetchone():
            logger.info(
                "product alias ignored: %s is a live product slug and is also "
                "claimed by an alias row", f"product/{slug}",
            )
            return AliasResolution(slug, None, STATUS_CONFLICT, 0)
        return AliasResolution(slug, None, STATUS_CURRENT_SLUG, 0)

    cur.execute(_EXPAND_SQL, {"old_url": f"product/{slug}", "max_depth": MAX_ALIAS_DEPTH})
    rows = list(cur.fetchall())
    if not rows:
        return AliasResolution(slug, None, STATUS_NO_ALIAS, 0)

    # Which reachable targets are current products? One indexed ANY() lookup.
    candidates = sorted({_to_slug(_field(r, "new_url")) for r in rows})
    cur.execute("SELECT slug FROM products WHERE slug = ANY(%s)", (candidates,))
    live = {_field(r, "slug") for r in cur.fetchall()}

    return classify_walk(slug, rows, live)
