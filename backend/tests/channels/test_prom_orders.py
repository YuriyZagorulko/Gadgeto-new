"""Prom.ua order sync tests (unit for logic, integration for persistence).

No test here performs a real HTTP call: the API client is replaced by a stub,
so the suite is deterministic and offline.

Covers:
* Prom status -> internal enum mapping, and the honest treatment of unknowns
* the regression that made the ORIGINAL importer unusable: lowercase statuses
  raised ``invalid input value for enum orderstatus``, and shipping_amount was
  omitted although the column is NOT NULL
* full ``last_id`` pagination (multiple pages, short page, repeated page)
* order creation, update-in-place on re-sync, duplicate prevention
* order_items creation, quantity, historical unit price, historical line total
* the real external order date (not "now")
* product mapping and unmapped-item handling
"""

import pytest

from app.channels.order_store import VALID_ORDER_STATUSES, is_sale_status, upsert_order
from app.channels.prom.orders import (
    CHANNEL_CODE,
    PROM_STATUS_MAP,
    fetch_all_orders,
    map_prom_status,
    normalize_prom_order,
    save_orders,
)


# ── status mapping ───────────────────────────────────────────────────────────

@pytest.mark.unit
def test_known_prom_statuses_map_to_the_enum():
    assert map_prom_status("paid") == ("PAID", True)
    assert map_prom_status("delivered") == ("DELIVERED", True)
    assert map_prom_status("received") == ("PROCESSING", True)
    assert map_prom_status("pending") == ("PENDING", True)
    assert map_prom_status("cancelled") == ("CANCELLED", True)
    assert map_prom_status("canceled") == ("CANCELLED", True)  # US spelling
    assert map_prom_status("draft") == ("PENDING", True)


@pytest.mark.unit
def test_prom_status_mapping_is_case_and_space_insensitive():
    assert map_prom_status("  PAID ") == ("PAID", True)


@pytest.mark.unit
def test_every_mapped_prom_status_is_a_real_enum_name():
    """A typo here would surface only as an INSERT failure at runtime."""
    for external, internal in PROM_STATUS_MAP.items():
        assert internal in VALID_ORDER_STATUSES, f"{external} -> {internal}"


@pytest.mark.unit
def test_unknown_prom_status_is_pending_and_flagged_not_guessed():
    """`returned` is real in Prom but unverified here: it must NOT become a sale."""
    for value in ("returned", "rejected", "lost", "", None, "banana"):
        status, recognised = map_prom_status(value)
        assert status == "PENDING"
        assert recognised is False


@pytest.mark.unit
def test_only_paid_and_delivered_are_sales_in_prom():
    assert is_sale_status(map_prom_status("paid")[0]) is True
    assert is_sale_status(map_prom_status("delivered")[0]) is True
    assert is_sale_status(map_prom_status("pending")[0]) is False


# ── normalisation ────────────────────────────────────────────────────────────

def _payload(**overrides) -> dict:
    base = {
        "id": 555001,
        "status": "paid",
        "price": "1200.00",
        "delivery_price": "80.00",
        "date_created": "2026-01-15T13:45:00+02:00",
        "client_first_name": "Іван",
        "client_last_name": "Петренко",
        "client_second_name": "П.",
        "phone": "+380501112233",
        "email": "ivan@example.com",
        "delivery_address": "м. Київ, відділення 1",
        "products": [
            {"id": 1, "product_id": "4242", "name": "Корпус", "price": "500.00",
             "total_price": "1000.00", "quantity": 2, "sku": "SKU-1"},
        ],
    }
    base.update(overrides)
    return base


class _StubCursor:
    """Minimal cursor: records SQL, resolves no products (nothing maps)."""

    def execute(self, sql, params=None):
        self.last_sql = sql
        self.last_params = params

    def fetchone(self):
        return None

    def fetchall(self):
        return []


@pytest.mark.unit
def test_normalize_reads_the_real_order_date_not_now():
    order, _ = normalize_prom_order(_StubCursor(), _payload())
    assert order.created_at is not None
    assert (order.created_at.year, order.created_at.month,
            order.created_at.day) == (2026, 1, 15)
    assert order.created_at.hour == 11  # +02:00 converted to UTC


@pytest.mark.unit
def test_normalize_supplies_shipping_amount():
    """shipping_amount is NOT NULL; the original importer omitted it entirely."""
    order, _ = normalize_prom_order(_StubCursor(), _payload())
    assert order.shipping_amount == 8000


@pytest.mark.unit
def test_normalize_converts_money_to_kopiyky():
    order, _ = normalize_prom_order(_StubCursor(), _payload())
    assert order.total_amount == 120000
    assert order.subtotal_amount == 100000  # sum of the item line totals


@pytest.mark.unit
def test_normalize_keeps_quantity_and_historical_prices():
    order, _ = normalize_prom_order(_StubCursor(), _payload())
    item = order.items[0]
    assert item.qty == 2
    assert item.unit_price == 50000        # 500.00 UAH
    assert item.line_total == 100000       # 1000.00 UAH
    assert item.external_product_id == "4242"
    assert item.name == "Корпус"


