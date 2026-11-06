"""Stock on a marketplace follows products.stock_status.

Content eligibility decides whether a channel may carry the card.
Availability decides whether that card can be bought.  An already published
out-of-stock product must stay in the update, and a failed or interrupted
export must not drop that obligation.
"""
from __future__ import annotations

import inspect
from datetime import timedelta
from xml.etree.ElementTree import fromstring

import psycopg2
import pytest

from app.channels.availability_sync import (
    confirm_listing_stock,
    pending_published_oos_ids,
    prepend_stock_obligations,
    release_stale_syncing,
)
from app.channels.export_listings import finish_listing_ok
from app.channels.export_run import (
    _flush_commercial_updates,
    reconcile_stale_runs,
    run_export,
)
from app.channels.google.model import availability_for
from app.channels.prom.feed import _build_xml
from app.channels.rozetka.payload import final_stock_quantity

pytestmark = pytest.mark.integration


def _rozetka(cur) -> int:
    cur.execute(
        "SELECT id FROM channels WHERE code='rozetka' ORDER BY id LIMIT 1"
    )
    row = cur.fetchone()
    if row:
        return int(row["id"])
    cur.execute(
        """INSERT INTO channels (code, name, is_enabled, created_at, updated_at)
           VALUES ('rozetka', 'Rozetka', TRUE, NOW(), NOW()) RETURNING id"""
    )
    return int(cur.fetchone()["id"])


def _product(cur, sku, stock_status, *, updated="NOW()"):
    cur.execute(
        f"""INSERT INTO products
                (name, slug, sku, price, currency, stock_qty, stock_status,
                 is_active, is_visible, status, created_at, updated_at)
            VALUES (%s, %s, %s, 10000, 'UAH', 0, %s,
                    TRUE, TRUE, 'PUBLISHED', NOW() - interval '2 days', {updated})
            RETURNING id""",
        (sku, sku.lower(), sku, stock_status),
    )
    return int(cur.fetchone()["id"])


def _listing(cur, channel_id, product_id, *, synced="NOW() - interval '5 days'",
             status="SUCCESS", external="rz-1", attempt="NOW() - interval '2 hours'"):
    cur.execute(
        f"""INSERT INTO channel_listings
                (product_id, channel_id, publication_status, sync_status,
                 external_id, rz_item_id, last_synced_at, last_attempt_at,
                 created_at, updated_at)
            VALUES (%s, %s, 'PUBLISHED'::channelpublicationstatus,
                    %s::channelsyncstatus, %s, %s, {synced}, {attempt},
                    NOW(), NOW())
            RETURNING id""",
        (product_id, channel_id, status, external, external),
    )
    return int(cur.fetchone()["id"])


