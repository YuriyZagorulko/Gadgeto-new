"""Batch-transaction regression tests for ImportRunner.persist_batch().

Verifies the performance refactor without touching the database:

* A -> success, B -> error, C -> success  =>  A saved, B rolled back to
  its SAVEPOINT, C saved, transaction usable afterwards (no aborted state).
* 1000 products -> exactly ONE COMMIT for the whole batch (plus no
  per-product COMMIT).
* persist_batch_size defaults: dclink=1000, others smaller.
* RealDictCursor compatibility: batch helpers must read rows as dicts
  (``row['id']``), not ``row[0]`` — regression for import #117 where every
  product failed with ``KeyError(0)`` (``"DCL-xxx: 0"``).
* Counter semantics (import #117 audit scenarios): 4280 successes over
  5 batches (1000x4 + 280) must give failed=0/errors=0; single and
  multi-batch single-error cases must give failed=1/errors=1.
* The category query in ``_refresh_seo_metadata`` must reference only real
  ``categories`` columns — regression for commit 3125378, which ordered by a
  non-existent ``udt_name`` and made EVERY product fail to persist for every
  supplier (``column "udt_name" does not exist``).

Uses fakes injected via monkeypatched psycopg2.connect in the
app.imports.import_runner module (no DB required).
"""
from types import SimpleNamespace

import pytest

from app.imports import import_runner as runner_mod
from app.imports.import_runner import (
    ImportRunner,
    get_persist_batch_size,
)


class FakeCursor:
    """Mimics a psycopg2 RealDictCursor (dict rows, like the real batch path)."""

    def __init__(self, conn, fail_on=()):
        self.conn = conn
        self.fail_on = set(fail_on)
        self.statements = []
        self._next_id = 1000
        self.rowcount = 0

    def execute(self, sql, params=None):
        text = str(sql)
        self.statements.append(text)
        upper = text.strip().upper()
        if upper.startswith("SAVEPOINT"):
            self.conn.savepoints.append(text)
            return
        if upper.startswith("RELEASE SAVEPOINT"):
            self.conn.releases.append(text)
            return
        if upper.startswith("ROLLBACK TO SAVEPOINT"):
            self.conn.rollbacks_to.append(text)
            return
        if "FROM PRODUCTS WHERE SUPPLIER_ID" in upper:
            self._pending_fetch = None
            return  # fetchone -> None (new product)
        if "FROM PRODUCTS WHERE SLUG" in upper:
            # Slug-existence probe issued by services.product_slug
            # (unique_product_slug). This fake has no products table, so every
            # candidate is free. Without this branch the probe fell through to
            # the generic case below and reported "taken", which sent the
            # collision loop up to its 10,000-attempt ceiling.
            self._pending_fetch = None
            return  # fetchone -> None (slug is free)
        if "RETURNING ID" in upper:
            if params and any(
                isinstance(p, str) and p in self.fail_on for p in params
            ):
                raise RuntimeError(f"boom on {params!r}")
            self._next_id += 1
            self._pending_fetch = {"id": self._next_id}
            return
        if params and any(
            isinstance(p, str) and p in self.fail_on for p in params
        ):
            raise RuntimeError(f"boom on {params!r}")
        self._pending_fetch = {"id": self._next_id}

    def fetchone(self):
        return getattr(self, "_pending_fetch", {"id": 1})

    def fetchall(self):
        return []

    def __iter__(self):
        return iter([])

    def close(self):
        return None


class FakeConn:
    def __init__(self, fail_on=()):
        self.fail_on = set(fail_on)
        self.commits = 0
        self.rollbacks = 0
        self.closed = False
        self.autocommit = True
        self.savepoints = []
        self.releases = []
        self.rollbacks_to = []
        self.cur = FakeCursor(self, fail_on=fail_on)

    def cursor(self, cursor_factory=None):
        return self.cur

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


def _product(sku, name="Test Product", attrs=(), images=()):
    return SimpleNamespace(
        supplier_sku=sku,
        sku=f"DCL-{sku}",
        name=name,
        description="d",
        short_description="",
        price=1000,
        old_price=None,
        category_path="",
        images=list(images),
        brand="",
        in_stock=True,
        attributes=list(attrs),
        seo_title="",
        seo_description="",
        focus_keyphrase="",
    )