@pytest.mark.unit
def test_normalize_does_not_use_prom_line_id_as_a_product_id():
    """Prom's `id` on a line is the order-line id, not a product identifier."""
    order, _ = normalize_prom_order(_StubCursor(), _payload())
    assert order.items[0].external_product_id == "4242"
    assert order.items[0].external_item_id == "1"


@pytest.mark.unit
def test_normalize_channel_and_number():
    order, _ = normalize_prom_order(_StubCursor(), _payload())
    assert order.channel_code == CHANNEL_CODE == "prom"
    assert order.number == "PROM-555001"
    assert order.external_order_id == "555001"


@pytest.mark.unit
def test_normalize_reports_an_unknown_status():
    _, unknown = normalize_prom_order(_StubCursor(), _payload(status="returned"))
    assert unknown == ["returned"]


@pytest.mark.unit
def test_normalize_builds_buyer_name():
    order, _ = normalize_prom_order(_StubCursor(), _payload())
    assert order.buyer_name == "Іван П. Петренко"


@pytest.mark.unit
def test_normalize_never_invents_paid_at_or_delivered_at():
    """Prom's list payload carries no such instants; inferring them is guessing."""
    order, _ = normalize_prom_order(_StubCursor(), _payload())
    assert order.paid_at is None
    assert order.delivered_at is None


@pytest.mark.unit
def test_normalize_survives_an_order_without_products():
    order, _ = normalize_prom_order(_StubCursor(), _payload(products=[]))
    assert order.items == []


@pytest.mark.unit
def test_normalize_computes_unit_price_from_a_line_total_when_missing():
    order, _ = normalize_prom_order(
        _StubCursor(),
        _payload(products=[{"id": 9, "product_id": "77", "name": "X",
                            "total_price": "300.00", "quantity": 3}]),
    )
    assert order.items[0].unit_price == 10000   # 300 / 3
    assert order.items[0].line_total == 30000



# ── pagination ───────────────────────────────────────────────────────────────

class _StubClient:
    """Serves canned pages and records the cursors it was asked for."""

    def __init__(self, pages):
        self._pages = pages
        self.calls = []

    async def get_orders_list(self, status=None, limit=100, last_id=None,
                              date_from=None, date_to=None):
        self.calls.append({"last_id": last_id, "limit": limit})
        index = len(self.calls) - 1
        return self._pages[index] if index < len(self._pages) else {"orders": []}


def _page(*ids):
    return {"orders": [{"id": i, "status": "paid"} for i in ids]}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_pagination_walks_every_page():
    client = _StubClient([_page(1, 2), _page(3, 4), _page(5)])
    rows = await fetch_all_orders(client, limit=2)
    assert [r["id"] for r in rows] == [1, 2, 3, 4, 5]
    assert len(client.calls) == 3
    assert client.calls[0]["last_id"] is None
    assert client.calls[1]["last_id"] == 2   # the cursor advances
    assert client.calls[2]["last_id"] == 4


@pytest.mark.unit
@pytest.mark.asyncio
async def test_pagination_stops_on_a_short_page():
    """A page shorter than `limit` IS the last page, so no 3rd call is made."""
    client = _StubClient([_page(1, 2), _page(3)])
    rows = await fetch_all_orders(client, limit=2)
    assert [r["id"] for r in rows] == [1, 2, 3]
    assert len(client.calls) == 2


@pytest.mark.unit
@pytest.mark.asyncio
async def test_pagination_stops_on_an_empty_page():
    """A FULL first page must be followed by one more call that comes back empty."""
    client = _StubClient([_page(1, 2), _page(3, 4), {"orders": []}])
    rows = await fetch_all_orders(client, limit=2)
    assert [r["id"] for r in rows] == [1, 2, 3, 4]
    assert len(client.calls) == 3


@pytest.mark.unit
@pytest.mark.asyncio
async def test_pagination_survives_a_server_that_ignores_the_cursor():
    """A page that repeats the same ids must not loop or duplicate forever."""
    client = _StubClient([_page(1, 2)] * 10)
    rows = await fetch_all_orders(client, limit=2)
    assert [r["id"] for r in rows] == [1, 2]
    assert len(client.calls) == 2  # second call yielded nothing new -> stop


@pytest.mark.unit
@pytest.mark.asyncio
async def test_pagination_respects_the_page_ceiling():
    pages = [_page(i, i + 1) for i in range(1, 40)]
    client = _StubClient(pages)
    rows = await fetch_all_orders(client, limit=2, max_pages=3)
    assert len(client.calls) == 3
    assert len(rows) <= 6


@pytest.mark.unit
@pytest.mark.asyncio
async def test_pagination_skips_rows_without_an_id():
    client = _StubClient([{"orders": [{"status": "paid"}, {"id": 9, "status": "paid"}]}])
    rows = await fetch_all_orders(client, limit=100)
    assert [r["id"] for r in rows] == [9]



# ── persistence (integration) ────────────────────────────────────────────────
#
# ``save_orders`` opens its OWN managed connection (correct for production), so
# it cannot share the transactional ``db_cursor`` fixture.  These tests drive
# ``_save_one_order`` directly on the fixture cursor, which is the same code
# path minus the connection boundary.