class TestStockObligation:
    def test_in_stock_quantity_is_positive_and_oos_is_zero(self):
        assert final_stock_quantity({
            "product_status": "PUBLISHED", "stock_status": "in_stock",
            "stock_qty": 0,
        }) > 0
        assert final_stock_quantity({
            "product_status": "PUBLISHED", "stock_status": "out_of_stock",
            "stock_qty": 10,
        }) == 0
        assert final_stock_quantity({
            "product_status": "PUBLISHED", "stock_status": "backorder",
            "stock_qty": 4,
        }) == 0
        assert final_stock_quantity({
            "product_status": "PUBLISHED", "stock_status": "",
            "stock_qty": 3,
        }) == 0
        assert availability_for("in_stock") == "in stock"
        assert availability_for("backorder") == "out of stock"
        assert availability_for(None) == "out of stock"
        assert availability_for("out_of_stock") == "out of stock"

    def test_manual_selection_still_includes_published_oos(self, db_cursor):
        channel = _rozetka(db_cursor)
        product = _product(db_cursor, "AVAIL-OOS", "out_of_stock")
        _listing(db_cursor, channel, product)
        pending = pending_published_oos_ids(db_cursor, channel)
        chosen = prepend_stock_obligations([999001], pending)
        assert product in pending
        assert chosen.index(product) < chosen.index(999001)
        assert chosen.count(product) == 1

    def test_partial_does_not_clear_the_obligation(self, db_cursor):
        channel = _rozetka(db_cursor)
        product = _product(db_cursor, "AVAIL-PARTIAL", "out_of_stock")
        _listing(db_cursor, channel, product)
        assert product in pending_published_oos_ids(db_cursor, channel)

    def test_interrupted_syncing_can_be_retried(self, db_cursor):
        channel = _rozetka(db_cursor)
        product = _product(db_cursor, "AVAIL-SYNC", "out_of_stock")
        listing = _listing(
            db_cursor, channel, product, status="SYNCING",
            synced="NULL", attempt="NOW() - interval '3 hours'",
        )
        assert release_stale_syncing(db_cursor, 15) >= 1
        db_cursor.execute(
            "SELECT sync_status, last_synced_at FROM channel_listings WHERE id=%s",
            (listing,),
        )
        row = db_cursor.fetchone()
        assert row["sync_status"] == "ERROR"
        assert row["last_synced_at"] is None
        assert product in pending_published_oos_ids(db_cursor, channel)

    def test_live_syncing_is_not_reset(self, db_cursor):
        channel = _rozetka(db_cursor)
        product = _product(db_cursor, "AVAIL-LIVE", "out_of_stock")
        listing = _listing(
            db_cursor, channel, product, status="SYNCING",
            synced="NULL", attempt="NOW()",
        )
        db_cursor.execute(
            """INSERT INTO sync_runs
                   (channel_id, run_type, status, heartbeat_at,
                    created_at, updated_at)
               VALUES (%s, 'EXPORT', 'RUNNING', NOW(), NOW(), NOW())""",
            (channel,),
        )
        release_stale_syncing(db_cursor, 15)
        db_cursor.execute(
            "SELECT sync_status FROM channel_listings WHERE id=%s", (listing,),
        )
        assert db_cursor.fetchone()["sync_status"] == "SYNCING"

    def test_failed_send_does_not_touch_last_synced_at(self):
        class _Cur:
            def __init__(self):
                self.calls = []

            def execute(self, sql, params=None):
                self.calls.append(sql)

        class _Client:
            def mass_update_price_stock(self, items):
                from app.channels.rozetka.api import RozetkaMassUpdateError
                raise RozetkaMassUpdateError({"7": {"reason": ["rejected"]}})

        class _Adapter:
            _client = _Client()

        cur = _Cur()
        _flush_commercial_updates({
            "_pending_commercial": [{
                "listing_id": 5, "rz_item_id": 7, "sku": "S",
                "price": 0, "stock_qty": 0, "commercial_hash": "h",
                "need_stock": True, "need_price": False,
            }],
            "adapter": _Adapter(),
            "cur": cur,
            "classify": lambda exc: ("validation", False),
        })
        joined = "\n".join(cur.calls)
        assert "last_synced_at" not in joined
        assert "ERROR" in joined

    def test_successful_send_records_last_synced_at(self):
        class _Cur:
            def __init__(self):
                self.calls = []

            def execute(self, sql, params=None):
                self.calls.append(sql)

        class _Client:
            def mass_update_price_stock(self, items):
                return None

        class _Adapter:
            _client = _Client()

        cur = _Cur()
        _flush_commercial_updates({
            "_pending_commercial": [{
                "listing_id": 5, "rz_item_id": 7, "sku": "S",
                "price": 0, "stock_qty": 0, "commercial_hash": "h",
                "need_stock": True, "need_price": False,
            }],
            "adapter": _Adapter(),
            "cur": cur,
            "classify": lambda exc: ("validation", False),
        })
        assert any("last_synced_at" in sql for sql in cur.calls)

    def test_confirmed_listing_is_not_sent_again(self, db_cursor):
        channel = _rozetka(db_cursor)
        product = _product(db_cursor, "AVAIL-DONE", "out_of_stock",
                           updated="NOW() - interval '1 hour'")
        listing = _listing(db_cursor, channel, product, synced="NULL")
        assert product in pending_published_oos_ids(db_cursor, channel)
        confirm_listing_stock(db_cursor, listing)
        assert product not in pending_published_oos_ids(db_cursor, channel)
        confirm_listing_stock(db_cursor, listing)
        assert product not in pending_published_oos_ids(db_cursor, channel)

    def test_one_failure_does_not_drop_the_other_product(self, db_cursor):
        channel = _rozetka(db_cursor)
        done = _product(db_cursor, "AVAIL-OK", "out_of_stock",
                        updated="NOW() - interval '1 hour'")
        waiting = _product(db_cursor, "AVAIL-WAIT", "out_of_stock")
        done_listing = _listing(db_cursor, channel, done, external="rz-ok",
                                synced="NULL")
        _listing(db_cursor, channel, waiting, external="rz-wait", synced="NULL")
        confirm_listing_stock(db_cursor, done_listing)
        pending = pending_published_oos_ids(db_cursor, channel)
        assert done not in pending
        assert waiting in pending

    def test_reconcile_does_not_create_another_export(self):
        source = inspect.getsource(reconcile_stale_runs)
        assert "start_export_run" not in source
        assert "INSERT INTO sync_runs" not in source
        assert "release_stale_syncing" not in source
        assert "release_stale_syncing" in inspect.getsource(run_export)
        listing_ok = inspect.getsource(finish_listing_ok)
        assert "last_synced_at=" not in listing_ok
        assert "last_synced_at =" not in listing_ok

    def test_stale_in_stock_listing_stays_obligatory(self, db_cursor):
        channel = _rozetka(db_cursor)
        stale = _product(db_cursor, "AVAIL-IN-STALE", "in_stock")
        fresh = _product(db_cursor, "AVAIL-IN-FRESH", "in_stock",
                         updated="NOW() - interval '3 days'")
        other = _product(db_cursor, "AVAIL-BACK", "backorder")
        _listing(db_cursor, channel, stale, external="rz-in-stale",
                 synced="NOW() - interval '5 days'")
        _listing(db_cursor, channel, fresh, external="rz-in-fresh",
                 synced="NOW()")
        _listing(db_cursor, channel, other, external="rz-back", synced="NULL")
        pending = pending_published_oos_ids(db_cursor, channel)
        assert stale in pending
        assert other in pending
        assert fresh not in pending

    def test_changed_product_version_is_not_confirmed(self, db_cursor):
        channel = _rozetka(db_cursor)
        product = _product(db_cursor, "AVAIL-RACE", "out_of_stock")
        listing = _listing(db_cursor, channel, product, synced="NULL")
        db_cursor.execute(
            "SELECT updated_at FROM products WHERE id=%s", (product,),
        )
        current = db_cursor.fetchone()["updated_at"]
        confirm_listing_stock(db_cursor, listing, current - timedelta(seconds=5))
        assert product in pending_published_oos_ids(db_cursor, channel)
        db_cursor.execute(
            "SELECT last_synced_at FROM channel_listings WHERE id=%s", (listing,),
        )
        assert db_cursor.fetchone()["last_synced_at"] is None
        confirm_listing_stock(db_cursor, listing, current)
        assert product not in pending_published_oos_ids(db_cursor, channel)

    def test_never_published_oos_is_not_an_obligation(self, db_cursor):
        channel = _rozetka(db_cursor)
        product = _product(db_cursor, "AVAIL-NEW", "out_of_stock")
        assert product not in pending_published_oos_ids(db_cursor, channel)

    def test_obligation_query_has_no_page_limit(self):
        sql = inspect.getsource(pending_published_oos_ids)
        assert "LIMIT" not in sql.upper()
        owed = list(range(1, 401))
        selected = prepend_stock_obligations([500, 1, 900], owed)
        assert selected[:400] == owed
        assert selected.count(1) == 1
        assert 900 in selected

    def test_export_walks_the_whole_list_unless_a_diagnostic_cap_is_set(self):
        source = inspect.getsource(run_export)
        assert "for idx, product_id in enumerate(product_ids" in source
        assert "product_ids[:export_limit]" in source
        assert "EXPORT_LIMIT" in source

    def test_published_listing_blocks_deleting_the_product(self, db_cursor):
        channel = _rozetka(db_cursor)
        product = _product(db_cursor, "AVAIL-KEEP", "out_of_stock")
        listing = _listing(db_cursor, channel, product, external="rz-keep")
        db_cursor.execute("SAVEPOINT keep_product")
        with pytest.raises(psycopg2.Error):
            db_cursor.execute("DELETE FROM products WHERE id=%s", (product,))
        db_cursor.execute("ROLLBACK TO SAVEPOINT keep_product")
        db_cursor.execute("SELECT id FROM products WHERE id=%s", (product,))
        assert db_cursor.fetchone() is not None
        db_cursor.execute(
            "SELECT id FROM channel_listings WHERE id=%s", (listing,),
        )
        assert db_cursor.fetchone() is not None


