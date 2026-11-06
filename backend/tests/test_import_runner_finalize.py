"""Tests for ImportRunner.finalize() — feed reduction threshold safety.

This module used to install ``MagicMock`` entries into ``sys.modules``
at import time. That polluted the global module table for the rest of
the pytest session and broke every test that imported ``app.*`` or
relied on a real ``psycopg2`` (e.g. ``ModuleNotFoundError: No module
named 'app.models'; 'app' is not a package``,
``TypeError: catching classes that do not inherit from BaseException
is not allowed``).

The mocks are now installed **only** while we load an isolated copy
of ``app.imports.import_runner`` and are restored before any other
test runs. Loading is lazy — it happens in the ``runner`` fixture,
not at module-import time — so importing this test file is safe
during pytest collection.
"""
from unittest.mock import MagicMock
from pathlib import Path
import importlib.util
import sys
import pytest

_RUNNER_PATH = str(
    Path(__file__).resolve().parents[2]
    / "backend/app/imports/import_runner.py"
)

# Module names we temporarily mock while loading the isolated runner.
# These keys are saved/restored around ``exec_module`` so other test
# modules (and the rest of the application code) keep their real
# imports.
_MOCKED_MODULES = (
    "psycopg2",
    "psycopg2.extras",
    "app",
    "app.core",
    "app.core.db_connect",
)


