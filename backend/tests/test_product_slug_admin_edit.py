"""Admin-driven product slug changes.

The Product Card's Slug field already existed and was already sent to
``PUT /products/{id}/general`` — but the endpoint wrote the column straight
through, so changing a product's slug moved its URL and left the old one
returning 404. These tests pin the behaviour that fixes that:

1. a slug change moves the product **and** records a 301 alias for the old URL;
2. the two land in **one transaction** — a failure in either rolls both back;
3. an explicit admin slug is **never** silently rewritten to ``slug-2``;
4. it is normalised by the central transliterator, not a second algorithm;
5. ``ix_products_slug`` is the real guarantee against a concurrent writer.

The service tests use the transactional ``db_cursor`` fixture. The endpoint
tests need a *real* commit, so they use their own connection to the test
database and clean up after themselves — they must never commit the fixture's
outer transaction, which would defeat its rollback.
"""

import os

import psycopg2
import psycopg2.extras
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.product_slug import (
    PRODUCT_SLUG_MAX_LENGTH,
    SlugChangeError,
    change_product_slug,
    normalize_explicit_product_slug,
    record_slug_alias,
)
import app.services.product_slug as slug_mod

pytestmark = pytest.mark.integration

# Distinctive prefix so cleanup can never touch a pre-existing row.
P = "zzslugtest"

# Points at the dedicated test database; never the dev/production one.
_TEST_DSN = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+asyncpg://gadgeto_test:gadgeto_test@localhost:5432/gadgeto_test",
).replace("+asyncpg", "")


@pytest.fixture(autouse=True)
def _purge_test_rows():
    """Remove any leftover test rows before and after each test.

    These tests commit on their own connection, so a hard failure could leave a
    row behind. A stale row would then collide with the next run's slug and
    produce a confusing failure, so the prefix is swept unconditionally. Scoped
    to the test database by the ``P`` prefix; it can never touch real data.
    """
    dsn = _TEST_DSN
    con = psycopg2.connect(dsn, connect_timeout=10)
    con.autocommit = True
    cur = con.cursor()
    try:
        cur.execute("DELETE FROM url_aliases WHERE old_url LIKE %s OR new_url LIKE %s",
                    (f"product/{P}%", f"product/{P}%"))
        cur.execute("DELETE FROM url_aliases WHERE old_url = 'product/telefon-samsung-galaxy' "
                    "OR new_url = 'product/telefon-samsung-galaxy'")
        cur.execute("DELETE FROM products WHERE slug LIKE %s", (f"{P}%",))
        cur.execute("DELETE FROM products WHERE slug = 'telefon-samsung-galaxy'")
        yield
        cur.execute("DELETE FROM url_aliases WHERE old_url LIKE %s OR new_url LIKE %s",
                    (f"product/{P}%", f"product/{P}%"))
        cur.execute("DELETE FROM url_aliases WHERE old_url = 'product/telefon-samsung-galaxy' "
                    "OR new_url = 'product/telefon-samsung-galaxy'")
        cur.execute("DELETE FROM products WHERE slug LIKE %s", (f"{P}%",))
        cur.execute("DELETE FROM products WHERE slug = 'telefon-samsung-galaxy'")
    finally:
        cur.close()
        con.close()


def _mkproduct(cur, slug, name="Test"):
    cur.execute(
        "INSERT INTO products (name, slug, price, currency, stock_qty, is_active, "
        "is_visible, status, created_at, updated_at) "
        "VALUES (%s, %s, 1, 'UAH', 1, TRUE, TRUE, 'PUBLISHED', NOW(), NOW()) RETURNING id",
        (name, slug),
    )
    return cur.fetchone()["id"]


def _slug_of(cur, pid):
    cur.execute("SELECT slug FROM products WHERE id=%s", (pid,))
    return cur.fetchone()["slug"]


def _alias(cur, old_slug):
    cur.execute("SELECT new_url FROM url_aliases WHERE old_url=%s", (f"product/{old_slug}",))
    row = cur.fetchone()
    return row["new_url"] if row else None


