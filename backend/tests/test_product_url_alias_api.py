"""HTTP contract of ``GET /api/v1/resolve-alias``.

This is the endpoint ``import_runner``'s comment has always promised, and the
one the storefront middleware calls before issuing a 301. The tests below pin
the *contract* rather than the resolver internals:

* ``redirect`` is the single field a caller must branch on;
* it is ``true`` only for VALID_DIRECT / VALID_CHAIN, i.e. only when a live
  product is actually reachable;
* the endpoint is a **synchronous** ``def`` — it uses psycopg2, so FastAPI must
  run it in the threadpool rather than on the event loop (project rule 04).

Routing behaviour that the middleware owns (301 status, locale prefix, query
string) is verified end-to-end against the running frontend, not here.
"""

import pytest
from fastapi.testclient import TestClient

from app.api.v1.catalog_new import resolve_alias
from app.main import app

client = TestClient(app)

pytestmark = pytest.mark.integration

REDIRECTABLE = {"VALID_DIRECT", "VALID_CHAIN"}


@pytest.fixture
def seed(db_cursor):
    def _seed(products=(), aliases=()):
        for slug in products:
            db_cursor.execute(
                "INSERT INTO products (name, slug, price, currency, stock_qty, "
                "is_active, is_visible, status, created_at, updated_at) "
                "VALUES (%s, %s, 1, 'UAH', 1, TRUE, TRUE, 'PUBLISHED', NOW(), NOW())",
                (slug, slug),
            )
        for old, new in aliases:
            db_cursor.execute(
                "INSERT INTO url_aliases (old_url, new_url, http_status, created_at, "
                "updated_at) VALUES (%s, %s, 301, NOW(), NOW())",
                (f"product/{old}", f"product/{new}"),
            )
        return db_cursor

    return _seed


def _resolve(monkeypatch, cur, slug):
    """Call the endpoint with the transactional test cursor injected."""
    from app.core.db_connect import get_cursor_dep

    def _fake_dep():
        yield cur

    app.dependency_overrides[get_cursor_dep] = _fake_dep
    try:
        return client.get("/api/v1/resolve-alias", params={"slug": slug})
    finally:
        app.dependency_overrides.pop(get_cursor_dep, None)


# ---------------------------------------------------------------------------
def test_endpoint_is_synchronous_def():
    """Rule 04: psycopg2 in an endpoint must not run on the event loop."""
    import inspect

    assert not inspect.iscoroutinefunction(resolve_alias), (
        "resolve_alias performs synchronous psycopg2 work and must stay a "
        "plain 'def' so FastAPI runs it in the threadpool"
    )


def test_valid_direct_alias_is_redirectable(monkeypatch, seed):
    cur = seed(products=["current"], aliases=[("old", "current")])
    body = _resolve(monkeypatch, cur, "old").json()
    assert body["redirect"] is True
    assert body["status"] == "VALID_DIRECT"
    assert body["target"] == "current"


def test_chain_returns_the_final_target_in_one_hop(monkeypatch, seed):
    cur = seed(products=["d"], aliases=[("a", "b"), ("b", "c"), ("c", "d")])
    body = _resolve(monkeypatch, cur, "a").json()
    assert body["target"] == "d", "must be the final product, not the middle hop"
    assert body["status"] == "VALID_CHAIN"
    assert body["depth"] == 3


def test_live_product_is_never_redirectable(monkeypatch, seed):
    """foo is a live product and an alias claims foo -> bar: serve foo."""
    cur = seed(products=["foo", "bar"], aliases=[("foo", "bar")])
    body = _resolve(monkeypatch, cur, "foo").json()
    assert body["redirect"] is False
    assert body["status"] == "CURRENT_SLUG_CONFLICT"
    assert body["target"] is None


def test_broken_alias_is_not_redirectable(monkeypatch, seed):
    """A deleted target must fall through to a normal 404, not a redirect."""
    cur = seed(aliases=[("old", "deleted")])
    body = _resolve(monkeypatch, cur, "old").json()
    assert body["redirect"] is False
    assert body["status"] == "BROKEN_TARGET"
    assert body["target"] is None


def test_cycle_is_not_redirectable(monkeypatch, seed):
    cur = seed(aliases=[("a", "b"), ("b", "a")])
    body = _resolve(monkeypatch, cur, "a").json()
    assert body["redirect"] is False
    assert body["status"] == "CYCLE"
    assert body["target"] is None


def test_unknown_slug_is_not_redirectable(monkeypatch, seed):
    cur = seed(products=["live"])
    body = _resolve(monkeypatch, cur, "never-seen").json()
    assert body["redirect"] is False
    assert body["status"] == "NO_ALIAS"


def test_slug_is_required(monkeypatch, seed):
    cur = seed()
    assert _resolve(monkeypatch, cur, "").status_code == 422


def test_overlong_slug_is_rejected(monkeypatch, seed):
    cur = seed()
    assert _resolve(monkeypatch, cur, "x" * 300).status_code == 422


def test_response_does_not_leak_product_data(monkeypatch, seed):
    """The endpoint is public: it must expose the mapping and nothing more."""
    cur = seed(products=["current"], aliases=[("old", "current")])
    body = _resolve(monkeypatch, cur, "old").json()
    assert set(body) == {"slug", "target", "status", "depth", "redirect"}


def test_every_non_redirect_status_refuses(monkeypatch, seed):
    """Whatever the input, `redirect` is true exactly when a product is reachable."""
    cur = seed(
        products=["live", "target"],
        aliases=[("direct", "target"), ("conflict", "target"), ("broken", "gone")],
    )
    for slug in ["direct", "conflict", "broken", "live", "unknown"]:
        body = _resolve(monkeypatch, cur, slug).json()
        assert body["redirect"] is (body["status"] in REDIRECTABLE)
        assert (body["target"] is not None) is body["redirect"]