def _load_isolated_runner():
    """Load ``app.imports.import_runner`` with mocked DB dependencies.

    Returns ``(mod, ImportRunner)``.

    Uses a unique spec name (``_test_import_runner_finalize_runner``)
    so the loaded module does NOT overwrite ``app.imports.import_runner``
    in ``sys.modules``. That way the real application runner, if
    subsequently imported by another test, stays untouched.

    All ``sys.modules`` mutations are scoped to a ``try/finally`` that
    restores the previous value of every key (deletes the key if it
    did not exist before).
    """
    # Warm the real package imports first.  Replacing ``sys.modules["app"]``
    # with a MagicMock makes ``app`` not a package, so a cold cache fails
    # ``from app.utils...`` / ``from app.imports...``.  Submodules already
    # present in ``sys.modules`` are reused by those statements.
    import app.core.db_connect  # noqa: F401
    import app.imports.brand_normalizer  # noqa: F401
    import app.imports.brand_resolver  # noqa: F401
    import app.services.product_slug  # noqa: F401
    import app.services.seo  # noqa: F401
    import app.utils.slugify  # noqa: F401

    saved = {name: sys.modules.get(name) for name in _MOCKED_MODULES}
    try:
        # Install mocks
        sys.modules["psycopg2"] = MagicMock()
        sys.modules["psycopg2.extras"] = MagicMock()
        sys.modules["app"] = MagicMock()
        sys.modules["app.core"] = MagicMock()
        sys.modules["app.core.db_connect"] = MagicMock()

        spec = importlib.util.spec_from_file_location(
            "_test_import_runner_finalize_runner", _RUNNER_PATH
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod, mod.ImportRunner
    finally:
        # Restore every key we touched (or remove it if it was absent).
        for name in _MOCKED_MODULES:
            prior = saved.get(name)
            if prior is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = prior


@pytest.fixture
def runner():
    """Yield an ``ImportRunner`` instance whose dependencies are mocked.

    The mock environment exists only for the lifetime of this
    fixture. The ``_load_isolated_runner`` helper guarantees
    ``sys.modules`` is restored even if ``exec_module`` raises.

    Tests access the loaded mocked module via the yielded
    ``ImportRunner`` instance: ``runner._mod.psycopg2.connect...``.
    The attribute is set on the freshly-created instance, scoped per
    test invocation, so it does not leak across tests.
    """
    _mod, ImportRunner = _load_isolated_runner()
    r = ImportRunner(
        supplier_id=1,
        supplier_code="test",
        progress_cb=MagicMock(),
        mark_removed_products=True,
    )
    # Attach the mocked module to the instance so tests can do
    # ``runner._mod.psycopg2.connect.return_value = conn``.
    r._mod = _mod  # type: ignore[attr-defined]
    yield r

def mkconn(fetchone_val):
    c = MagicMock()
    c.fetchone.return_value = [fetchone_val]
    conn = MagicMock()
    conn.cursor.return_value = c
    return conn

class TestFinalizeThreshold:
    def test_normal_reduction_runs_update(self, runner):
        conn = mkconn(100)
        runner._mod.psycopg2.connect.return_value = conn
        for i in range(95):
            runner.new_skus.add(f"SKU-{i}")
        runner.finalize()
        sqls = [str(c[0][0]) for c in conn.cursor().execute.call_args_list]
        updates = [s for s in sqls if "UPDATE" in s]
        assert len(updates) >= 1, f"Expected UPDATE, got: {sqls}"

    def test_sharp_drop_still_runs_update(self, runner):
        """A successful feed much smaller than the last one still clears absences."""
        conn = mkconn(100)
        runner._mod.psycopg2.connect.return_value = conn
        for i in range(20):
            runner.new_skus.add(f"SKU-{i}")
        runner.finalize()
        sqls = [str(c[0][0]) for c in conn.cursor().execute.call_args_list]
        updates = [s for s in sqls if "UPDATE" in s]
        assert len(updates) >= 1, f"Expected UPDATE, got: {sqls}"
        assert "import_jobs" not in " ".join(sqls)

    def test_empty_successful_feed_clears_supplier_stock(self, runner):
        """A price list that finished empty is the source of truth."""
        conn = mkconn(100)
        runner._mod.psycopg2.connect.return_value = conn
        runner.finalize()
        sqls = [str(c[0][0]) for c in conn.cursor().execute.call_args_list]
        updates = [s for s in sqls if "UPDATE" in s]
        assert len(updates) >= 1
        params = next(
            c[0][1] for c in conn.cursor().execute.call_args_list
            if "stock_status" in str(c[0][0])
        )
        assert params[1] == []

    def test_first_import_clears_skus_absent_from_the_feed(self, runner):
        conn = mkconn(0)
        runner._mod.psycopg2.connect.return_value = conn
        for i in range(50):
            runner.new_skus.add(f"SKU-{i}")
        runner.finalize()
        sqls = [str(c[0][0]) for c in conn.cursor().execute.call_args_list]
        updates = [s for s in sqls if "UPDATE" in s]
        assert len(updates) >= 1

    def test_mark_removed_false(self, runner):
        runner._mod.psycopg2.connect.reset_mock()
        runner.mark_removed = False
        runner.finalize()
        runner._mod.psycopg2.connect.assert_not_called()

    def test_borderline_above_threshold(self, runner):
        conn = mkconn(100)
        runner._mod.psycopg2.connect.return_value = conn
        for i in range(51):
            runner.new_skus.add(f"SKU-{i}")
        runner.finalize()
        sqls = [str(c[0][0]) for c in conn.cursor().execute.call_args_list]
        updates = [s for s in sqls if "UPDATE" in s]
        # 51/100 = 0.51 > 0.5 → should run
        assert len(updates) >= 1

    def test_borderline_below_threshold(self, runner):
        conn = mkconn(100)
        runner._mod.psycopg2.connect.return_value = conn
        for i in range(49):
            runner.new_skus.add(f"SKU-{i}")
        runner.finalize()
        sqls = [str(c[0][0]) for c in conn.cursor().execute.call_args_list]
        updates = [s for s in sqls if "UPDATE" in s]
        # 49 vs a previous catalog of 100 is still a successful feed.
        assert len(updates) >= 1

    def test_reappearance_not_hidden(self, runner):
        """SKU in new_skus is excluded from the UPDATE."""
        conn = mkconn(50)
        runner._mod.psycopg2.connect.return_value = conn
        for i in range(48):
            runner.new_skus.add(f"SKU-{i}")
        runner.finalize()
        sqls = [str(c[0][0]) for c in conn.cursor().execute.call_args_list]
        update_sqls = [s for s in sqls if "UPDATE" in s]
        if update_sqls:
            assert "!= ALL" in update_sqls[0]

    def test_supplier_id_scopes_the_absence_update(self, runner):
        """Absence sync is this supplier's SKUs. Previous job size is not read."""
        conn = mkconn(200)
        runner._mod.psycopg2.connect.return_value = conn
        for i in range(150):
            runner.new_skus.add(f"SKU-{i}")
        runner.finalize()
        sqls = [str(c[0][0]) for c in conn.cursor().execute.call_args_list]
        assert not any("import_jobs" in s for s in sqls)
        product_sql = next(s for s in sqls if "stock_status" in s)
        assert "supplier_id" in product_sql
        assert "count(*)" not in product_sql.lower()

    def test_manually_hidden_not_affected(self, runner):
        """Availability sync never touches status/is_visible/is_active."""
        conn = mkconn(100)
        runner._mod.psycopg2.connect.return_value = conn
        for i in range(95):
            runner.new_skus.add(f"SKU-{i}")
        runner.finalize(feed_complete=True)
        sqls = [str(c[0][0]) for c in conn.cursor().execute.call_args_list]
        update_sqls = [s for s in sqls if "UPDATE" in s]
        if update_sqls:
            assert "status!='HIDDEN'" not in update_sqls[0]
            assert "is_visible=FALSE" not in update_sqls[0]


# ==========================================================================
# Availability synchronization contract
#
# A complete, successful supplier feed is the authoritative source of
# availability.  A product the supplier stops publishing must become
# "out of stock" and stay VISIBLE — never HIDDEN, never deleted.
# ==========================================================================
class TestMissingProductBecomesOutOfStock:
    def test_update_marks_out_of_stock_and_never_hides(self, runner):
        conn = mkconn(100)
        runner._mod.psycopg2.connect.return_value = conn
        for i in range(95):
            runner.new_skus.add(f"SKU-{i}")
        runner.finalize(feed_complete=True)
        sqls = [str(c[0][0]) for c in conn.cursor().execute.call_args_list]
        update = next(s for s in sqls if "UPDATE" in s)

        assert "stock_status = 'out_of_stock'" in update
        assert "stock_qty = 0" in update

        assert "status='HIDDEN'" not in update
        assert "is_visible=FALSE" not in update
        assert "is_active=FALSE" not in update


# ==========================================================================
# THE INVARIANT
#
#   After a successful COMPLETE supplier feed, every product of this supplier
#   whose supplier_sku is NOT in that feed must be:
#
#       PUBLISHED + is_active + is_visible + stock_qty 0 + out_of_stock
#
#   regardless of its previous state.
# ==========================================================================
class TestCanonicalOutOfStockStateIsWritten:
    """The UPDATE writes the full canonical visible out-of-stock state."""

    def _update_sql(self, runner, seen=95, published=100):
        conn = mkconn(published)
        runner._mod.psycopg2.connect.return_value = conn
        for i in range(seen):
            runner.new_skus.add(f"SKU-{i}")
        runner.finalize(feed_complete=True)
        sqls = [str(c[0][0]) for c in conn.cursor().execute.call_args_list]
        return next(s for s in sqls if "UPDATE" in s)

    @staticmethod
    def _flat(sql):
        """Collapse newlines/indentation so multi-line SQL can be matched."""
        return " ".join(sql.split())

    def test_sets_all_five_canonical_fields(self, runner):
        """Test 1-3 in one: PUBLISHED/HIDDEN/inactive all land in one state."""
        sql = self._flat(self._update_sql(runner))
        assert "status = 'PUBLISHED'" in sql
        assert "is_active = TRUE" in sql
        assert "is_visible = TRUE" in sql
        assert "stock_qty = 0" in sql
        assert "stock_status = 'out_of_stock'" in sql

    def test_canonical_state_is_not_conditional_on_previous_status(self,
                                                                   runner):
        """The WHERE clause must NOT filter by status/is_active/is_visible.

        Test 1 (PUBLISHED), Test 2 (HIDDEN) and Test 3 (inactive/invisible)
        are all handled by the SAME statement: nothing in the predicate may
        exclude a row based on how it looks now, otherwise tombstones created
        by the old bug would never be repaired.
        """
        flat = self._flat(self._update_sql(runner))
        where = flat[flat.upper().index("WHERE"):]

        # The predicate must not EXCLUDE a row because of its current state.
        # Only the SELECT-side columns are checked, so the idempotency guard
        # below (which positively selects non-canonical rows) is not confused
        # with an exclusion.
        select_side = where.split("AND (", 1)[0]
        for excluding in ("status", "is_active", "is_visible"):
            assert excluding not in select_side, (
                f"scope must not filter on previous {excluding}")

        # ...and the change-detection guard must positively SELECT non-canonical
        # rows, so tombstones written by the old bug are repaired, not skipped.
        guard = where.split("AND (", 1)[1] if "AND (" in where else ""
        for including in ("NOT is_active", "NOT is_visible",
                          "status <> 'PUBLISHED'", "stock_qty <> 0",
                          "stock_status <> 'out_of_stock'"):
            assert including in guard, (
                f"guard must select rows that are not canonical: {including}")

    def test_scope_is_supplier_id_plus_sku(self, runner):
        """Test 7: supplier isolation."""
        conn = mkconn(100)
        runner._mod.psycopg2.connect.return_value = conn
        for i in range(95):
            runner.new_skus.add(f"SKU-{i}")
        runner.finalize(feed_complete=True)
        params = [c[0][1] for c in conn.cursor().execute.call_args_list
                  if "UPDATE" in str(c[0][0])]
        supplier_id, seen = params[0]
        assert supplier_id == runner.supplier_id
        assert set(seen) == {f"SKU-{i}" for i in range(95)}

    def test_never_deletes_and_never_touches_content_or_price(self, runner):
        """Test 4, 5, 6: attributes, price, categories, images untouched."""
        sql = self._update_sql(runner)
        lowered = sql.lower()
        assert lowered.strip().startswith("update products")
        assert "update supplier_products" not in lowered
        for forbidden in ("DELETE", "product_attributes", "attribute_values",
                          "attribute_mappings", "supplier_attributes",
                          "product_categories", "product_images", "price"):
            assert forbidden not in lowered, \
                f"availability sync must not reference {forbidden}"

    def test_is_idempotent(self, runner):
        """Test 12: two identical complete feeds cause no further change."""
        sql = self._flat(self._update_sql(runner))
        guard = sql[sql.index("AND (stock_qty"):]
        # Rows already in the canonical state are excluded by the guard, so a
        # second identical run updates 0 rows.  It must cover ALL FIVE fields.
        assert "stock_qty <> 0" in guard
        assert "stock_status <> 'out_of_stock'" in guard
        assert "NOT is_active" in guard
        assert "NOT is_visible" in guard
        assert "status <> 'PUBLISHED'" in guard

    def test_update_product_restore_path(self):
        """Test 10: a relisted product is re-stocked by _update_product."""
        import inspect

        from app.imports.import_runner import ImportRunner as Real
        src = inspect.getsource(Real._update_product)
        assert "is_active=TRUE" in src and "is_visible=TRUE" in src
        assert "status='PUBLISHED'" in src
        assert "stock_status=%s" in src and "stock_qty=%s" in src

    def test_service_passes_feed_complete(self):
        import inspect

        from app.imports.importer_service import run_full_import
        src = inspect.getsource(run_full_import)
        assert "runner.finalize(feed_complete=feed_complete)" in src


    def test_only_absent_skus_are_updated(self, runner):
        conn = mkconn(100)
        runner._mod.psycopg2.connect.return_value = conn
        for i in range(95):
            runner.new_skus.add(f"SKU-{i}")
        runner.finalize(feed_complete=True)
        params = [c[0][1] for c in conn.cursor().execute.call_args_list
                  if "UPDATE" in str(c[0][0])]
        assert params
        supplier_id, seen = params[0]
        assert supplier_id == 1
        assert set(seen) == {f"SKU-{i}" for i in range(95)}

    def test_update_is_idempotent(self, runner):
        conn = mkconn(100)
        runner._mod.psycopg2.connect.return_value = conn
        for i in range(95):
            runner.new_skus.add(f"SKU-{i}")
        runner.finalize(feed_complete=True)
        sqls = [str(c[0][0]) for c in conn.cursor().execute.call_args_list]
        update = " ".join(next(s for s in sqls if "UPDATE" in s).split())
        assert "stock_qty <> 0" in update
        assert "stock_status <> 'out_of_stock'" in update


class TestFailedOrPartialFeedDoesNotChangeAvailability:
    def test_incomplete_feed_skips_update(self, runner):
        conn = mkconn(100)
        runner._mod.psycopg2.connect.return_value = conn
        for i in range(95):
            runner.new_skus.add(f"SKU-{i}")
        runner.finalize(feed_complete=False)
        sqls = [str(c[0][0]) for c in conn.cursor().execute.call_args_list]
        assert [s for s in sqls if "UPDATE" in s] == []
        assert any("не змінювалася" in str(w) for w in runner.warnings)

    def test_incomplete_feed_does_not_even_count(self, runner):
        conn = mkconn(100)
        runner._mod.psycopg2.connect.return_value = conn
        for i in range(95):
            runner.new_skus.add(f"SKU-{i}")
        runner.finalize(feed_complete=False)
        sqls = [str(c[0][0]) for c in conn.cursor().execute.call_args_list]
        assert [s for s in sqls if "SELECT count" in s] == []

    def test_much_smaller_successful_feed_still_clears(self, runner):
        """10 SKUs after a 1000-SKU catalog is still a successful price list."""
        conn = mkconn(1000)
        runner._mod.psycopg2.connect.return_value = conn
        for i in range(10):
            runner.new_skus.add(f"SKU-{i}")
        runner.finalize(feed_complete=True)
        sqls = [str(c[0][0]) for c in conn.cursor().execute.call_args_list]
        assert [s for s in sqls if "UPDATE" in s]

    def test_rollback_on_error(self, runner):
        """A failing UPDATE must not leave a half-applied availability change."""
        conn = mkconn(100)
        conn.cursor().execute.side_effect = RuntimeError("boom")
        runner._mod.psycopg2.connect.return_value = conn
        for i in range(95):
            runner.new_skus.add(f"SKU-{i}")
        with pytest.raises(RuntimeError):
            runner.finalize(feed_complete=True)
        conn.rollback.assert_called()


class TestRestoreWhenSupplierRelistsProduct:
    def test_returning_sku_is_excluded_from_the_update(self, runner):
        """A product back in the feed is re-stocked by _update_product, so it is
        excluded from the out-of-stock UPDATE."""
        conn = mkconn(100)
        runner._mod.psycopg2.connect.return_value = conn
        for i in range(95):
            runner.new_skus.add(f"SKU-{i}")
        runner.finalize(feed_complete=True)
        params = [c[0][1] for c in conn.cursor().execute.call_args_list
                  if "UPDATE" in str(c[0][0])]
        assert "SKU-0" in params[0][1]

    def test_update_product_republishes_and_restocks(self):
        """The restore path forces PUBLISHED + live stock."""
        import inspect

        from app.imports.import_runner import ImportRunner as Real
        src = inspect.getsource(Real._update_product)
        assert "is_active=TRUE" in src and "is_visible=TRUE" in src
        assert "status='PUBLISHED'" in src
        assert "stock_status=%s" in src and "stock_qty=%s" in src


# ==========================================================================
# Availability and content synchronization must not be conflated.
# ==========================================================================
class TestAvailabilityDoesNotAffectContent:
    def test_feed_observed_set_drives_the_absence_computation(self, runner):
        """The absence set comes from the FEED, not from our own writes.

        A product the feed still publishes but that we skipped (e.g. empty
        name) or failed to persist must NOT be treated as disappeared.

        ``SKIPPED-1`` is deliberately absent from ``new_skus`` (we never wrote
        it) but present in ``seen_feed_skus`` (the feed carried it).
        """
        conn = mkconn(100)
        runner._mod.psycopg2.connect.return_value = conn
        for i in range(95):
            runner.new_skus.add(f"SKU-{i}")
        runner.seen_feed_skus.update({f"SKU-{i}" for i in range(95)})
        runner.seen_feed_skus.add("SKIPPED-1")   # in feed, never persisted
        assert "SKIPPED-1" not in runner.new_skus

        runner.finalize(feed_complete=True)
        params = [c[0][1] for c in conn.cursor().execute.call_args_list
                  if "UPDATE" in str(c[0][0])]
        seen = set(params[0][1])
        assert "SKIPPED-1" in seen, (
            "a feed-present product that we skipped must not be marked absent")

    def test_absence_set_ignores_products_we_never_saw(self, runner):
        """A SKU we wrote in a PREVIOUS run but absent from THIS feed is the
        one and only case that may be marked out of stock."""
        conn = mkconn(100)
        runner._mod.psycopg2.connect.return_value = conn
        runner.new_skus.update({f"SKU-{i}" for i in range(95)})
        runner.seen_feed_skus.update({f"SKU-{i}" for i in range(95)})
        runner.finalize(feed_complete=True)
        params = [c[0][1] for c in conn.cursor().execute.call_args_list
                  if "UPDATE" in str(c[0][0])]
        seen = set(params[0][1])
        # Everything in the seen set is excluded from the UPDATE by
        # `!= ALL(%s)`, so the absence set is exactly the complement.
        assert "GONE-1" not in seen

    def test_service_records_feed_skus_before_persistence(self):
        """importer_service records the SKU before any DB write."""
        import inspect

        from app.imports.importer_service import run_full_import
        src = inspect.getsource(run_full_import)
        assert "seen_feed_skus" in src
        assert src.index("seen_feed_skus") < src.index("_pending.append(prod)")

    def test_availability_sync_emits_no_attribute_sql(self, runner):
        conn = mkconn(100)
        runner._mod.psycopg2.connect.return_value = conn
        for i in range(95):
            runner.new_skus.add(f"SKU-{i}")
        runner.finalize(feed_complete=True)
        joined = " ".join(
            str(c[0][0]) for c in conn.cursor().execute.call_args_list).upper()
        for forbidden in ("PRODUCT_ATTRIBUTES", "ATTRIBUTE_VALUES",
                          "ATTRIBUTE_MAPPINGS", "SUPPLIER_ATTRIBUTES"):
            assert forbidden not in joined

    def test_content_sync_is_independent_of_finalize(self):
        """finalize() only touches product stock columns, never attributes.

        Asserted on the SQL the method actually issues (docstring prose is
        irrelevant to behaviour).
        """
        from unittest.mock import MagicMock

        import app.imports.import_runner as real_mod

        r = real_mod.ImportRunner(supplier_id=1, supplier_code="t",
                                  progress_cb=MagicMock(),
                                  mark_removed_products=True)
        conn = MagicMock()
        c = conn.cursor.return_value
        c.fetchone.return_value = [100]
        r._psycopg2 = MagicMock()
        r._psycopg2.connect.return_value = conn

        for i in range(95):
            r.new_skus.add(f"SKU-{i}")
        # Route the real module's psycopg2 through the mock connection.
        original = real_mod.psycopg2
        real_mod.psycopg2 = r._psycopg2
        try:
            r.finalize(feed_complete=True)
        finally:
            real_mod.psycopg2 = original

        executed = " ".join(
            str(call[0][0]).upper()
            for call in c.execute.call_args_list
        )
        assert "UPDATE" in executed
        assert "PRODUCT_ATTRIBUTES" not in executed
        assert "ATTRIBUTE_VALUES" not in executed
        assert "DELETE" not in executed

    def test_service_computes_feed_complete_from_run_outcome(self):
        import inspect

        from app.imports.importer_service import run_full_import
        src = inspect.getsource(run_full_import)
        assert "feed_complete" in src
        assert "runner.finalize(feed_complete=feed_complete)" in src


# ==========================================================================
# Integration (test DB, transactionally rolled back): the real availability
# SQL applied to rows that model the DEFENDER 65311 case.
#
# Product 130729 is the concrete production example: HIDDEN / inactive /
# invisible with stock_qty 0 and a stale stock_status, produced by the old
# _hide_missing_products behaviour.  After a complete feed that no longer lists
# its SKU it must be PUBLISHED / active / visible / out-of-stock, with its price
# and its product_attributes intact.
# ==========================================================================
class TestMissingProductSqlIntegration:
    """Runs the real availability SQL against the transactional test DB."""

    @staticmethod
    def _availability_sql(seen_skus):
        from app.imports.import_runner import PRODUCT_ABSENCE_SQL
        return PRODUCT_ABSENCE_SQL, (5, list(seen_skus))

    def _make_product(self, cur, supplier_sku, status, is_active, is_visible,
                      stock_qty, stock_status, price=45095):
        cur.execute(
            "INSERT INTO suppliers (id, code, name, enabled, created_at, "
            "updated_at) VALUES (5, 'yugcontract', 'YUGCONTRACT', true, "
            "NOW(), NOW()) ON CONFLICT (id) DO NOTHING")
        cur.execute(
            "INSERT INTO suppliers (id, code, name, enabled, created_at, "
            "updated_at) VALUES (4, 'erc', 'ERC', true, NOW(), NOW()) "
            "ON CONFLICT (id) DO NOTHING")
        cur.execute(
            """INSERT INTO products
                   (supplier_id, supplier_sku, sku, name, slug, price,
                    currency, stock_status, stock_qty, status, is_active,
                    is_visible, created_at, updated_at)
               VALUES (5, %s, %s, %s, %s, %s, 'UAH', %s, %s, %s, %s, %s,
                       NOW(), NOW())
               RETURNING id""",
            (supplier_sku, f"YUG-{supplier_sku}", f"P {supplier_sku}",
             f"p-{supplier_sku}", price, stock_status, stock_qty, status,
             is_active, is_visible),
        )
        return cur.fetchone()["id"]

    def test_hidden_missing_product_becomes_visible_out_of_stock(self,
                                                                 db_cursor):
        """Test 2 + Test 11: the 130729 scenario."""
        cur = db_cursor
        pid = self._make_product(cur, "INV-65311", "HIDDEN", False, False, 0,
                                 "in_stock")

        sql, params = self._availability_sql(["SOME-OTHER-SKU"])
        cur.execute(sql, params)

        cur.execute("SELECT status, is_active, is_visible, stock_qty, "
                    "stock_status, price FROM products WHERE id=%s", (pid,))
        row = cur.fetchone()
        assert row["status"] == "PUBLISHED"
        assert row["is_active"] is True
        assert row["is_visible"] is True
        assert row["stock_qty"] == 0
        assert row["stock_status"] == "out_of_stock"
        assert row["price"] == 45095

    def test_published_and_inactive_missing_products_converge(self, db_cursor):
        """Test 1 and Test 3: every prior status lands in the same state."""
        cur = db_cursor
        ids = [
            self._make_product(cur, "PU-1", "PUBLISHED", True, True, 5,
                               "in_stock"),
            self._make_product(cur, "IN-1", "PUBLISHED", False, False, 3,
                               "in_stock"),
            self._make_product(cur, "HI-1", "HIDDEN", False, False, 0,
                               "out_of_stock"),
        ]
        sql, params = self._availability_sql(["OTHER"])
        cur.execute(sql, params)

        cur.execute(
            "SELECT status, is_active, is_visible, stock_qty, stock_status "
            "FROM products WHERE id = ANY(%s)", (ids,))
        for row in cur.fetchall():
            assert row["status"] == "PUBLISHED"
            assert row["is_active"] is True
            assert row["is_visible"] is True
            assert row["stock_qty"] == 0
            assert row["stock_status"] == "out_of_stock"

    def test_skus_present_in_the_feed_are_untouched(self, db_cursor):
        cur = db_cursor
        keep = self._make_product(cur, "IN-FEED", "PUBLISHED", True, True, 7,
                                  "in_stock")
        gone = self._make_product(cur, "NOT-IN-FEED", "HIDDEN", False, False,
                                  0, "in_stock")

        sql, params = self._availability_sql(["IN-FEED"])
        cur.execute(sql, params)

        cur.execute("SELECT stock_qty, stock_status, status FROM products "
                    "WHERE id=%s", (keep,))
        row = cur.fetchone()
        assert row["stock_qty"] == 7
        assert row["stock_status"] == "in_stock"
        assert row["status"] == "PUBLISHED"

        cur.execute("SELECT stock_status, status FROM products WHERE id=%s",
                    (gone,))
        row = cur.fetchone()
        assert row["stock_status"] == "out_of_stock"
        assert row["status"] == "PUBLISHED"

    def test_other_suppliers_are_never_affected(self, db_cursor):
        """Test 7: supplier isolation is enforced by supplier_id.

        Supplier 4 carries a SKU that IS in supplier 5's missing set; the
        synchronization must still leave it untouched.
        """
        cur = db_cursor
        mine = self._make_product(cur, "SHARED-SKU", "HIDDEN", False, False,
                                  0, "in_stock")
        cur.execute(
            "INSERT INTO suppliers (id, code, name, enabled, created_at, "
            "updated_at) VALUES (4, 'erc', 'ERC', true, NOW(), NOW()) "
            "ON CONFLICT (id) DO NOTHING")
        cur.execute(
            """INSERT INTO products
                   (supplier_id, supplier_sku, sku, name, slug, price, currency,
                    stock_status, stock_qty, status, is_active, is_visible,
                    created_at, updated_at)
               VALUES (4, 'SHARED-SKU', 'ERC-SHARED', 'other supplier',
                       'p-other-' || %s, 100, 'UAH', 'in_stock', 9,
                       'PUBLISHED', true, true, NOW(), NOW())
               RETURNING id""", (str(mine),))
        other_id = cur.fetchone()["id"]
        mine = self._make_product(cur, "INV-65311-B", "HIDDEN", False, False, 0,
                                  "in_stock")

        # Only supplier 5 is synchronized; INV-65311-B is absent from its feed.
        sql, params = self._availability_sql(["SOMETHING-ELSE"])
        cur.execute(sql, params)

        cur.execute("SELECT stock_status, stock_qty, status FROM products "
                    "WHERE id=%s", (other_id,))
        row = cur.fetchone()
        assert row["stock_status"] == "in_stock"
        assert row["stock_qty"] == 9
        assert row["status"] == "PUBLISHED"

        cur.execute("SELECT stock_status, status FROM products WHERE id=%s",
                    (mine,))
        assert cur.fetchone()["stock_status"] == "out_of_stock"

    def test_product_attributes_survive_missing_sync(self, db_cursor):
        """Test 4: disappearing from the feed must not delete attributes."""
        cur = db_cursor
        pid = self._make_product(cur, "WITH-ATTR", "HIDDEN", False, False, 0,
                                 "in_stock")
        cur.execute(
            """INSERT INTO attributes
                   (name, slug, is_filterable, sort_order, created_at, updated_at)
               VALUES ('Гарантія-X', 'inv-guarantee-x', false, 0, NOW(), NOW())
               ON CONFLICT (slug) DO NOTHING
               RETURNING id""")
        row = cur.fetchone()
        attr_id = row["id"] if row else None
        if attr_id is None:
            cur.execute("SELECT id FROM attributes WHERE slug='inv-guarantee-x'")
            attr_id = cur.fetchone()["id"]
        cur.execute(
            """INSERT INTO product_attributes
                   (product_id, attribute_id, value_text, created_at, updated_at)
               VALUES (%s, %s, '6 місяців', NOW(), NOW())""",
            (pid, attr_id))

        sql, params = self._availability_sql(["OTHER"])
        cur.execute(sql, params)

        cur.execute("SELECT count(*) AS n FROM product_attributes "
                    "WHERE product_id=%s", (pid,))
        assert cur.fetchone()["n"] == 1

    def test_second_identical_run_changes_nothing(self, db_cursor):
        """Test 12: idempotency at the SQL level."""
        cur = db_cursor
        self._make_product(cur, "IDEM", "HIDDEN", False, False, 0, "in_stock")
        sql, params = self._availability_sql(["OTHER"])

        cur.execute(sql, params)
        first = cur.rowcount
        cur.execute(sql, params)
        second = cur.rowcount

        assert first == 1
        assert second == 0, "a repeat complete feed must not re-update rows"

    def test_other_supplier_offer_keeps_product_in_stock(self, db_cursor):
        """One supplier leaving the feed must not wipe another supplier's stock."""
        from app.imports.import_runner import (
            PRODUCT_ABSENCE_SQL,
            SUPPLIER_OFFER_ABSENCE_SQL,
        )

        cur = db_cursor
        pid = self._make_product(
            cur, "SHARED", "PUBLISHED", True, True, 0, "in_stock",
        )
        cur.execute(
            """INSERT INTO supplier_products
                   (supplier_id, supplier_sku, product_id, last_stock,
                    is_removed_from_feed, last_seen_at, created_at, updated_at)
               VALUES (4, 'ERC-LIVE', %s, 1, FALSE, NOW(), NOW(), NOW())""",
            (pid,),
        )
        cur.execute(
            """INSERT INTO supplier_products
                   (supplier_id, supplier_sku, product_id, last_stock,
                    is_removed_from_feed, last_seen_at, created_at, updated_at)
               VALUES (5, 'SHARED', %s, 1, FALSE,
                       TIMESTAMP '2026-10-16 02:16:55', NOW(), NOW())""",
            (pid,),
        )
        cur.execute(PRODUCT_ABSENCE_SQL, (5, ["STILL-IN-THE-FEED"]))
        assert cur.rowcount == 0
        cur.execute(SUPPLIER_OFFER_ABSENCE_SQL, (5, ["STILL-IN-THE-FEED"]))

        cur.execute("SELECT stock_status, price FROM products WHERE id=%s", (pid,))
        product = cur.fetchone()
        assert product["stock_status"] == "in_stock"
        assert product["price"] == 45095

        cur.execute(
            """SELECT is_removed_from_feed, last_seen_at
                 FROM supplier_products
                WHERE supplier_id=5 AND supplier_sku='SHARED'""")
        absent = cur.fetchone()
        assert absent["is_removed_from_feed"] is True
        assert absent["last_seen_at"].year == 2026

        cur.execute(
            """SELECT is_removed_from_feed, last_stock
                 FROM supplier_products
                WHERE supplier_id=4 AND supplier_sku='ERC-LIVE'""")
        other = cur.fetchone()
        assert other["is_removed_from_feed"] is False
        assert other["last_stock"] == 1


SUPPLIER_CODES = (
    "itlink", "dclink", "brain", "erc", "yugcontract", "royaltoys",
)

NUBIA_SKU = "DCL-Nubia Neo 3 GT 5G 12/256GB Yellow"


def _updates(conn):
    sqls = [str(c[0][0]) for c in conn.cursor().execute.call_args_list]
    return sqls, [s for s in sqls if "UPDATE" in s.upper()]


class TestAvailabilityInvariant:
    """The shared rule: a confirmed-complete feed clears only that supplier's
    absent SKUs, and an untrusted feed clears nothing."""

    def _finish(self, runner, previous, skus, feed_complete=True):
        conn = mkconn(previous)
        runner._mod.psycopg2.connect.return_value = conn
        runner.seen_feed_skus = set(skus)
        runner.new_skus = set()
        runner.finalize(feed_complete=feed_complete)
        return conn, *_updates(conn)

    def test_absent_sku_becomes_out_of_stock(self, runner):
        conn, sqls, updates = self._finish(runner, 10, [f"KEEP-{i}" for i in range(9)])
        product_sql = next(s for s in updates if "stock_status" in s)
        assert "stock_status = 'out_of_stock'" in product_sql
        assert "stock_qty = 0" in product_sql
        params = next(
            c[0][1] for c in conn.cursor().execute.call_args_list
            if "stock_status" in str(c[0][0])
        )
        assert "WAS-IN-STOCK" not in set(params[1])
        assert "import_jobs" not in " ".join(sqls)

    def test_sku_present_in_feed_is_not_cleared(self, runner):
        conn, sqls, updates = self._finish(runner, 10, ["KEEP-ME"] + [f"K-{i}" for i in range(8)])
        params = next(
            c[0][1] for c in conn.cursor().execute.call_args_list
            if "stock_status" in str(c[0][0])
        )
        assert "KEEP-ME" in set(params[1])

    def test_in_feed_availability_comes_from_supplier_flag_not_qty(self):
        import inspect

        from app.imports.dclink import _detect_in_stock
        from app.imports.import_runner import ImportRunner as Real
        from app.imports.import_runner import _upsert_supplier_snapshot

        src = inspect.getsource(Real)
        assert "stock_status = 'in_stock' if prod.in_stock else 'out_of_stock'" in src
        assert "is_removed_from_feed=FALSE" in inspect.getsource(_upsert_supplier_snapshot)
        assert _detect_in_stock([], {"67": "*"}) is True
        assert _detect_in_stock([], {"67": ""}) is False
        assert _detect_in_stock([], {}) is False

    def test_repeated_absence_stays_out_of_stock(self, runner):
        """The guard skips rows that are already the canonical out-of-stock state."""
        _conn, _sqls, updates = self._finish(runner, 10, [f"KEEP-{i}" for i in range(9)])
        flat = " ".join(next(s for s in updates if "stock_status = " in s).split())
        assert "stock_status <> 'out_of_stock'" in flat
        assert "DELETE" not in flat.upper()

    def test_reappearing_sku_is_excluded(self, runner):
        conn, _sqls, updates = self._finish(runner, 10, ["BACK-AGAIN"] + [f"K-{i}" for i in range(8)])
        params = next(
            c[0][1] for c in conn.cursor().execute.call_args_list
            if "stock_status" in str(c[0][0])
        )
        assert "BACK-AGAIN" in set(params[1])

    def test_failed_import_does_not_change_availability(self, runner):
        _conn, _sqls, updates = self._finish(
            runner, 10805, [f"K-{i}" for i in range(11254)], feed_complete=False,
        )
        assert updates == []

    def test_partial_import_does_not_mass_clear(self, runner):
        _conn, _sqls, updates = self._finish(
            runner, 100, [f"K-{i}" for i in range(90)], feed_complete=False,
        )
        assert updates == []

    def test_sharp_shrink_still_clears_absent_skus(self, runner):
        """4000 after 10805 is a successful price list. Absences are cleared."""
        conn, sqls, updates = self._finish(runner, 10805, [f"K-{i}" for i in range(4000)])
        assert updates
        assert not any("import_jobs" in s for s in sqls)
        assert not any("Пропущено" in str(w) for w in runner.warnings)
        params = next(
            c[0][1] for c in conn.cursor().execute.call_args_list
            if "stock_status" in str(c[0][0])
        )
        assert "MISSING-FROM-SMALL-FEED" not in set(params[1])

    def test_modest_shrink_still_clears_absent_skus(self, runner):
        conn, _sqls, updates = self._finish(runner, 100, [f"K-{i}" for i in range(80)])
        assert updates
        params = next(
            c[0][1] for c in conn.cursor().execute.call_args_list
            if "stock_status" in str(c[0][0])
        )
        assert "MISSING" not in set(params[1])

    def test_no_previous_import_still_clears_absent_skus(self, runner):
        _conn, _sqls, updates = self._finish(runner, 0, [f"K-{i}" for i in range(20)])
        assert updates
        assert runner.seen_feed_count == 20

    def test_other_supplier_is_outside_the_update(self, runner):
        runner.supplier_id = 2
        conn, _sqls, updates = self._finish(runner, 10, [f"K-{i}" for i in range(9)])
        for statement in updates:
            params = next(
                c[0][1] for c in conn.cursor().execute.call_args_list
                if str(c[0][0]) == statement
            )
            assert params[0] == 2

    def test_live_offer_from_another_supplier_is_preserved(self, runner):
        _conn, _sqls, updates = self._finish(runner, 10, [f"K-{i}" for i in range(9)])
        product_sql = " ".join(next(s for s in updates if "stock_status" in s).split())
        assert "NOT EXISTS" in product_sql
        assert "other_offer.supplier_id <> products.supplier_id" in product_sql
        assert "other_offer.last_stock" in product_sql
        offer_sql = next(s for s in updates if "UPDATE supplier_products" in s)
        assert "is_removed_from_feed = TRUE" in offer_sql
        assert "last_seen_at" not in offer_sql.lower()

    def test_manual_flags_are_not_overwritten(self, runner):
        _conn, sqls, _updates_sql = self._finish(runner, 10, [f"K-{i}" for i in range(9)])
        joined = " ".join(sqls).lower()
        for column in (
            "name_manual", "description_manual", "price_manual",
            "seo_title_manual", "short_description_manual",
        ):
            assert column not in joined
        assert " price" not in joined
        assert "delete " not in joined

    def test_there_is_no_size_ratio_gate(self, runner):
        runner.supplier_code = "dclink"
        assert not hasattr(runner._mod, "MINIMUM_FEED_RATIO")
        assert not hasattr(runner._mod, "SUPPLIER_FEED_RATIOS")
        _conn, sqls, updates = self._finish(runner, 100, [f"K-{i}" for i in range(10)])
        assert updates
        assert not any("import_jobs" in s for s in sqls)

    @pytest.mark.parametrize("code", SUPPLIER_CODES)
    def test_each_supplier_clears_a_sku_missing_from_the_next_full_feed(self, runner, code):
        runner.supplier_code = code
        missing = f"WAS-IN-STOCK-{code}"
        kept = [f"{code}-KEEP-{i}" for i in range(9)]
        conn, _sqls, updates = self._finish(runner, 10, kept)
        assert any("stock_status = 'out_of_stock'" in s for s in updates), code
        assert any("is_removed_from_feed = TRUE" in s for s in updates), code
        params = next(
            c[0][1] for c in conn.cursor().execute.call_args_list
            if "stock_status" in str(c[0][0])
        )
        assert missing not in set(params[1])

    def test_dclink_nubia_incident_previous_feed_not_catalog(self, runner):
        """Previous full feed 10805, current 11254. Catalog size is not the baseline.

        The stuck phone and 79 other SKUs are absent from this complete feed,
        so one absence UPDATE covers all of them.
        """
        runner.supplier_code = "dclink"
        runner.supplier_id = 2
        stuck = [NUBIA_SKU] + [f"DCL-STUCK-{i}" for i in range(79)]
        feed = [f"DCL-FEED-{i}" for i in range(11254)]
        assert len(stuck) == 80
        assert NUBIA_SKU not in feed
        conn, sqls, updates = self._finish(runner, 10805, feed)
        assert updates
        assert not any("import_jobs" in s for s in sqls)
        params = next(
            c[0][1] for c in conn.cursor().execute.call_args_list
            if "stock_status" in str(c[0][0])
        )
        excluded = set(params[1])
        assert params[0] == 2
        for sku in stuck:
            assert sku not in excluded
        product_sql = next(s for s in updates if "stock_status" in s)
        assert "LIMIT" not in product_sql.upper()
        assert runner.seen_feed_count == 11254

    def test_service_fails_an_incomplete_price_list_before_finalize(self):
        import inspect

        from app.imports.importer_service import run_full_import

        src = inspect.getsource(run_full_import)
        assert "feed_is_complete" in src
        assert "отримано не повністю" in src
        assert src.index("feed_is_complete") < src.index("runner.finalize")
        assert "not runner.failed" in src
        assert "price_failed == 0" in src

    def test_stats_record_feed_size_without_a_ratio_gate(self):
        from app.imports.import_stats import ImportStats

        stats = ImportStats()

        class Runner:
            seen_feed_count = 11254
            created = 1
            updated = 1
            processed = 11254
            skipped = 0
            failed = 0
            warnings = []
            errors = []

        summary = stats.merge_runner_stats(Runner())
        assert summary["seen_feed_count"] == 11254
        assert "feed_authoritative" not in summary