class TestPromSelection:
    def test_hidden_product_stays_out_and_published_oos_stays_in(self, db_cursor):
        db_cursor.execute(
            "SELECT id FROM channels WHERE code='prom' ORDER BY id LIMIT 1"
        )
        channel = int(db_cursor.fetchone()["id"])
        db_cursor.execute(
            "INSERT INTO categories (name, slug, is_active, sort_order,"
            " created_at, updated_at) VALUES"
            " ('avail cat', 'avail-cat-oos', TRUE, 0, NOW(), NOW()) RETURNING id"
        )
        category = int(db_cursor.fetchone()["id"])
        db_cursor.execute(
            "INSERT INTO channel_external_categories"
            " (channel_id, external_id, name, taxonomy_kind, created_at, updated_at)"
            " VALUES (%s, 'avail-ext', 'Avail', 'marketplace', NOW(), NOW())",
            (channel,),
        )
        db_cursor.execute(
            "INSERT INTO channel_category_mappings"
            " (channel_id, internal_category_id, external_category_id,"
            "  external_category_name, status, source, created_at, updated_at)"
            " VALUES (%s, %s, 'avail-ext', 'Avail', 'accepted', 'test', NOW(), NOW())",
            (channel, category),
        )

        def _card(sku, status, stock):
            db_cursor.execute(
                "INSERT INTO products (name, slug, sku, price, currency,"
                " stock_qty, stock_status, is_active, is_visible, status,"
                " created_at, updated_at) VALUES"
                " (%s, %s, %s, 10000, 'UAH', 0, %s, TRUE, TRUE, %s, NOW(), NOW())"
                " RETURNING id",
                (sku, sku.lower(), sku, stock, status),
            )
            pid = int(db_cursor.fetchone()["id"])
            db_cursor.execute(
                "INSERT INTO product_categories"
                " (product_id, category_id, created_at, updated_at)"
                " VALUES (%s, %s, NOW(), NOW())",
                (pid, category),
            )
            db_cursor.execute(
                "INSERT INTO product_images (product_id, url, sort_order,"
                " is_primary, is_supplier_image, is_suppressed, created_at, updated_at)"
                " VALUES (%s, %s, 0, TRUE, FALSE, FALSE, NOW(), NOW())",
                (pid, "https://cdn.example.com/%s.jpg" % sku.lower()),
            )
            return pid

        oos = _card("AVAIL-PROM-OOS", "PUBLISHED", "out_of_stock")
        ready = _card("AVAIL-PROM-IN", "PUBLISHED", "in_stock")
        hidden = _card("AVAIL-PROM-HID", "HIDDEN", "out_of_stock")
        from app.channels.prom.export_selection import (
            save_selection,
            select_product_ids,
        )
        from app.channels.prom.feed import fetch_exportable_products
        save_selection(db_cursor, channel, 100, [category])
        selected = set(select_product_ids(db_cursor, channel))
        assert oos in selected and ready in selected
        assert hidden not in selected
        rows = {
            r["id"]: r for r in fetch_exportable_products(
                db_cursor, channel, restrict_to_ids={oos, ready, hidden},
            )
        }
        assert rows[ready]["available"] is True
        assert rows[oos]["available"] is False
        assert hidden not in rows


class TestPromFeedAvailability:
    def test_published_oos_offer_is_unavailable_not_removed(self):
        xml = _build_xml(
            {"10": "Phones"},
            [{
                "id": 174475,
                "name": "Nubia",
                "export_price": 100,
                "available": False,
                "external_category_id": "10",
                "brand_name": "ZTE",
                "image_urls": ["https://cdn.example.com/nubia.jpg"],
            }],
            "",
        )
        offer = fromstring(xml.decode() if isinstance(xml, bytes) else xml).find(".//offer")
        assert offer.get("id") == "174475"
        assert offer.get("available") == "false"

    def test_published_in_stock_offer_is_available(self):
        xml = _build_xml(
            {"10": "Phones"},
            [{
                "id": 1,
                "name": "In stock",
                "export_price": 100,
                "available": True,
                "external_category_id": "10",
                "brand_name": None,
                "image_urls": ["https://cdn.example.com/a.jpg"],
            }],
            "",
        )
        root = fromstring(xml.decode() if isinstance(xml, bytes) else xml)
        assert root.find(".//offer").get("available") == "true"
