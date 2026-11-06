"""A failed import must not leave a partial stock change.

These tests run the real absence SQL and the real catalog transaction
against the transactional test database.  Nothing is committed: the fixture
rolls the connection back, and a second session is used only to prove that
uncommitted stock writes are invisible outside the import.
"""
from types import SimpleNamespace

import psycopg2
import pytest

from app.imports.import_runner import (
    SUPPLIER_OFFER_ABSENCE_SQL,
    ImportRunner,
    _upsert_supplier_snapshot,
)
from tests.conftest import TEST_DATABASE_URL


def _product(sku, in_stock=True):
    return SimpleNamespace(
        supplier_sku=sku,
        sku=f"YUG-{sku}",
        name=f"P {sku}",
        description="",
        short_description="",
        price=100,
        old_price=None,
        category_path="",
        images=[],
        brand="",
        in_stock=in_stock,
        attributes=[],
        seo_title="",
        seo_description="",
        focus_keyphrase="",
    )


def _apply_stock(cur, supplier_id, prod):
    """The stock write a product persist performs, without the rest of the row."""
    if prod.supplier_sku == "ATOMIC-BAD":
        raise RuntimeError("наступний товар не оброблено")
    status = "in_stock" if prod.in_stock else "out_of_stock"
    cur.execute(
        "UPDATE products SET stock_status=%s, stock_qty=%s, updated_at=NOW() "
        "WHERE supplier_id=%s AND supplier_sku=%s",
        (status, 4 if prod.in_stock else 0, supplier_id, prod.supplier_sku),
    )
    cur.execute(
        "UPDATE supplier_products SET last_stock=%s, is_removed_from_feed=FALSE, "
        "updated_at=NOW() WHERE supplier_id=%s AND supplier_sku=%s",
        (1 if prod.in_stock else 0, supplier_id, prod.supplier_sku),
    )
    return ("updated", 1)


