"""``url_aliases`` resolution against a real PostgreSQL recursive CTE.

The unit tests cover the redirect *policy*; these cover the *SQL*. That split is
deliberate — the CTE is where the real hazards live:

* PostgreSQL demands a single type per column across both terms of a recursive
  CTE, and ``ARRAY[a.old_url]`` / ``c.path || a.old_url`` genuinely disagree;
* cycle termination and the depth bound are enforced by the database, so a
  mis-stated ``WHERE`` turns into a hang or a runaway walk;
* chain collapsing must not become an N+1.

Every test runs inside the ``db_cursor`` fixture's transaction and is rolled
back at teardown, so the test database keeps no rows.
"""

import pytest

from app.services.product_url_alias import (
    MAX_ALIAS_DEPTH,
    STATUS_BROKEN_TARGET,
    STATUS_CONFLICT,
    STATUS_CYCLE,
    STATUS_CURRENT_SLUG,
    STATUS_DEPTH_EXCEEDED,
    STATUS_NO_ALIAS,
    STATUS_VALID_CHAIN,
    STATUS_VALID_DIRECT,
    resolve_product_alias,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def seed(db_cursor):
    """Factory: create live products and aliases inside the rolled-back txn."""

    def _seed(products=(), aliases=()):
        cur = db_cursor
        for slug in products:
            cur.execute(
                "INSERT INTO products (name, slug, price, currency, stock_qty, is_active, "
                "is_visible, status, created_at, updated_at) "
                "VALUES (%s, %s, 1, 'UAH', 1, TRUE, TRUE, 'PUBLISHED', NOW(), NOW())",
                (slug, slug),
            )
        for old, new in aliases:
            cur.execute(
                "INSERT INTO url_aliases (old_url, new_url, http_status, created_at, "
                "updated_at) VALUES (%s, %s, 301, NOW(), NOW())",
                (f"product/{old}", f"product/{new}"),
            )
        return cur

    return _seed


# ---------------------------------------------------------------------------
# Direct
# ---------------------------------------------------------------------------
def test_direct_alias_resolves_to_the_current_product(seed):
    cur = seed(products=["current"], aliases=[("old", "current")])
    r = resolve_product_alias(cur, "old")
    assert (r.status, r.target_slug, r.depth) == (STATUS_VALID_DIRECT, "current", 1)


def test_stored_path_form_is_accepted(seed):
    """import_runner stores 'product/{slug}'; the resolver must take that form."""
    cur = seed(products=["current"], aliases=[("old", "current")])
    assert resolve_product_alias(cur, "product/old").target_slug == "current"


# ---------------------------------------------------------------------------
# Live product always wins  (task §3 / §6)
# ---------------------------------------------------------------------------
def test_live_product_url_is_never_hijacked_by_an_alias(seed):
    """The dangerous case: 'foo' is a live product AND an alias claims foo -> bar."""
    cur = seed(products=["foo", "bar"], aliases=[("foo", "bar")])
    r = resolve_product_alias(cur, "foo")
    assert r.status == STATUS_CONFLICT
    assert r.target_slug is None, "an alias must not take over a live product URL"


def test_plain_live_product_is_reported_without_an_alias(seed):
    cur = seed(products=["foo"])
    r = resolve_product_alias(cur, "foo")
    assert r.status == STATUS_CURRENT_SLUG
    assert r.target_slug is None


def test_live_product_check_is_the_first_query(seed):
    cur = seed(products=["foo"], aliases=[("foo", "bar")])
    seen = []
    real_execute = cur.execute

    def spy(sql, *a, **kw):
        seen.append(sql)
        return real_execute(sql, *a, **kw)

    cur.execute = spy
    resolve_product_alias(cur, "foo")
    cur.execute = real_execute
    assert "products" in seen[0], "the live-product priority rule must be checked first"


# ---------------------------------------------------------------------------
# Chains  (task §7)
# ---------------------------------------------------------------------------
def test_chain_collapses_to_a_single_hop(seed):
    cur = seed(
        products=["d"],
        aliases=[("a", "b"), ("b", "c"), ("c", "d")],
    )
    r = resolve_product_alias(cur, "a")
    assert r.status == STATUS_VALID_CHAIN
    assert r.target_slug == "d", "must not redirect to the intermediate hop 'b'"
    assert r.depth == 3


def test_chain_stops_at_the_nearest_live_product(seed):
    cur = seed(
        products=["b", "d"],
        aliases=[("a", "b"), ("b", "c"), ("c", "d")],
    )
    assert resolve_product_alias(cur, "a").target_slug == "b"


# ---------------------------------------------------------------------------
# Cycles  (task §4 step 6)
# ---------------------------------------------------------------------------
def test_two_node_cycle_is_refused(seed):
    """A real 2-cycle exists in production data (reolink b660 <-> b660-2)."""
    cur = seed(aliases=[("a", "b"), ("b", "a")])
    r = resolve_product_alias(cur, "a")
    assert r.status == STATUS_CYCLE
    assert r.target_slug is None, "a cycle must never emit a redirect"


def test_three_node_cycle_is_refused(seed):
    cur = seed(aliases=[("a", "b"), ("b", "c"), ("c", "a")])
    assert resolve_product_alias(cur, "a").status == STATUS_CYCLE


def test_cycle_that_also_reaches_a_live_product_redirects(seed):
    cur = seed(products=["live"], aliases=[("a", "b"), ("b", "a"), ("a", "live")])
    r = resolve_product_alias(cur, "a")
    assert r.status == STATUS_VALID_DIRECT
    assert r.target_slug == "live", "a real path to a product beats a loop"


# ---------------------------------------------------------------------------
# Depth bound  (task §4 step 5)
# ---------------------------------------------------------------------------
def _long_chain(length, live_last=False):
    aliases = [(f"n{i}", f"n{i + 1}") for i in range(length)]
    return (["n%d" % length] if live_last else []), aliases


def test_deep_chain_below_the_limit_still_resolves(seed):
    products, aliases = _long_chain(MAX_ALIAS_DEPTH - 1, live_last=True)
    cur = seed(products=products, aliases=aliases)
    r = resolve_product_alias(cur, "n0")
    assert r.status == STATUS_VALID_CHAIN
    assert r.target_slug == "n%d" % (MAX_ALIAS_DEPTH - 1)


def test_chain_past_the_limit_is_refused_not_walked(seed):
    """51 links must terminate safely — this is the case that would hang."""
    products, aliases = _long_chain(MAX_ALIAS_DEPTH + 1)
    cur = seed(products=products, aliases=aliases)
    r = resolve_product_alias(cur, "n0")
    assert r.status == STATUS_DEPTH_EXCEEDED
    assert r.target_slug is None


# ---------------------------------------------------------------------------
# Broken aliases  (task §5)
# ---------------------------------------------------------------------------
def test_broken_alias_yields_no_redirect(seed):
    cur = seed(aliases=[("old", "deleted")])
    r = resolve_product_alias(cur, "old")
    assert r.status == STATUS_BROKEN_TARGET
    assert r.target_slug is None, "a deleted target must remain a 404"


def test_chain_into_a_deleted_product_is_broken(seed):
    cur = seed(aliases=[("a", "b"), ("b", "gone")])
    r = resolve_product_alias(cur, "a")
    assert r.status == STATUS_BROKEN_TARGET
    assert r.target_slug is None


def test_unknown_slug_is_not_an_alias(seed):
    cur = seed(products=["live"])
    r = resolve_product_alias(cur, "never-seen")
    assert (r.status, r.target_slug) == (STATUS_NO_ALIAS, None)


# ---------------------------------------------------------------------------
# Duplicated old_url — the column is indexed, NOT unique
# ---------------------------------------------------------------------------
def test_duplicate_old_url_resolves_to_the_live_target(seed):
    """A concurrent import can insert the same old_url twice; be deterministic."""
    cur = seed(
        products=["good"],
        aliases=[("old", "dead"), ("old", "good")],
    )
    assert resolve_product_alias(cur, "old").target_slug == "good"
    assert resolve_product_alias(cur, "old").target_slug == "good"


def test_duplicate_old_url_with_no_live_target_is_refused(seed):
    cur = seed(aliases=[("old", "x"), ("old", "y")])
    r = resolve_product_alias(cur, "old")
    assert r.target_slug is None
    assert r.status == STATUS_BROKEN_TARGET


# ---------------------------------------------------------------------------
# No N+1  (task §11)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("length", [1, 5, 25, 49])
def test_query_count_is_flat_regardless_of_chain_length(db_cursor, length):
    """A 49-link chain must not cost 49 queries.

    The walk is expanded by one recursive CTE, so the cost is a fixed three
    statements: the live-product priority check, the expansion, and one indexed
    ANY() lookup of the reachable targets. It must stay flat as chains grow.
    """
    products, aliases = _long_chain(length, live_last=True)
    for slug in products:
        db_cursor.execute(
            "INSERT INTO products (name, slug, price, currency, stock_qty, is_active, "
            "is_visible, status, created_at, updated_at) "
            "VALUES (%s, %s, 1, 'UAH', 1, TRUE, TRUE, 'PUBLISHED', NOW(), NOW())",
            (slug, slug),
        )
    for old, new in aliases:
        db_cursor.execute(
            "INSERT INTO url_aliases (old_url, new_url, http_status, created_at, "
            "updated_at) VALUES (%s, %s, 301, NOW(), NOW())",
            (f"product/{old}", f"product/{new}"),
        )

    seen = []
    real_execute = db_cursor.execute

    def spy(sql, *a, **kw):
        seen.append(sql)
        return real_execute(sql, *a, **kw)

    db_cursor.execute = spy
    resolve_product_alias(db_cursor, "n0")
    db_cursor.execute = real_execute

    assert len(seen) == 3, f"chain of {length} issued {len(seen)} queries"
    assert sum(1 for s in seen if "WITH RECURSIVE" in s) == 1, (
        "the whole graph must be expanded by a single recursive CTE"
    )