# ---------------------------------------------------------------------------
# 1-4: service behaviour
# ---------------------------------------------------------------------------
def test_changed_slug_moves_product_and_creates_alias(db_cursor):
    pid = _mkproduct(db_cursor, f"{P}-alpha")
    new, old = change_product_slug(db_cursor, pid, "bravo")
    assert (new, old) == ("bravo", f"{P}-alpha")
    assert _slug_of(db_cursor, pid) == "bravo"
    assert _alias(db_cursor, f"{P}-alpha") == "product/bravo"


def test_alias_is_not_created_for_a_no_op(db_cursor):
    """Same slug: no write, no alias — not even a duplicate row."""
    pid = _mkproduct(db_cursor, f"{P}-same")
    new, old = change_product_slug(db_cursor, pid, f"{P}-same")
    assert (new, old) == (f"{P}-same", None)
    assert _alias(db_cursor, f"{P}-same") is None


def test_empty_slug_is_rejected(db_cursor):
    pid = _mkproduct(db_cursor, f"{P}-keep")
    for bad in ("", "   ", None, "***"):
        with pytest.raises(SlugChangeError):
            change_product_slug(db_cursor, pid, bad)
    assert _slug_of(db_cursor, pid) == f"{P}-keep"


def test_invalid_slug_goes_through_the_central_normalizer(db_cursor):
    """Cyrillic, punctuation and case are handled by app.utils.slugify."""
    pid = _mkproduct(db_cursor, f"{P}-norm")
    new, _ = change_product_slug(db_cursor, pid, "  Телефон Samsung Galaxy!  ")
    assert new == "telefon-samsung-galaxy"


def test_normalizer_output_matches_the_central_slugify(db_cursor):
    """The admin path must not have its own transliteration."""
    from app.utils.slugify import slugify

    for raw in ["Телефон Samsung", "My Slug!!!", "Їжак Смартфон", "  a  b  "]:
        assert normalize_explicit_product_slug(raw) == slugify(
            raw.strip(), fallback="", max_length=PRODUCT_SLUG_MAX_LENGTH
        )


def test_long_slug_is_capped_not_rejected(db_cursor):
    pid = _mkproduct(db_cursor, f"{P}-cap")
    new, _ = change_product_slug(db_cursor, pid, "a" * 300)
    assert len(new) == PRODUCT_SLUG_MAX_LENGTH


def test_duplicate_slug_is_rejected_and_never_suffixed(db_cursor):
    """The case the task calls out: B wants A's slug; B must not become a-2."""
    _mkproduct(db_cursor, f"{P}-taken")
    b = _mkproduct(db_cursor, f"{P}-other")
    with pytest.raises(SlugChangeError) as exc:
        change_product_slug(db_cursor, b, f"{P}-taken")
    assert f"{P}-taken" in str(exc.value)
    assert _slug_of(db_cursor, b) == f"{P}-other", "the product must be untouched"
    assert f"{P}-taken-2" not in _slug_of(db_cursor, b)


def test_product_may_keep_its_own_slug(db_cursor):
    """Re-saving the identical slug is a no-op, not a self-collision."""
    pid = _mkproduct(db_cursor, f"{P}-mine")
    new, old = change_product_slug(db_cursor, pid, f"{P}-mine")
    assert old is None
    assert _slug_of(db_cursor, pid) == f"{P}-mine"


def test_multiple_sequential_changes_keep_every_alias(db_cursor):
    """a -> b -> c -> d: history is preserved, the resolver chains it."""
    pid = _mkproduct(db_cursor, f"{P}-seq-a")
    change_product_slug(db_cursor, pid, f"{P}-seq-b")
    change_product_slug(db_cursor, pid, f"{P}-seq-c")
    new, old = change_product_slug(db_cursor, pid, f"{P}-seq-d")
    assert (new, old) == (f"{P}-seq-d", f"{P}-seq-c")
    assert _alias(db_cursor, f"{P}-seq-a") == f"product/{P}-seq-b"
    assert _alias(db_cursor, f"{P}-seq-b") == f"product/{P}-seq-c"
    assert _alias(db_cursor, f"{P}-seq-c") == f"product/{P}-seq-d"


