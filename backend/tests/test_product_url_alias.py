"""Safe resolution of historical product URLs (``url_aliases``).

The table existed and was written by ``import_runner`` but nothing ever read it,
so historical product URLs were unprotected. A read-only audit showed it could
not simply be switched on: 5,358 aliases target a slug that no longer exists,
5,359 have an ``old_url`` that is now a *live* product slug, and 10,716 form
chains up to 50 deep.

Two layers of test, on purpose:

* **unit** — ``classify_walk`` is the pure decision function and needs no
  database. These tests pin the redirect policy itself.
* **integration** — ``test_product_url_alias_db.py`` runs the *real* recursive
  CTE against the test database. The CTE is where the subtle bugs live (the
  ``varchar[]`` type mismatch, cycle termination, depth bounds), so it is
  exercised against PostgreSQL rather than a hand-rolled fake that could
  silently diverge from the SQL.
"""

import pytest

from app.services.product_url_alias import (
    MAX_ALIAS_DEPTH,
    STATUS_BROKEN_TARGET,
    STATUS_CYCLE,
    STATUS_DEPTH_EXCEEDED,
    STATUS_NO_ALIAS,
    STATUS_VALID_CHAIN,
    STATUS_VALID_DIRECT,
    classify_walk,
)

pytestmark = pytest.mark.unit


def _rows(*specs, cycled=False):
    """Build CTE-shaped expansion rows: ``_rows(("a", "b", 1), ("b", "c", 2))``."""
    return [
        {
            "id": i + 1, "old_url": f"product/{o}", "new_url": f"product/{n}",
            "depth": d, "cycled": False,
        }
        for i, (o, n, d) in enumerate(specs)
    ] + ([{
        "id": 999, "old_url": "product/x", "new_url": "product/y",
        "depth": 1, "cycled": True,
    }] if cycled else [])


# ---------------------------------------------------------------------------
# Direct alias
# ---------------------------------------------------------------------------
def test_direct_alias_resolves_to_the_current_product():
    r = classify_walk("old", _rows(("old", "current", 1)), {"current"})
    assert (r.status, r.target_slug, r.depth) == (STATUS_VALID_DIRECT, "current", 1)


# ---------------------------------------------------------------------------
# Chains collapse to a single hop  (task §7)
# ---------------------------------------------------------------------------
def test_chain_collapses_to_one_redirect():
    r = classify_walk("a", _rows(("a", "b", 1), ("b", "c", 2), ("c", "d", 3)), {"d"})
    assert r.status == STATUS_VALID_CHAIN
    assert r.target_slug == "d", "must skip to the final product, never to the middle hop 'b'"
    assert r.depth == 3


def test_chain_lands_on_the_shallowest_live_product():
    """Both 'b' and 'd' are live: the walk must stop at the nearer 'b'."""
    r = classify_walk("a", _rows(("a", "b", 1), ("b", "c", 2), ("c", "d", 3)), {"b", "d"})
    assert r.target_slug == "b"


def test_chain_tie_is_broken_deterministically_by_alias_id():
    rows = [
        {"id": 7, "old_url": "product/a", "new_url": "product/x",
         "depth": 1, "cycled": False},
        {"id": 3, "old_url": "product/a", "new_url": "product/y",
         "depth": 1, "cycled": False},
    ]
    first = classify_walk("a", rows, {"x", "y"})
    second = classify_walk("a", list(reversed(rows)), {"x", "y"})
    assert first.target_slug == second.target_slug == "y", "lowest alias id must win"


# ---------------------------------------------------------------------------
# Cycles  (task §4 step 6)
# ---------------------------------------------------------------------------
def test_two_node_cycle_is_refused():
    r = classify_walk("a", _rows(("a", "b", 1), cycled=True), set())
    assert r.status == STATUS_CYCLE
    assert r.target_slug is None, "a cycle must never produce a redirect"


def test_three_node_cycle_is_refused():
    r = classify_walk("a", _rows(("a", "b", 1), ("b", "c", 2), cycled=True), set())
    assert r.status == STATUS_CYCLE


def test_cycle_does_not_hide_a_live_escape_path():
    """A→B, B→A, but A also aliases to a live 'c': the live path wins, no loop."""
    r = classify_walk(
        "a", _rows(("a", "b", 1), ("a", "c", 1), cycled=True), {"c"}
    )
    assert r.status == STATUS_VALID_DIRECT
    assert r.target_slug == "c"


# ---------------------------------------------------------------------------
# Depth bound  (task §4 step 5)
# ---------------------------------------------------------------------------
def test_depth_limit_refuses_rather_than_walking_forever():
    rows = [{"id": 1, "old_url": "product/a", "new_url": "product/b",
             "depth": MAX_ALIAS_DEPTH, "cycled": False}]
    r = classify_walk("a", rows, set())
    assert r.status == STATUS_DEPTH_EXCEEDED
    assert r.target_slug is None


def test_a_walk_that_reaches_the_limit_but_lands_on_a_product_still_resolves():
    """Refusing is for walks with nowhere to go, not a blanket depth veto."""
    rows = [{"id": 1, "old_url": "product/a", "new_url": "product/b",
             "depth": MAX_ALIAS_DEPTH, "cycled": False}]
    r = classify_walk("a", rows, {"b"})
    assert r.status == STATUS_VALID_CHAIN
    assert r.target_slug == "b"


# ---------------------------------------------------------------------------
# Broken aliases  (task §5)
# ---------------------------------------------------------------------------
def test_broken_alias_yields_no_redirect():
    r = classify_walk("old", _rows(("old", "deleted", 1)), set())
    assert r.status == STATUS_BROKEN_TARGET
    assert r.target_slug is None, "a deleted target must stay a 404, not be invented"


def test_chain_ending_in_a_deleted_product_is_broken():
    r = classify_walk(
        "a", _rows(("a", "b", 1), ("b", "gone", 2), ("gone", "gone2", 3)), set()
    )
    assert r.status == STATUS_BROKEN_TARGET
    assert r.target_slug is None


# ---------------------------------------------------------------------------
# No alias at all
# ---------------------------------------------------------------------------
def test_empty_walk_is_not_an_alias():
    assert classify_walk("never-seen", [], set()).status == STATUS_NO_ALIAS


# ---------------------------------------------------------------------------
# The live-product priority rule must not be re-derived from the walk
# (regression: a valid alias whose *target* is live was reported as a conflict)
# ---------------------------------------------------------------------------
def test_live_target_is_not_mistaken_for_a_conflict():
    r = classify_walk("old", _rows(("old", "current", 1)), {"current"})
    assert r.status == STATUS_VALID_DIRECT
    assert r.target_slug == "current"