@pytest.mark.integration
def test_prom_order_is_created_with_items_and_real_date(db_cursor):
    from app.channels.prom.orders import _save_one_order

    result = _save_one_order(db_cursor, _payload())
    assert result["created"] is True
    assert result["items"] == 1
    assert result["missing_date"] is False
    assert result["status"] == "PAID"

    db_cursor.execute(
        """SELECT channel_code, external_order_id, number, created_at,
                  shipping_amount, total_amount, status
           FROM orders WHERE number='PROM-555001'"""
    )
    row = db_cursor.fetchone()
    assert row["channel_code"] == "prom"
    assert row["external_order_id"] == "555001"
    assert row["shipping_amount"] == 8000     # NOT NULL satisfied
    assert row["total_amount"] == 120000
    assert row["status"] == "PAID"           # uppercase enum, not "paid"
    assert (row["created_at"].year, row["created_at"].month) == (2026, 1)


@pytest.mark.integration
def test_prom_order_items_store_historical_price_and_qty(db_cursor):
    from app.channels.prom.orders import _save_one_order

    _save_one_order(db_cursor, _payload())
    db_cursor.execute(
        """SELECT oi.qty, oi.price, oi.total, oi.product_name, oi.product_sku,
                  oi.external_product_id, oi.product_id
           FROM order_items oi JOIN orders o ON o.id = oi.order_id
           WHERE o.number='PROM-555001'"""
    )
    row = db_cursor.fetchone()
    assert row["qty"] == 2
    assert row["price"] == 50000        # historical unit price
    assert row["total"] == 100000
    assert row["product_name"] == "Корпус"
    assert row["product_sku"] == "SKU-1"
    assert row["external_product_id"] == "4242"
    assert row["product_id"] is None    # unmapped: preserved, not guessed


@pytest.mark.integration
def test_resync_updates_the_prom_order_without_duplicating(db_cursor):
    from app.channels.prom.orders import _save_one_order

    first = _save_one_order(db_cursor, _payload())
    second = _save_one_order(
        db_cursor,
        _payload(status="delivered", price="1500.00",
                 products=[{"id": 1, "product_id": "4242", "name": "Корпус",
                            "price": "750.00", "total_price": "1500.00",
                            "quantity": 2, "sku": "SKU-1"}]),
    )
    assert first["created"] is True
    assert second["created"] is False

    db_cursor.execute("SELECT count(*) AS c FROM orders WHERE number='PROM-555001'")
    assert db_cursor.fetchone()["c"] == 1

    db_cursor.execute("SELECT status, total_amount FROM orders WHERE number='PROM-555001'")
    row = db_cursor.fetchone()
    assert row["status"] == "DELIVERED"
    assert row["total_amount"] == 150000

    db_cursor.execute("SELECT count(*) AS c FROM order_items oi JOIN orders o ON o.id=oi.order_id WHERE o.number='PROM-555001'")
    assert db_cursor.fetchone()["c"] == 1   # reconciled, not duplicated


@pytest.mark.integration
def test_prom_item_maps_to_the_internal_product_by_external_id(db_cursor):
    from app.channels.prom.orders import _save_one_order

    db_cursor.execute(
        """INSERT INTO products (name, slug, price, currency, stock_qty, status,
             is_active, is_visible, created_at, updated_at)
           VALUES ('Prom Mapped', 'prom-mapped-prod', 1, 'UAH', 1, 'PUBLISHED',
             true, true, NOW(), NOW()) RETURNING id"""
    )
    product_id = db_cursor.fetchone()["id"]

    # Prom echoes back the seller's external id, which IS our products.id.
    result = _save_one_order(db_cursor, _payload(products=[
        {"id": 1, "product_id": str(product_id), "name": "Prom Mapped",
         "price": "500.00", "total_price": "1000.00", "quantity": 2, "sku": "S"},
    ]))
    assert result["unmapped_items"] == 0

    db_cursor.execute(
        """SELECT oi.product_id, oi.external_product_id FROM order_items oi
           JOIN orders o ON o.id = oi.order_id WHERE o.number='PROM-555001'"""
    )
    row = db_cursor.fetchone()
    assert row["product_id"] == product_id


@pytest.mark.integration
def test_prom_empty_product_list_does_not_wipe_existing_items(db_cursor):
    from app.channels.prom.orders import _save_one_order

    _save_one_order(db_cursor, _payload())
    _save_one_order(db_cursor, _payload(products=[]))

    db_cursor.execute(
        """SELECT count(*) AS c FROM order_items oi JOIN orders o ON o.id=oi.order_id
           WHERE o.number='PROM-555001'"""
    )
    assert db_cursor.fetchone()["c"] == 1


@pytest.mark.unit
def test_save_orders_counts_and_survives_an_empty_batch():
    assert save_orders([]) == {
        "fetched": 0, "created": 0, "updated": 0, "skipped": 0, "items": 0,
        "unmapped_items": 0, "orders_without_items": 0, "missing_dates": 0,
        "unknown_statuses": [], "errors": [],
    }

    assert is_sale_status(map_prom_status("cancelled")[0]) is False