def test_earlier_alias_is_never_overwritten(db_cursor):
    """First change wins, matching import_runner's convention."""
    assert record_slug_alias(db_cursor, f"{P}-first", "x1") is True
    assert record_slug_alias(db_cursor, f"{P}-first", "x2") is False
    assert _alias(db_cursor, f"{P}-first") == "product/x1"


def test_slug_move_on_a_product_that_had_none_creates_no_alias(db_cursor):
    """There is no old URL to protect, so there is nothing to alias."""
    cur = db_cursor
    cur.execute(
        "INSERT INTO products (name, slug, price, currency, stock_qty, is_active, "
        "is_visible, status, created_at, updated_at) "
        "VALUES ('No slug', '', 1, 'UAH', 1, TRUE, TRUE, 'PUBLISHED', NOW(), NOW()) RETURNING id"
    )
    pid = cur.fetchone()["id"]
    new, old = change_product_slug(cur, pid, f"{P}-fresh")
    assert (new, old) == (f"{P}-fresh", None)
    assert _alias(cur, "") is None


# ---------------------------------------------------------------------------
# 5: rollback
# ---------------------------------------------------------------------------
#
# These use SAVEPOINTs. A plain connection-wide rollback would also discard the
# rows the test itself created, which would make the assertion vacuous: the
# product would be gone rather than "unchanged". Rolling back to a savepoint
# undoes only the operation under test.


def test_rollback_when_alias_insert_fails(db_cursor, monkeypatch):
    """Alias failure must undo the slug move — no orphaned URL."""
    pid = _mkproduct(db_cursor, f"{P}-rb1")

    def boom(*a, **kw):
        raise RuntimeError("alias insert exploded")

    monkeypatch.setattr(slug_mod, "record_slug_alias", boom)
    db_cursor.execute("SAVEPOINT sp_alias")
    with pytest.raises(RuntimeError):
        change_product_slug(db_cursor, pid, f"{P}-rb1-new")
    db_cursor.execute("ROLLBACK TO SAVEPOINT sp_alias")
    monkeypatch.undo()

    assert _slug_of(db_cursor, pid) == f"{P}-rb1", "the slug move must be undone"
    assert _alias(db_cursor, f"{P}-rb1") is None, "no alias may survive"


def test_rollback_when_the_field_update_fails(ed_client, ed_products):
    """A failure *after* the alias must roll the alias back too.

    This drives the real endpoint, so the ordering under test is the production
    one: slug move + alias first, field writes second, one commit at the end.
    """
    pid = ed_products(f"{P}-rb2")
    import app.api.admin.product_editor as pe

    original = pe._apply_update

    def explode(*a, **kw):
        raise RuntimeError("field update exploded")

    pe._apply_update = explode
    try:
        with pytest.raises(RuntimeError):
            pe.ed_general(pid, {"slug": f"{P}-rb2-new", "name": "Renamed"}, _u=None)
    finally:
        pe._apply_update = original

    assert _read(ed_client, pid, "slug") == f"{P}-rb2", "slug must be unchanged"
    assert _alias_on(ed_client, f"{P}-rb2") is None, "alias must be rolled back"
    assert _read(ed_client, pid, "name") != "Renamed", "no field may be half-written"


def test_unique_index_rejects_a_duplicate(db_cursor):
    """ix_products_slug is the hard guarantee, independent of the pre-check."""
    a = _mkproduct(db_cursor, f"{P}-uq-a")
    b = _mkproduct(db_cursor, f"{P}-uq-b")
    with pytest.raises(psycopg2.errors.UniqueViolation):
        db_cursor.execute("UPDATE products SET slug=%s WHERE id=%s", (f"{P}-uq-a", b))
    db_cursor.connection.rollback()