@pytest.fixture
def patched(monkeypatch):
    conns = []

    def fake_connect(*a, **k):
        fail = getattr(fake_connect, "fail_on", ())
        c = FakeConn(fail_on=fail)
        conns.append(c)
        return c

    fake_connect.fail_on = ()
    monkeypatch.setattr(runner_mod.psycopg2, "connect", fake_connect)
    # Neutralize helpers that would otherwise hit SQL details.
    monkeypatch.setattr(ImportRunner, "create_category",
                        lambda self, name, cur=None: 7)
    monkeypatch.setattr(ImportRunner, "_resolve_brand",
                        lambda self, cur, prod, existing=None: None)
    monkeypatch.setattr(runner_mod, "_unique_slug",
                        lambda cur, base, table, column="slug": f"{base}-u")
    from app.imports import brand_resolver as br_mod
    monkeypatch.setattr(br_mod.BrandResolver, "_load_brand_cache",
                        lambda self, cur=None: {})
    return conns, fake_connect


def test_savepoint_isolation_abc(patched):
    conns, fake_connect = patched
    fake_connect.fail_on = ("FAILSKU",)
    r = ImportRunner(supplier_id=1, supplier_code="dclink",
                     persist_batch_size=1000)
    products = [
        _product("A-1"),
        _product("FAILSKU"),  # raises inside INSERT (supplier_sku param)
        _product("C-3"),
    ]
    out = r.persist_batch(products)
    assert [s for s, _ in out] == ["created", "error", "created"]
    assert r.created == 2
    assert r.failed == 1
    conn = conns[0]
    # Exactly one batch connection, one COMMIT, no full ROLLBACK.
    assert len(conns) == 1
    assert conn.commits == 1
    assert conn.rollbacks == 0
    # Per-product savepoint discipline: 3 savepoints, B rolled back,
    # all released, transaction usable (C persisted after B's failure).
    assert len(conn.savepoints) == 3
    assert conn.rollbacks_to == ["ROLLBACK TO SAVEPOINT batch_product_1"]
    assert len(conn.releases) == 3
    assert conn.closed


def test_thousand_products_single_commit(patched):
    conns, _ = patched
    r = ImportRunner(supplier_id=1, supplier_code="dclink",
                     persist_batch_size=1000)
    products = [_product(f"SKU-{i:05d}") for i in range(1000)]
    out = r.persist_batch(products)
    assert len(out) == 1000
    assert r.created == 1000
    assert r.failed == 0
    assert len(conns) == 1
    assert conns[0].commits == 1
    assert conns[0].rollbacks == 0


def test_batch_sizes_per_supplier():
    assert get_persist_batch_size("dclink") == 1000
    assert get_persist_batch_size("DCLINK") == 1000
    assert get_persist_batch_size("itlink") == 200
    assert get_persist_batch_size("brain") == 100
    assert ImportRunner(1, "dclink").persist_batch_size == 1000
    assert ImportRunner(1, "itlink").persist_batch_size == 200


def test_realdict_cursor_row_access_no_keyerror(patched):
    """Regression for import #117: helpers used ``row[0]`` on RealDictCursor.

    With dict rows, ``row[0]`` raises ``KeyError(0)`` whose str() is ``'0'`` —
    exactly the ``"DCL-xxx: 0"`` error text stored for all 10606 products.
    The FakeCursor returns dict rows (like the real batch cursor), so this
    test exercises the real helper SQL paths end-to-end.
    """
    r = ImportRunner(supplier_id=1, supplier_code="dclink")

    class DictCursor:
        def execute(self, sql, params=None):
            self._sql = str(sql)

        def fetchone(self):
            if "RETURNING id" in self._sql:
                return {"id": 42}
            return {"id": 7}

        def fetchall(self):
            return []

        def __iter__(self):
            return iter([])

    cur = DictCursor()
    assert r.create_category("Комплектуючі", cur) == 7
    assert r.create_attribute("Колір", cur) == 7
    # Same DictCursor returns {"id": 7} for the value lookup (existing row),
    # so the helper must return 7 without raising KeyError(0).
    assert r.create_attribute_value(9, "Чорний", cur) == 7


def test_import117_counter_semantics_five_batches_all_success(patched):
    """Import #117 shape (1000x4 + 280, all success) must give failed=0."""
    conns, _ = patched
    r = ImportRunner(supplier_id=1, supplier_code="dclink",
                     persist_batch_size=1000)
    batches = [[_product(f"B{b}-SKU-{i:04d}") for i in range(1000)]
               for b in range(4)]
    batches.append([_product(f"B4-SKU-{i:04d}") for i in range(280)])
    processed = 0
    for chunk in batches:
        r.persist_batch(chunk)
        processed += len(chunk)
    assert processed == 4280
    assert r.created == 4280
    assert r.failed == 0
    assert r.errors == []
    # One COMMIT per batch chunk (4x1000 + 1x280) — batch size never leaks
    # into the error counters.
    assert [c.commits for c in conns] == [1, 1, 1, 1, 1]