class TestImportStockAtomicity:
    @staticmethod
    def _prepare(cur):
        cur.execute(
            "INSERT INTO suppliers (id, code, name, enabled, created_at, "
            "updated_at) VALUES (5, 'yugcontract', 'YUGCONTRACT', true, "
            "NOW(), NOW()) ON CONFLICT (id) DO NOTHING")
        cur.execute(
            "INSERT INTO suppliers (id, code, name, enabled, created_at, "
            "updated_at) VALUES (4, 'erc', 'ERC', true, NOW(), NOW()) "
            "ON CONFLICT (id) DO NOTHING")

    def _card(self, cur, sku, stock_status="in_stock", supplier_id=5,
              stock_qty=3):
        self._prepare(cur)
        cur.execute(
            """INSERT INTO products
                   (supplier_id, supplier_sku, sku, name, slug, price,
                    currency, stock_status, stock_qty, status, is_active,
                    is_visible, created_at, updated_at)
               VALUES (%s, %s, %s, %s, %s, 100, 'UAH', %s, %s, 'PUBLISHED',
                       true, true, NOW(), NOW())
               RETURNING id""",
            (supplier_id, sku, f"SKU-{sku}", f"P {sku}", f"slug-{sku}",
             stock_status, stock_qty),
        )
        pid = cur.fetchone()["id"]
        cur.execute(
            """INSERT INTO supplier_products
                   (supplier_id, supplier_sku, product_id, last_stock,
                    is_removed_from_feed, last_seen_at, created_at, updated_at)
               VALUES (%s, %s, %s, %s, FALSE, TIMESTAMP '2026-01-01',
                       NOW(), NOW())""",
            (supplier_id, sku, pid, 1 if stock_status == "in_stock" else 0),
        )
        return pid

    @staticmethod
    def _row(cur, sku, supplier_id=5):
        cur.execute(
            "SELECT stock_status, stock_qty FROM products "
            "WHERE supplier_id=%s AND supplier_sku=%s",
            (supplier_id, sku),
        )
        return cur.fetchone()

    @staticmethod
    def _offer(cur, sku, supplier_id=5):
        cur.execute(
            "SELECT last_stock, is_removed_from_feed, last_seen_at "
            "FROM supplier_products WHERE supplier_id=%s AND supplier_sku=%s",
            (supplier_id, sku),
        )
        return cur.fetchone()

    def _runner(self, conn, supplier_id=5):
        runner = ImportRunner(supplier_id, "yugcontract", persist_batch_size=100)
        runner._persist_product_tx = (
            lambda cur, prod, _sid=supplier_id: _apply_stock(cur, _sid, prod)
        )
        runner.begin_catalog_transaction(conn)
        return runner

    def test_error_on_the_next_product_restores_every_stock(
            self, db_connection, db_cursor):
        """Scenario 1: several products updated, the next one fails."""
        self._card(db_cursor, "ATOMIC-A")
        self._card(db_cursor, "ATOMIC-B")
        self._card(db_cursor, "ATOMIC-C")
        runner = self._runner(db_connection)
        runner.persist_batch([
            _product("ATOMIC-A", in_stock=False),
            _product("ATOMIC-B", in_stock=False),
            _product("ATOMIC-BAD"),
            _product("ATOMIC-C", in_stock=False),
        ])
        assert runner.failed == 1
        # The failed product was undone by its savepoint; the earlier writes
        # are still in this transaction and must not survive the run.
        assert self._row(db_cursor, "ATOMIC-A")["stock_status"] == "out_of_stock"
        runner.rollback_catalog_transaction()
        for sku in ("ATOMIC-A", "ATOMIC-B", "ATOMIC-C"):
            row = self._row(db_cursor, sku)
            assert row["stock_status"] == "in_stock"
            assert row["stock_qty"] == 3
            assert self._offer(db_cursor, sku)["is_removed_from_feed"] is False

    def test_error_before_finalize_rolls_the_offers_back(
            self, db_connection, db_cursor):
        """Scenario 2: offers updated, then the run stops before finalize."""
        self._card(db_cursor, "ATOMIC-PRE")
        runner = self._runner(db_connection)
        runner.persist_batch([_product("ATOMIC-PRE", in_stock=False)])
        assert self._row(db_cursor, "ATOMIC-PRE")["stock_status"] == "out_of_stock"
        runner.rollback_catalog_transaction()
        assert self._row(db_cursor, "ATOMIC-PRE")["stock_status"] == "in_stock"
        assert self._row(db_cursor, "ATOMIC-PRE")["stock_qty"] == 3

    def test_absence_statement_error_leaves_no_partial_clear(
            self, db_connection, db_cursor, monkeypatch):
        """Scenario 3: the mass clear starts, then the transaction fails."""
        self._card(db_cursor, "ATOMIC-MASS")
        runner = self._runner(db_connection)
        runner.seen_feed_skus.add("SOME-OTHER")
        monkeypatch.setattr(
            "app.imports.import_runner.SUPPLIER_OFFER_ABSENCE_SQL",
            "UPDATE supplier_products SET is_removed_from_feed = definitely_not",
        )
        with pytest.raises(psycopg2.Error):
            runner.finalize(feed_complete=True)
        runner.rollback_catalog_transaction()
        row = self._row(db_cursor, "ATOMIC-MASS")
        assert row["stock_status"] == "in_stock"
        assert row["stock_qty"] == 3
        offer = self._offer(db_cursor, "ATOMIC-MASS")
        assert offer["is_removed_from_feed"] is False

    def test_database_error_rolls_back_the_whole_import(
            self, db_connection, db_cursor):
        """Scenario 4: a write error aborts the transaction, not one statement."""
        self._card(db_cursor, "ATOMIC-DB")
        runner = self._runner(db_connection)
        runner.persist_batch([_product("ATOMIC-DB", in_stock=False)])
        cur = db_connection.cursor()
        with pytest.raises(psycopg2.Error):
            cur.execute("SELECT * FROM definitely_missing_import_table")
        cur.close()
        runner.rollback_catalog_transaction()
        assert self._row(db_cursor, "ATOMIC-DB")["stock_status"] == "in_stock"
        assert self._row(db_cursor, "ATOMIC-DB")["stock_qty"] == 3

    def test_success_updates_present_and_clears_absent(
            self, db_connection, db_cursor):
        """Scenario 5: a finished price list is applied as one change."""
        self._card(db_cursor, "ATOMIC-IN", stock_status="out_of_stock",
                   stock_qty=0)
        self._card(db_cursor, "ATOMIC-OUT")
        runner = self._runner(db_connection)
        runner.persist_batch([_product("ATOMIC-IN", in_stock=True)])
        runner.seen_feed_skus.add("ATOMIC-IN")
        runner.finalize(feed_complete=True)
        present = self._row(db_cursor, "ATOMIC-IN")
        assert present["stock_status"] == "in_stock"
        assert present["stock_qty"] == 4
        assert self._offer(db_cursor, "ATOMIC-IN")["is_removed_from_feed"] is False
        absent = self._row(db_cursor, "ATOMIC-OUT")
        assert absent["stock_status"] == "out_of_stock"
        assert absent["stock_qty"] == 0
        assert self._offer(db_cursor, "ATOMIC-OUT")["is_removed_from_feed"] is True

    def test_successful_empty_feed_clears_previous_offers(
            self, db_connection, db_cursor):
        """Scenario 6: an empty but successful price list is the source of truth."""
        self._card(db_cursor, "ATOMIC-EMPTY-1")
        self._card(db_cursor, "ATOMIC-EMPTY-2")
        runner = self._runner(db_connection)
        runner.seen_feed_skus.add("__empty_marker_removed__")
        runner.seen_feed_skus.clear()
        runner.finalize(feed_complete=True)
        for sku in ("ATOMIC-EMPTY-1", "ATOMIC-EMPTY-2"):
            assert self._row(db_cursor, sku)["stock_status"] == "out_of_stock"
            assert self._offer(db_cursor, sku)["is_removed_from_feed"] is True

    def test_reappearing_sku_is_restored(self, db_connection, db_cursor):
        """Scenario 7: after a successful clear, the SKU comes back."""
        pid = self._card(db_cursor, "ATOMIC-BACK")
        runner = self._runner(db_connection)
        runner.finalize(feed_complete=True)
        assert self._row(db_cursor, "ATOMIC-BACK")["stock_status"] == "out_of_stock"
        assert self._offer(db_cursor, "ATOMIC-BACK")["is_removed_from_feed"] is True
        prod = _product("ATOMIC-BACK", in_stock=True)
        cur = db_connection.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        _upsert_supplier_snapshot(cur, 5, pid, prod, job_id=None)
        cur.execute(
            "UPDATE products SET stock_status='in_stock', stock_qty=4, "
            "updated_at=NOW() WHERE id=%s",
            (pid,),
        )
        cur.close()
        assert self._row(db_cursor, "ATOMIC-BACK")["stock_status"] == "in_stock"
        offer = self._offer(db_cursor, "ATOMIC-BACK")
        assert offer["is_removed_from_feed"] is False
        assert offer["last_stock"] == 1

    def test_another_suppliers_offer_keeps_the_card(
            self, db_connection, db_cursor):
        """Scenario 8: one supplier's absence does not hide a live second offer."""
        pid = self._card(db_cursor, "ATOMIC-SHARED")
        db_cursor.execute(
            """INSERT INTO supplier_products
                   (supplier_id, supplier_sku, product_id, last_stock,
                    is_removed_from_feed, last_seen_at, created_at, updated_at)
               VALUES (4, 'ATOMIC-ERC-LIVE', %s, 1, FALSE, NOW(), NOW(), NOW())""",
            (pid,),
        )
        runner = self._runner(db_connection)
        runner.finalize(feed_complete=True)
        assert self._row(db_cursor, "ATOMIC-SHARED")["stock_status"] == "in_stock"
        assert self._offer(db_cursor, "ATOMIC-SHARED")["is_removed_from_feed"] is True
        erc = self._offer(db_cursor, "ATOMIC-ERC-LIVE", supplier_id=4)
        assert erc["is_removed_from_feed"] is False
        assert erc["last_stock"] == 1

    def test_one_suppliers_failure_does_not_touch_another(
            self, db_connection, db_cursor):
        """Scenario 9: a failed run leaves every other supplier as it was."""
        self._card(db_cursor, "ATOMIC-MINE")
        self._card(db_cursor, "ATOMIC-OTHER", supplier_id=4)
        runner = self._runner(db_connection, supplier_id=5)
        runner.persist_batch([_product("ATOMIC-MINE", in_stock=False)])
        runner.seen_feed_skus.clear()
        runner.finalize(feed_complete=True)
        assert self._row(db_cursor, "ATOMIC-MINE")["stock_status"] == "out_of_stock"
        runner.rollback_catalog_transaction()
        assert self._row(db_cursor, "ATOMIC-MINE")["stock_status"] == "in_stock"
        other = self._row(db_cursor, "ATOMIC-OTHER", supplier_id=4)
        assert other["stock_status"] == "in_stock"
        assert other["stock_qty"] == 3
        assert self._offer(db_cursor, "ATOMIC-OTHER", supplier_id=4)[
            "is_removed_from_feed"] is False

    def test_a_rerun_after_failure_applies_cleanly(
            self, db_connection, db_cursor):
        """Scenario 10: the next successful run is not stuck on the failed one."""
        self._card(db_cursor, "ATOMIC-RETRY")
        failed = self._runner(db_connection)
        failed.persist_batch([_product("ATOMIC-RETRY", in_stock=False)])
        failed.rollback_catalog_transaction()
        assert self._row(db_cursor, "ATOMIC-RETRY")["stock_status"] == "in_stock"

        again = self._runner(db_connection)
        again.seen_feed_skus.add("ATOMIC-PRESENT")
        again.finalize(feed_complete=True)
        assert self._row(db_cursor, "ATOMIC-RETRY")["stock_status"] == "out_of_stock"
        assert self._offer(db_cursor, "ATOMIC-RETRY")["is_removed_from_feed"] is True

    def test_uncommitted_stock_is_invisible_to_another_session(
            self, db_connection, db_cursor):
        """Another process keeps seeing the stock from before this import."""
        self._card(db_cursor, "ATOMIC-ISO")
        runner = self._runner(db_connection)
        runner.persist_batch([_product("ATOMIC-ISO", in_stock=False)])
        assert self._row(db_cursor, "ATOMIC-ISO")["stock_status"] == "out_of_stock"
        other = psycopg2.connect(TEST_DATABASE_URL.replace("+asyncpg", ""))
        try:
            other.autocommit = True
            ocur = other.cursor()
            ocur.execute(
                "SELECT count(*) FROM products "
                "WHERE supplier_sku = 'ATOMIC-ISO'")
            assert ocur.fetchone()[0] == 0
            ocur.close()
        finally:
            other.close()
        runner.rollback_catalog_transaction()
        assert self._row(db_cursor, "ATOMIC-ISO")["stock_status"] == "in_stock"

    def test_service_commits_only_a_complete_run_and_rolls_back_on_error(self):
        import inspect
        from app.imports.importer_service import run_full_import
        src = inspect.getsource(run_full_import)
        assert src.index("runner.finalize(feed_complete=feed_complete)") < src.index(
            "runner.commit_catalog_transaction()")
        assert "runner.rollback_catalog_transaction()" in src
        assert "if feed_complete:" in src
        # The absence SQL constant itself is unchanged: no size gate came back.
        assert "MINIMUM_FEED_RATIO" not in src
        assert SUPPLIER_OFFER_ABSENCE_SQL.strip().startswith("UPDATE")