# ---------------------------------------------------------------------------
# 6: endpoint behaviour (real connection, real commit/rollback)
# ---------------------------------------------------------------------------


@pytest.fixture
def ed_client(monkeypatch):
    """Point the editor endpoint at a *real* connection to the test database.

    ``ed_general`` opens its own connection and commits, so it cannot share the
    ``db_cursor`` fixture's transaction — committing that would defeat the
    fixture's rollback and leak rows into the test database.
    """
    import app.api.admin.product_editor as pe

    dsn = _TEST_DSN

    def fake_conn():
        con = psycopg2.connect(dsn, connect_timeout=10)
        con.autocommit = True
        return con

    monkeypatch.setattr(pe, "_ed_conn", fake_conn)
    return dsn


@pytest.fixture
def ed_products(ed_client):
    """Create products through their own connection, and clean them up after."""
    created: list[int] = []
    seen_slugs: set[str] = set()
    con = psycopg2.connect(ed_client, connect_timeout=10)
    con.autocommit = True
    cur = con.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    def _make(slug):
        cur.execute(
            "INSERT INTO products (name, slug, price, currency, stock_qty, is_active, "
            "is_visible, status, created_at, updated_at) "
            "VALUES ('Test', %s, 1, 'UAH', 1, TRUE, TRUE, 'PUBLISHED', NOW(), NOW()) "
            "RETURNING id",
            (slug,),
        )
        pid = cur.fetchone()["id"]
        created.append(pid)
        seen_slugs.add(slug)
        return pid

    try:
        yield _make
    finally:
        for pid in created:
            cur.execute("SELECT slug FROM products WHERE id=%s", (pid,))
            row = cur.fetchone()
            if row and row["slug"].startswith(P):
                cur.execute("DELETE FROM url_aliases WHERE old_url=%s",
                            (f"product/{row['slug']}",))
            cur.execute("DELETE FROM url_aliases WHERE old_url LIKE %s", (f"product/{P}%",))
        cur.execute("DELETE FROM products WHERE id = ANY(%s) AND slug LIKE %s",
                    (created, f"{P}%"))
        cur.close()
        con.close()


def _read(dsn, pid, column):
    con = psycopg2.connect(dsn, connect_timeout=10)
    try:
        cur = con.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(f"SELECT {column} FROM products WHERE id=%s", (pid,))
        return cur.fetchone()[column]
    finally:
        con.close()


def _alias_on(dsn, old_slug):
    con = psycopg2.connect(dsn, connect_timeout=10)
    try:
        cur = con.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute("SELECT new_url FROM url_aliases WHERE old_url=%s",
                    (f"product/{old_slug}",))
        row = cur.fetchone()
        return row["new_url"] if row else None
    finally:
        con.close()


def test_endpoint_changes_slug_and_records_alias(ed_client, ed_products):
    pid = ed_products(f"{P}-api-a")
    import app.api.admin.product_editor as pe
    assert pe.ed_general(pid, {"slug": f"{P}-api-b"}, _u=None) == {"ok": True}
    assert _read(ed_client, pid, "slug") == f"{P}-api-b"
    assert _alias_on(ed_client, f"{P}-api-a") == f"product/{P}-api-b"


def test_endpoint_omitting_slug_preserves_it(ed_client, ed_products):
    pid = ed_products(f"{P}-api-keep")
    import app.api.admin.product_editor as pe
    pe.ed_general(pid, {"name": "Just a rename"}, _u=None)
    assert _read(ed_client, pid, "slug") == f"{P}-api-keep"
    assert _alias_on(ed_client, f"{P}-api-keep") is None


def test_endpoint_no_op_writes_nothing(ed_client, ed_products):
    pid = ed_products(f"{P}-api-noop")
    import app.api.admin.product_editor as pe
    pe.ed_general(pid, {"slug": f"{P}-api-noop"}, _u=None)
    assert _read(ed_client, pid, "slug") == f"{P}-api-noop"
    assert _alias_on(ed_client, f"{P}-api-noop") is None