def test_single_batch_one_error_counts_once(patched):
    """1000 products with 1 failure -> processed=1000, failed=1, errors=1."""
    conns, fake_connect = patched
    fake_connect.fail_on = ("BAD-1",)
    r = ImportRunner(supplier_id=1, supplier_code="dclink",
                     persist_batch_size=1000)
    products = ([_product(f"OK-{i:04d}") for i in range(999)]
                + [_product("BAD-1")])
    out = r.persist_batch(products)
    assert len(out) == 1000
    assert r.created == 999
    assert r.failed == 1
    assert len(r.errors) == 1
    assert len(conns) == 1 and conns[0].commits == 1


def test_three_batches_one_error_in_first(patched):
    """999+1 | 1000 | 1000 -> processed=3000, failed=1, errors=1."""
    conns, fake_connect = patched
    fake_connect.fail_on = ("BAD-1",)
    r = ImportRunner(supplier_id=1, supplier_code="dclink",
                     persist_batch_size=1000)
    processed = 0
    b1 = [_product(f"A-{i:04d}") for i in range(999)] + [_product("BAD-1")]
    b2 = [_product(f"C-{i:04d}") for i in range(1000)]
    b3 = [_product(f"D-{i:04d}") for i in range(1000)]
    for chunk in (b1, b2, b3):
        r.persist_batch(chunk)
        processed += len(chunk)
    assert processed == 3000
    assert r.created == 2999
    assert r.failed == 1
    assert len(r.errors) == 1
    assert [c.commits for c in conns] == [1, 1, 1]


def test_legacy_single_product_still_commits(patched):
    conns, _ = patched
    r = ImportRunner(supplier_id=1, supplier_code="dclink")
    status, _ = r.persist_product(_product("SOLO-1"))
    assert status == "created"
    assert len(conns) == 1
    assert conns[0].commits == 1


# --- regression: commit 3125378 ordered categories by a non-existent column ---
class _RecordingCursor:
    """Records executed SQL; returns dict rows for the categories lookup."""

    def __init__(self, category_names):
        self._category_names = list(category_names)
        self.sql = []

    def execute(self, sql, params=None):
        self.sql.append(str(sql))

    def fetchone(self):
        return None

    def fetchall(self):
        return [{"name": n} for n in self._category_names]


def test_catalog_transaction_commits_once_after_the_run(patched):
    """Offer writes stay invisible until the run commits, and roll back together."""
    conns, _ = patched
    r = ImportRunner(supplier_id=1, supplier_code="dclink",
                     persist_batch_size=1000)
    r.begin_catalog_transaction()
    out = r.persist_batch([_product("A-1"), _product("B-2")])
    assert [s for s, _ in out] == ["created", "created"]
    assert conns[0].commits == 0
    assert conns[0].closed is False
    r.seen_feed_skus.update({"A-1", "B-2"})
    r.finalize(feed_complete=True)
    assert conns[0].commits == 0
    r.commit_catalog_transaction()
    assert conns[0].commits == 1
    assert conns[0].closed is True


def test_catalog_transaction_rollback_discards_the_batch(patched):
    conns, _ = patched
    r = ImportRunner(supplier_id=1, supplier_code="dclink",
                     persist_batch_size=1000)
    r.begin_catalog_transaction()
    r.persist_batch([_product("A-1")])
    r.rollback_catalog_transaction()
    assert conns[0].commits == 0
    assert conns[0].rollbacks == 1
    assert conns[0].closed is True
    assert r._catalog_conn is None


def test_category_query_orders_by_id_not_missing_udt_name():
    """The SEO category lookup must only use real ``categories`` columns.

    Commit 3125378 shipped ``ORDER BY COALESCE(udt_name, id)``. ``udt_name``
    does not exist in ``categories``, so PostgreSQL raised
    ``column "udt_name" does not exist`` for EVERY product of EVERY supplier:
    the import reported thousands of failures and stored nothing. This pins the
    query to ``ORDER BY id`` (ancestors have smaller ids, so the path still
    comes back shallowest-first) and fails loudly if the bad column returns.
    """
    r = ImportRunner(supplier_id=1, supplier_code="dclink")
    prod = _product("SEO-1", name="Кабель HDMI 2 м")
    cur = _RecordingCursor(["Аудіо, фото, відео", "Кабелі"])

    r._refresh_seo_metadata(cur, prod, [233, 64])

    category_sql = [s for s in cur.sql if "FROM categories" in s]
    assert len(category_sql) == 1, f"expected one categories lookup, got {category_sql}"
    sql = category_sql[0]
    assert "udt_name" not in sql, f"queries a column that does not exist: {sql}"
    assert "ORDER BY id" in sql, f"category path must be ordered by id: {sql}"
    # Sanity: SEO metadata was still produced from those names.
    assert prod.seo_title, "SEO metadata was not produced"