def test_endpoint_rejects_empty_slug_with_400(ed_client, ed_products):
    pid = ed_products(f"{P}-api-empty")
    import app.api.admin.product_editor as pe
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        pe.ed_general(pid, {"slug": "   "}, _u=None)
    assert exc.value.status_code == 400
    assert _read(ed_client, pid, "slug") == f"{P}-api-empty"


def test_endpoint_rejects_duplicate_slug_with_400(ed_client, ed_products):
    ed_products(f"{P}-api-owner")
    other = ed_products(f"{P}-api-other")
    import app.api.admin.product_editor as pe
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        pe.ed_general(other, {"slug": f"{P}-api-owner"}, _u=None)
    assert exc.value.status_code == 400
    assert "вже використовується" in exc.value.detail
    assert _read(ed_client, other, "slug") == f"{P}-api-other"
    assert _alias_on(ed_client, f"{P}-api-other") is None


def test_endpoint_maps_unique_violation_to_400(ed_client, ed_products, monkeypatch):
    """The race case: the pre-check passed, the index says no."""
    pid = ed_products(f"{P}-api-race")
    import app.api.admin.product_editor as pe
    from fastapi import HTTPException

    # Force a genuine violation against a second, pre-existing row: the
    # "pre-check passed but the index disagreed" race.
    cur = con = psycopg2.connect(ed_client, connect_timeout=10)
    con.autocommit = True
    c = con.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    c.execute(
        "INSERT INTO products (name, slug, price, currency, stock_qty, is_active, "
        "is_visible, status, created_at, updated_at) "
        "VALUES ('Blocker', %s, 1, 'UAH', 1, TRUE, TRUE, 'PUBLISHED', NOW(), NOW()) "
        "RETURNING id",
        (f"{P}-api-blocker",),
    )
    blocker = c.fetchone()["id"]

    def fake_change(cur, product_id, raw):
        # No friendly pre-check here at all — go straight for the duplicate.
        cur.execute(
            "UPDATE products SET slug=%s WHERE id=%s", (f"{P}-api-blocker", product_id)
        )
        return f"{P}-api-blocker", "old"

    monkeypatch.setattr(pe, "change_product_slug", fake_change)
    try:
        with pytest.raises(HTTPException) as exc:
            pe.ed_general(pid, {"slug": f"{P}-api-race"}, _u=None)
        assert exc.value.status_code == 400
        assert "вже використовується" in exc.value.detail
        assert _read(ed_client, pid, "slug") == f"{P}-api-race", "must be unchanged"
    finally:
        c.execute("DELETE FROM products WHERE id=%s", (blocker,))
        c.close()
        con.close()


def test_endpoint_normalizes_via_central_slugify(ed_client, ed_products):
    pid = ed_products(f"{P}-api-cyr")
    import app.api.admin.product_editor as pe
    pe.ed_general(pid, {"slug": "Телефон Samsung Galaxy!"}, _u=None)
    assert _read(ed_client, pid, "slug") == "telefon-samsung-galaxy"


def test_tcols_works_with_real_dict_cursor(ed_client, ed_products):
    """Regression: a duplicate _tcols helper used r[0] and broke ed_general (500)."""
    import app.api.admin.product_editor as pe

    pid = ed_products(f"{P}-tcols")
    con = pe._ed_conn()
    cur = pe._ed_cursor(con)
    try:
        cols = pe._tcols(cur, "products")
        assert "name" in cols
        assert "slug" in cols
    finally:
        cur.close()
        con.close()
    assert pe.ed_general(
        pid,
        {
            "name": "Renamed",
            "sku": "SKU-1",
            "slug": f"{P}-tcols",
            "status": "PUBLISHED",
        },
        _u=None,
    ) == {"ok": True}
    assert _read(ed_client, pid, "name") == "Renamed"
