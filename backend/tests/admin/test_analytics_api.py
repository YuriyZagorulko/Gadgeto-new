"""Analytics API tests (integration, against the dedicated test database).

NOTE on isolation: the endpoints are exercised through ``TestClient``, which
opens its OWN database connection, so the shared ``db_cursor`` transaction is
invisible to it.  This suite therefore follows the established convention of
``test_order_attribution.py`` / ``test_admin_order_delete.py``: the ``committed``
fixture COMMITs every row it creates and deletes them again in teardown.
Nothing is ever written to the dev database, and no test depends on ambient
data (each seeds exactly what it asserts on).

The suite pins the guarantees the dashboard depends on:

* only ``SALE_STATUSES`` count; PENDING/PROCESSING/CANCELLED/REFUNDED never do
* revenue is ``SUM(order_items.total)``, never ``products.price``
* ``/summary`` and ``/channels`` can never disagree about revenue
* an unmapped item still counts in the channel totals but has no product row
* date bounds are inclusive on both ends
* marketplace orders never appear as a traffic source
* auth is enforced exactly as the rest of the admin API enforces it
"""

import uuid
from datetime import datetime
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.api.admin.analytics import (
    ACQUISITION_SOURCES,
    PRODUCT_SORT_COLUMNS,
    classify_source,
)
from app.api.admin.deps import require_admin
from app.main import app
from app.models.order import SALE_STATUSES

BASE = "/api/v1/admin/analytics"


class _FakeCursor:
    """Serves canned rows so a query's SHAPE can be asserted without a DB."""

    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def execute(self, *a, **kw):
        return None

    def close(self):
        pass


class _FakeConn:
    closed = False

    def close(self):
        self.closed = True


@pytest.fixture
def client():
    # No lifespan context: isolated endpoint tests must not run startup jobs.
    return TestClient(app)


@pytest.fixture(autouse=True)
def override_admin_auth():
    app.dependency_overrides[require_admin] = lambda: {
        "id": 1, "email": "admin@test.com", "role": "ADMIN",
    }
    yield
    app.dependency_overrides.pop(require_admin, None)


# ── seeding helpers ──────────────────────────────────────────────────────────

def _first_id(row) -> int:
    """``db_connection`` yields plain tuple cursors; the app uses dict cursors."""
    return int(row["id"] if isinstance(row, dict) else row[0])


def _product(cur, name="Test Product", slug=None, price=99999999) -> int:
    """Insert a product. ``price`` defaults to a value wildly unlike any sale
    price, so a bug that reads the catalogue price cannot pass."""
    slug = slug or f"an-{uuid.uuid4().hex[:16]}"
    cur.execute(
        """INSERT INTO products (name, slug, price, currency, stock_qty, status,
             is_active, is_visible, created_at, updated_at)
           VALUES (%s, %s, %s, 'UAH', 10, 'PUBLISHED', true, true, NOW(), NOW())
           RETURNING id""",
        (name, slug, price),
    )
    return _first_id(cur.fetchone())


def _order(cur, *, channel="website", status="DELIVERED",
           created="2026-03-15 12:00:00", first_source=None,
           first_medium=None, first_gclid=None, items=()) -> int:
    """Insert one order plus its lines.

    ``items`` = [(product_id, qty, unit_price, name)].  ``unit_price`` is the
    HISTORICAL price in kopiyky; ``products.price`` defaults to a wildly
    different number so a bug reading the catalogue price cannot pass.
    """
    number = f"AN-{uuid.uuid4().hex[:20]}"
    cur.execute(
        """INSERT INTO orders (number, channel_code, buyer_name, email, phone,
             status, total_amount, subtotal_amount, shipping_amount,
             first_source, first_medium, first_gclid, created_at, updated_at)
           VALUES (%s, %s, 'Buyer', 'b@example.com', '+380000000000', %s,
                   0, 0, 0, %s, %s, %s, %s, %s) RETURNING id""",
        (number, channel, status, first_source, first_medium, first_gclid,
         created, created),
    )
    order_id = _first_id(cur.fetchone())
    total = 0
    for product_id, qty, unit, name in items:
        cur.execute(
            """INSERT INTO order_items (order_id, product_id, product_name,
                 product_sku, qty, price, total, created_at, updated_at)
               VALUES (%s, %s, %s, 'SKU-T', %s, %s, %s, NOW(), NOW())""",
            (order_id, product_id, name, qty, unit, qty * unit),
        )
        total += qty * unit
    cur.execute("UPDATE orders SET total_amount=%s, subtotal_amount=%s WHERE id=%s",
                (total, total, order_id))
    return order_id


# ── committed seeding ────────────────────────────────────────────────────────
#
# TestClient opens its OWN connection, so the db_cursor transaction is invisible
# to the endpoint.  The established convention (test_order_attribution.py,
# test_admin_order_delete.py) is to COMMIT the fixtures and clean up explicitly.

@pytest.fixture
def committed(db_connection):
    """Yield a seeding facade that commits, and delete everything afterwards.

    Rows are tagged with a per-test prefix so teardown removes exactly what the
    test created and nothing else.  Without this the endpoints would see an
    empty database and every assertion would be meaningless.
    """
    created = {"products": [], "orders": []}

    class Facade:
        def product(self, name="Test Product", price=99999999) -> int:
            pid = _product(db_connection.cursor(), name, price=price)
            db_connection.commit()
            created["products"].append(pid)
            return pid

        def order(self, **kwargs) -> int:
            oid = _order(db_connection.cursor(), **kwargs)
            db_connection.commit()
            created["orders"].append(oid)
            return oid

    yield Facade()

    cur = db_connection.cursor()
    # Order matters: order_items reference BOTH orders and products, so the
    # items must go first, then the orders, then the products.
    if created["orders"]:
        cur.execute("DELETE FROM order_items WHERE order_id = ANY(%s)",
                    (created["orders"],))
        cur.execute("DELETE FROM orders WHERE id = ANY(%s)", (created["orders"],))
    if created["products"]:
        cur.execute("DELETE FROM order_items WHERE product_id = ANY(%s)",
                    (created["products"],))
        cur.execute("DELETE FROM products WHERE id = ANY(%s)", (created["products"],))
    db_connection.commit()


# ── summary ──────────────────────────────────────────────────────────────────

def test_summary_with_zero_sales(client, committed):
    """No sale orders at all -> all zeros, never a division error."""
    resp = client.get(f"{BASE}/summary")
    assert resp.status_code == 200
    data = resp.json()
    assert data["orders"] == 0
    assert data["units"] == 0
    assert data["revenue"] == 0
    assert data["average_order_value"] == 0
    # All three channels present even with no data, so the legend is stable.
    assert set(data["channels"]) == {"website", "prom", "rozetka"}


def test_summary_website_sale(client, committed):
    pid = committed.product("Website Widget")
    committed.order(channel="website", status="DELIVERED",
           items=[(pid, 2, 50000, "Website Widget")])

    data = client.get(f"{BASE}/summary").json()
    assert data["orders"] == 1
    assert data["units"] == 2
    assert data["revenue"] == 100000          # 2 x 500.00 UAH
    assert data["average_order_value"] == 100000
    assert data["channels"]["website"] == {"orders": 1, "units": 2, "revenue": 100000}
    assert data["channels"]["prom"]["revenue"] == 0


def test_summary_prom_sale(client, committed):
    pid = committed.product("Prom Widget")
    committed.order(channel="prom", status="PAID",
           items=[(pid, 1, 250000, "Prom Widget")])

    data = client.get(f"{BASE}/summary").json()
    assert data["channels"]["prom"] == {"orders": 1, "units": 1, "revenue": 250000}
    assert data["channels"]["website"]["orders"] == 0


def test_summary_rozetka_sale(client, committed):
    pid = committed.product("Rozetka Widget")
    committed.order(channel="rozetka", status="DELIVERED",
           items=[(pid, 3, 10000, "Rozetka Widget")])

    data = client.get(f"{BASE}/summary").json()
    assert data["channels"]["rozetka"] == {"orders": 1, "units": 3, "revenue": 30000}


def test_summary_mixed_channels(client, committed):
    a = committed.product("Mix A")
    b = committed.product("Mix B")
    c = committed.product("Mix C")
    committed.order(channel="website", items=[(a, 1, 10000, "Mix A")])
    committed.order(channel="prom", items=[(b, 2, 20000, "Mix B")])
    committed.order(channel="rozetka", items=[(c, 4, 5000, "Mix C")])

    data = client.get(f"{BASE}/summary").json()
    assert data["orders"] == 3
    assert data["units"] == 7
    assert data["revenue"] == 10000 + 40000 + 20000
    # AOV is revenue / ORDERS (3), not revenue / items (7).
    assert data["average_order_value"] == 70000 // 3


@pytest.mark.parametrize("excluded", ["PENDING", "PROCESSING", "CANCELLED", "REFUNDED"])
def test_non_sale_statuses_are_excluded(client, committed, excluded):
    pid = committed.product(f"Excl {excluded}")
    committed.order(channel="website", status=excluded,
           items=[(pid, 5, 99000, "Excl")])

    data = client.get(f"{BASE}/summary").json()
    assert data["orders"] == 0
    assert data["units"] == 0
    assert data["revenue"] == 0
    assert data["average_order_value"] == 0


@pytest.mark.parametrize("status", list(SALE_STATUSES))
def test_every_sale_status_counts(client, committed, status):
    pid = committed.product(f"Sale {status}")
    committed.order(status=status, items=[(pid, 1, 7000, "Sale")])

    data = client.get(f"{BASE}/summary").json()
    assert data["orders"] == 1
    assert data["revenue"] == 7000


def test_revenue_comes_from_order_items_not_catalog_price(client, committed):
    """products.price is 99999999; the historical line total must win."""
    pid = committed.product("Price Trap", price=99999999)
    committed.order(items=[(pid, 1, 12345, "Price Trap")])

    data = client.get(f"{BASE}/summary").json()
    assert data["revenue"] == 12345
    assert data["revenue"] != 99999999


def test_sale_order_without_items_still_counts_as_an_order(client, committed):
    """Honest edge case: it lowers the average rather than vanishing."""
    committed.order(items=[])
    data = client.get(f"{BASE}/summary").json()
    assert data["orders"] == 1
    assert data["units"] == 0
    assert data["revenue"] == 0
    assert data["average_order_value"] == 0


def test_unmapped_item_stays_in_channel_totals(client, committed):
    """An item with no internal product must not lose its money."""
    committed.order(channel="prom", status="PAID",
           items=[(None, 2, 50000, "Unmapped Marketplace Item")])

    data = client.get(f"{BASE}/summary").json()
    assert data["revenue"] == 100000
    assert data["units"] == 2
    assert data["channels"]["prom"]["revenue"] == 100000



# ── channels ─────────────────────────────────────────────────────────────────

def test_channels_always_returns_all_three(client, committed):
    """All three sources are present even with nothing sold in this window."""
    # A window with no sales at all makes the zero-share assertions exact,
    # regardless of whatever else the test database happens to contain.
    data = client.get(f"{BASE}/channels",
                      params={"from": "1990-01-01", "to": "1990-01-02"}).json()
    assert [c["channel"] for c in data["items"]] == ["website", "prom", "rozetka"]
    assert all(c["orders"] == 0 and c["revenue"] == 0 for c in data["items"])
    # Zero revenue -> every share is 0.0, never a division by zero.
    assert all(c["revenue_share"] == 0.0 for c in data["items"])


def test_channels_revenue_shares_sum_to_one(client, committed):
    a = committed.product("Share A")
    b = committed.product("Share B")
    committed.order(channel="website", items=[(a, 1, 75000, "Share A")])
    committed.order(channel="rozetka", items=[(b, 1, 25000, "Share B")])

    items = {c["channel"]: c for c in client.get(f"{BASE}/channels").json()["items"]}
    assert items["website"]["revenue"] == 75000
    assert items["rozetka"]["revenue"] == 25000
    assert items["website"]["revenue_share"] == 0.75
    assert items["rozetka"]["revenue_share"] == 0.25
    assert items["prom"]["revenue_share"] == 0.0
    total = sum(c["revenue_share"] for c in items.values())
    assert abs(total - 1.0) < 1e-3


def test_summary_and_channels_agree_on_revenue(client, committed):
    """Consistency guard: the two endpoints share one aggregate by design."""
    a = committed.product("Agree A")
    b = committed.product("Agree B")
    c = committed.product("Agree C")
    committed.order(channel="website", items=[(a, 2, 10000, "Agree A")])
    committed.order(channel="prom", items=[(b, 1, 30000, "Agree B")])
    committed.order(channel="rozetka", items=[(c, 3, 5000, "Agree C")])

    summary = client.get(f"{BASE}/summary").json()
    channels = client.get(f"{BASE}/channels").json()
    assert summary["revenue"] == channels["total_revenue"]
    assert sum(c["revenue"] for c in channels["items"]) == summary["revenue"]
    assert sum(c["orders"] for c in channels["items"]) == summary["orders"]
    assert sum(c["units"] for c in channels["items"]) == summary["units"]


def test_channel_filter_narrows_the_summary(client, committed):
    a = committed.product("Filter A")
    b = committed.product("Filter B")
    committed.order(channel="website", items=[(a, 1, 10000, "Filter A")])
    committed.order(channel="prom", items=[(b, 1, 90000, "Filter B")])

    data = client.get(f"{BASE}/summary", params={"channel": "prom"}).json()
    assert data["orders"] == 1
    assert data["revenue"] == 90000
    assert data["channel_filter"] == "prom"


def test_unknown_channel_is_rejected(client):
    resp = client.get(f"{BASE}/summary", params={"channel": "amazon"})
    assert resp.status_code == 422
    assert "amazon" in resp.json()["detail"]


# ── date filtering ───────────────────────────────────────────────────────────

def test_from_boundary_is_inclusive(client, committed):
    pid = committed.product("Boundary")
    committed.order(created="2026-03-15 00:00:00",
           items=[(pid, 1, 10000, "Boundary")])

    # The order sits exactly on the lower bound and must be INCLUDED.
    data = client.get(f"{BASE}/summary", params={"from": "2026-03-15"}).json()
    assert data["orders"] == 1

    data = client.get(f"{BASE}/summary", params={"from": "2026-03-16"}).json()
    assert data["orders"] == 0


def test_to_boundary_is_inclusive_whole_day(client, committed):
    pid = committed.product("EndBoundary")
    committed.order(created="2026-03-15 23:59:59",
           items=[(pid, 1, 10000, "EndBoundary")])

    # A bare `to` date must cover the entire day, not just midnight.
    data = client.get(f"{BASE}/summary", params={"to": "2026-03-15"}).json()
    assert data["orders"] == 1

    data = client.get(f"{BASE}/summary", params={"to": "2026-03-14"}).json()
    assert data["orders"] == 0


def test_order_outside_range_is_excluded(client, committed):
    a = committed.product("Inside")
    b = committed.product("Outside")
    committed.order(created="2026-03-10 10:00:00", items=[(a, 1, 10000, "Inside")])
    committed.order(created="2026-06-10 10:00:00", items=[(b, 1, 70000, "Outside")])

    data = client.get(f"{BASE}/summary",
                      params={"from": "2026-03-01", "to": "2026-03-31"}).json()
    assert data["orders"] == 1
    assert data["revenue"] == 10000


def test_multiple_channels_inside_one_range(client, committed):
    a = committed.product("Range A")
    b = committed.product("Range B")
    c = committed.product("Range C")
    committed.order(channel="website", created="2026-03-10 08:00:00",
           items=[(a, 1, 10000, "Range A")])
    committed.order(channel="prom", created="2026-03-12 08:00:00",
           items=[(b, 2, 20000, "Range B")])
    committed.order(channel="rozetka", created="2026-03-20 08:00:00",
           items=[(c, 1, 5000, "Range C")])

    data = client.get(f"{BASE}/summary",
                      params={"from": "2026-03-01", "to": "2026-03-15"}).json()
    assert data["orders"] == 2
    assert data["revenue"] == 10000 + 40000
    assert data["channels"]["rozetka"]["orders"] == 0


def test_inverted_range_is_rejected(client):
    resp = client.get(f"{BASE}/summary",
                      params={"from": "2026-05-01", "to": "2026-01-01"})
    assert resp.status_code == 422


def test_unbounded_period_is_reported(client, committed):
    """No from/to means FULL history, not an invented 7/30/90-day window."""
    pid = committed.product("Ancient")
    committed.order(created="2019-01-05 10:00:00", items=[(pid, 1, 10000, "Ancient")])

    data = client.get(f"{BASE}/summary").json()
    assert data["period"]["unbounded"] is True
    assert data["orders"] == 1          # the 2019 order is included



# ── sales over time ──────────────────────────────────────────────────────────

def test_daily_grouping_puts_orders_on_their_own_day(client, committed):
    a = committed.product("Day A")
    b = committed.product("Day B")
    committed.order(created="2026-03-10 09:00:00", items=[(a, 1, 10000, "Day A")])
    committed.order(created="2026-03-12 18:00:00", items=[(b, 2, 5000, "Day B")])

    data = client.get(f"{BASE}/sales-over-time").json()
    assert data["group"] == "day"
    by_date = {p["date"]: p for p in data["items"]}
    assert by_date["2026-03-10"]["revenue"] == 10000
    assert by_date["2026-03-10"]["units"] == 1
    assert by_date["2026-03-12"]["revenue"] == 10000
    assert by_date["2026-03-12"]["orders"] == 1
    assert "2026-03-11" not in by_date      # no sales that day -> not a bucket


def test_multiple_orders_on_the_same_day_are_merged(client, committed):
    a = committed.product("Merge A")
    b = committed.product("Merge B")
    committed.order(created="2026-03-10 09:00:00", items=[(a, 1, 10000, "Merge A")])
    committed.order(created="2026-03-10 21:00:00", items=[(b, 3, 2000, "Merge B")])

    points = client.get(f"{BASE}/sales-over-time").json()["items"]
    assert len(points) == 1
    point = points[0]
    assert point["date"] == "2026-03-10"
    assert point["orders"] == 2            # two distinct orders, one bucket
    assert point["units"] == 4
    assert point["revenue"] == 10000 + 6000


def test_multiple_channels_on_the_same_day_are_merged(client, committed):
    a = committed.product("DayMix A")
    b = committed.product("DayMix B")
    committed.order(channel="website", created="2026-03-10 09:00:00",
           items=[(a, 1, 10000, "DayMix A")])
    committed.order(channel="prom", created="2026-03-10 15:00:00",
           items=[(b, 1, 30000, "DayMix B")])

    point = client.get(f"{BASE}/sales-over-time").json()["items"][0]
    assert point["orders"] == 2
    assert point["revenue"] == 40000


def test_cancelled_order_is_excluded_from_the_series(client, committed):
    a = committed.product("Cancelled Day")
    b = committed.product("Pending Day")
    committed.order(created="2026-03-10 09:00:00", status="CANCELLED",
           items=[(a, 9, 99000, "Cancelled Day")])
    committed.order(created="2026-03-10 10:00:00", status="PENDING",
           items=[(b, 9, 99000, "Pending Day")])

    assert client.get(f"{BASE}/sales-over-time").json()["items"] == []


def test_bounded_range_is_zero_filled(client, committed):
    a = committed.product("Gap A")
    committed.order(created="2026-03-10 09:00:00", items=[(a, 1, 10000, "Gap A")])

    data = client.get(f"{BASE}/sales-over-time",
                      params={"from": "2026-03-10", "to": "2026-03-13"}).json()
    assert data["zero_filled"] is True
    assert [p["date"] for p in data["items"]] == [
        "2026-03-10", "2026-03-11", "2026-03-12", "2026-03-13",
    ]
    # The quiet days are explicit zeros, not missing points -- and they carry
    # all three channel counters so the chart's lines stay stable.
    assert data["items"][1] == {
        "date": "2026-03-11", "orders": 0, "units": 0, "revenue": 0,
        "website": 0, "rozetka": 0, "prom": 0,
    }


def test_weekly_and_monthly_grouping(client, committed):
    a = committed.product("Grouping A")
    b = committed.product("Grouping B")
    committed.order(created="2026-03-05 09:00:00", items=[(a, 1, 10000, "Grouping A")])
    committed.order(created="2026-04-20 09:00:00", items=[(b, 1, 20000, "Grouping B")])

    weekly = client.get(f"{BASE}/sales-over-time", params={"group": "week"}).json()
    monthly = client.get(f"{BASE}/sales-over-time", params={"group": "month"}).json()
    assert weekly["group"] == "week"
    assert len(weekly["items"]) == 2
    assert monthly["group"] == "month"
    assert {p["date"][:7] for p in monthly["items"]} == {"2026-03", "2026-04"}


def test_invalid_grouping_is_rejected(client):
    resp = client.get(f"{BASE}/sales-over-time", params={"group": "quarter"})
    assert resp.status_code == 422
    assert "quarter" in resp.json()["detail"]



# ── top products ─────────────────────────────────────────────────────────────

def test_top_by_units_sorts_descending(client, committed):
    a = committed.product("Units A")
    b = committed.product("Units B")
    c = committed.product("Units C")
    committed.order(items=[(a, 1, 900000, "Units A")])   # 1 unit, huge price
    committed.order(items=[(b, 9, 1000, "Units B")])
    committed.order(items=[(c, 5, 1000, "Units C")])

    items = client.get(f"{BASE}/products/top-by-units").json()["items"]
    assert [i["product_name"] for i in items] == ["Units B", "Units C", "Units A"]
    assert [i["units"] for i in items] == [9, 5, 1]


def test_top_by_revenue_sorts_descending(client, committed):
    a = committed.product("Rev A")
    b = committed.product("Rev B")
    committed.order(items=[(a, 1, 1000, "Rev A")])
    committed.order(items=[(b, 1, 500000, "Rev B")])

    items = client.get(f"{BASE}/products/top-by-revenue").json()["items"]
    assert [i["product_name"] for i in items] == ["Rev B", "Rev A"]
    assert items[0]["revenue"] == 500000


def test_product_with_multiple_order_items_aggregates(client, committed):
    a = committed.product("Repeat A")
    b = committed.product("Repeat B")
    # Three separate orders each containing product A.
    committed.order(items=[(a, 1, 10000, "Repeat A")])
    committed.order(items=[(a, 2, 10000, "Repeat A")])
    committed.order(items=[(b, 1, 10000, "Repeat B")])

    rows = {r["product_id"]: r for r in
            client.get(f"{BASE}/products/top-by-units").json()["items"]}
    assert rows[a]["units"] == 3
    assert rows[a]["orders"] == 2            # distinct orders, not line count
    assert rows[a]["revenue"] == 30000


def test_product_sold_through_multiple_channels_splits_per_channel(client, committed):
    a = committed.product("Multi A")
    committed.order(channel="website", items=[(a, 1, 10000, "Multi A")])
    committed.order(channel="prom", items=[(a, 2, 10000, "Multi A")])
    committed.order(channel="rozetka", items=[(a, 3, 10000, "Multi A")])

    row = client.get(f"{BASE}/products").json()["items"][0]
    assert row["units"] == 6
    assert row["revenue"] == 60000
    assert (row["website_units"], row["prom_units"], row["rozetka_units"]) == (1, 2, 3)
    assert (row["website_revenue"], row["prom_revenue"], row["rozetka_revenue"]) == (
        10000, 20000, 30000)
    # The per-channel split must reconcile with the overall figures.
    assert row["website_units"] + row["prom_units"] + row["rozetka_units"] == row["units"]
    assert (row["website_revenue"] + row["prom_revenue"]
            + row["rozetka_revenue"]) == row["revenue"]


def test_top_products_exclude_unmapped_but_totals_keep_them(client, committed):
    a = committed.product("Mapped Product")
    committed.order(channel="prom", items=[(a, 1, 10000, "Mapped Product")])
    committed.order(channel="rozetka",
           items=[(None, 4, 25000, "Unmapped Item")])

    rows = client.get(f"{BASE}/products").json()["items"]
    assert len(rows) == 1
    assert rows[0]["product_name"] == "Mapped Product"
    assert rows[0]["units"] == 1

    # The unmapped money is still visible in the channel/global totals.
    summary = client.get(f"{BASE}/summary").json()
    assert summary["revenue"] == 10000 + 100000
    assert summary["channels"]["rozetka"]["revenue"] == 100000


def test_top_products_respect_limit(client, committed):
    for i in range(5):
        pid = committed.product(f"Limit {i}")
        committed.order(items=[(pid, 1, 1000 * (i + 1), f"Limit {i}")])

    data = client.get(f"{BASE}/products/top-by-units", params={"limit": 2}).json()
    assert len(data["items"]) == 2
    assert data["total"] == 5          # total is the full match count, not the page
    assert data["limit"] == 2


def test_top_products_limit_is_bounded(client):
    assert client.get(f"{BASE}/products/top-by-units",
                      params={"limit": 5000}).status_code == 422


def test_top_products_search_filters(client, committed):
    a = committed.product("Findable Gadget")
    b = committed.product("Other Thing")
    committed.order(items=[(a, 1, 10000, "Findable Gadget")])
    committed.order(items=[(b, 1, 10000, "Other Thing")])

    items = client.get(f"{BASE}/products/top-by-units",
                       params={"search": "Findable"}).json()["items"]
    assert len(items) == 1
    assert items[0]["product_name"] == "Findable Gadget"


def test_top_products_channel_filter(client, committed):
    a = committed.product("Chan Filter A")
    b = committed.product("Chan Filter B")
    committed.order(channel="website", items=[(a, 1, 10000, "Chan Filter A")])
    committed.order(channel="prom", items=[(b, 1, 90000, "Chan Filter B")])

    items = client.get(f"{BASE}/products/top-by-units",
                       params={"channel": "prom"}).json()["items"]
    assert [i["product_name"] for i in items] == ["Chan Filter B"]



# ── product table ────────────────────────────────────────────────────────────

def _seed_five(committed):
    """Five products whose unit order and revenue order both differ."""
    for i in range(5):
        pid = committed.product(f"Grid {i}")
        committed.order(items=[(pid, 1 + i, 1000, f"Grid {i}")])
    return True


def test_product_table_pagination(client, committed):
    _seed_five(committed)
    page1 = client.get(f"{BASE}/products", params={"page": 1, "page_size": 2}).json()
    page2 = client.get(f"{BASE}/products", params={"page": 2, "page_size": 2}).json()

    assert page1["total"] == 5
    assert page1["total_pages"] == 3
    assert len(page1["items"]) == 2
    assert len(page2["items"]) == 2
    # Pages must not overlap.
    assert {i["product_id"] for i in page1["items"]}.isdisjoint(
        {i["product_id"] for i in page2["items"]})


def test_product_table_sort_ascending_and_descending(client, committed):
    _seed_five(committed)
    desc = client.get(f"{BASE}/products",
                      params={"sort": "units", "order": "desc"}).json()["items"]
    asc = client.get(f"{BASE}/products",
                     params={"sort": "units", "order": "asc"}).json()["items"]
    assert [i["units"] for i in desc] == sorted([i["units"] for i in desc], reverse=True)
    assert [i["units"] for i in asc] == sorted([i["units"] for i in asc])
    assert [i["product_id"] for i in desc] == [i["product_id"] for i in asc][::-1]


def test_product_table_sort_by_revenue(client, committed):
    _seed_five(committed)
    items = client.get(f"{BASE}/products",
                       params={"sort": "revenue", "order": "desc"}).json()["items"]
    revenues = [i["revenue"] for i in items]
    assert revenues == sorted(revenues, reverse=True)


def test_product_table_sort_by_channel_columns(client, committed):
    a = committed.product("ChanSort A")
    b = committed.product("ChanSort B")
    committed.order(channel="prom", items=[(a, 7, 1000, "ChanSort A")])
    committed.order(channel="website", items=[(b, 2, 1000, "ChanSort B")])

    items = client.get(f"{BASE}/products",
                       params={"sort": "prom_units", "order": "desc"}).json()["items"]
    assert items[0]["product_name"] == "ChanSort A"
    assert items[0]["prom_units"] == 7
    assert items[1]["prom_units"] == 0


def test_product_table_secondary_order_is_deterministic(client, committed):
    """Equal sort values must fall back to product_id, never shuffle."""
    for name in ("Tie A", "Tie B", "Tie C"):
        pid = committed.product(name)
        committed.order(items=[(pid, 4, 1000, name)])   # identical units & revenue

    first = client.get(f"{BASE}/products",
                       params={"sort": "units", "order": "desc"}).json()["items"]
    second = client.get(f"{BASE}/products",
                        params={"sort": "units", "order": "desc"}).json()["items"]
    assert [i["product_id"] for i in first] == [i["product_id"] for i in second]
    # `order=desc` must also flip the product_id tiebreaker, not just the value.
    assert [i["product_id"] for i in first] == sorted(
        (i["product_id"] for i in first), reverse=True)


def test_product_table_search(client, committed):
    a = committed.product("Searchable Alpha")
    b = committed.product("Unrelated Beta")
    committed.order(items=[(a, 1, 10000, "Searchable Alpha")])
    committed.order(items=[(b, 1, 10000, "Unrelated Beta")])

    data = client.get(f"{BASE}/products", params={"search": "Alpha"}).json()
    assert data["total"] == 1
    assert data["items"][0]["product_name"] == "Searchable Alpha"


def test_product_table_rejects_unknown_sort(client):
    assert client.get(f"{BASE}/products", params={"sort": "price"}).status_code == 422


def test_product_table_defaults_to_revenue_desc(client, committed):
    _seed_five(committed)
    data = client.get(f"{BASE}/products").json()
    assert data["sort"] == "revenue"
    assert data["order"] == "desc"


def test_all_sortable_columns_are_whitelisted():
    for key in ("name", "orders", "units", "revenue",
                "website_revenue", "prom_units", "rozetka_revenue"):
        assert key in PRODUCT_SORT_COLUMNS



# ── acquisition ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("source,medium,gclid,expected", [
    ("", "", False, "Unknown"),
    (None, None, False, "Unknown"),
    ("google", "cpc", False, "Google Ads"),
    ("google", "cpc", True, "Google Ads"),      # a gclid wins regardless
    ("google", "organic", False, "Google Organic"),
    ("direct", "none", False, "Direct"),
    ("news.example", "referral", False, "Referral"),
    ("facebook", "social", False, "Social"),
    ("tiktok", "social", False, "Social"),
    ("partner", "affiliate", False, "Other"),
])
def test_classify_source(source, medium, gclid, expected):
    assert classify_source(source or "", medium or "", gclid) == expected


def test_acquisition_website_attribution(client, committed):
    pid = committed.product("Attr A")
    committed.order(first_source="google", first_medium="cpc",
           first_gclid="g-123", items=[(pid, 1, 10000, "Attr A")])

    data = client.get(f"{BASE}/acquisition").json()
    assert data["attribution"] == "first_touch"
    assert data["scope"] == "website_only"
    rows = {r["source"]: r for r in data["items"]}
    assert rows["Google Ads"]["orders"] == 1
    assert rows["Google Ads"]["revenue"] == 10000
    assert rows["Google Organic"]["orders"] == 0


def test_acquisition_null_attribution_is_unknown(client, committed):
    """A missing first_source is Unknown, NOT direct."""
    pid = committed.product("Attr Unknown")
    committed.order(items=[(pid, 1, 10000, "Attr Unknown")])

    rows = {r["source"]: r for r in client.get(f"{BASE}/acquisition").json()["items"]}
    assert rows["Unknown"]["orders"] == 1
    assert rows["Direct"]["orders"] == 0


def test_acquisition_organic_referral_social(client, committed):
    a = committed.product("Org")
    b = committed.product("Ref")
    c = committed.product("Soc")
    committed.order(first_source="google", first_medium="organic",
           items=[(a, 1, 1000, "Org")])
    committed.order(first_source="blog.example", first_medium="referral",
           items=[(b, 1, 2000, "Ref")])
    committed.order(first_source="facebook", first_medium="social",
           items=[(c, 1, 3000, "Soc")])

    rows = {r["source"]: r for r in client.get(f"{BASE}/acquisition").json()["items"]}
    assert rows["Google Organic"]["orders"] == 1
    assert rows["Referral"]["orders"] == 1
    assert rows["Social"]["orders"] == 1


def test_marketplace_orders_never_become_a_traffic_source(client, committed):
    """The single most important attribution guarantee."""
    a = committed.product("Mkt A")
    committed.order(channel="rozetka", first_source="google", first_medium="cpc",
           first_gclid="g-mkt", items=[(a, 1, 10000, "Mkt A")])
    committed.order(channel="prom", first_source="google", first_medium="cpc",
           first_gclid="g-mkt2", items=[(a, 1, 20000, "Mkt A")])

    data = client.get(f"{BASE}/acquisition").json()
    # Not attributed to ANY traffic bucket...
    for row in data["items"]:
        assert row["orders"] == 0
        assert row["revenue"] == 0
    # ...but reported under their own channel, so the money is not lost.
    market = {m["channel"]: m for m in data["marketplace"]}
    assert market["rozetka"]["revenue"] == 10000
    assert market["prom"]["revenue"] == 20000
    # No website order existed, so the traffic-source totals must be empty.
    assert data["total_orders"] == 0
    assert data["total_revenue"] == 0
    # The marketplace block only ever names marketplace channels.
    assert set(market) == {"prom", "rozetka"}


def test_acquisition_excludes_non_sale_orders(client, committed):
    a = committed.product("Attr Cancelled")
    committed.order(status="CANCELLED", first_source="google", first_medium="cpc",
           items=[(a, 5, 10000, "Attr Cancelled")])
    committed.order(status="PENDING", first_source="direct", first_medium="none",
           items=[(a, 5, 10000, "Attr Cancelled")])

    data = client.get(f"{BASE}/acquisition").json()
    assert all(row["orders"] == 0 for row in data["items"])


def test_acquisition_shares_sum_to_one(client, committed):
    a = committed.product("Share1")
    b = committed.product("Share2")
    committed.order(first_source="google", first_medium="cpc",
           items=[(a, 1, 75000, "Share1")])
    committed.order(first_source="direct", first_medium="none",
           items=[(b, 1, 25000, "Share2")])

    rows = {r["source"]: r for r in client.get(f"{BASE}/acquisition").json()["items"]}
    # One order each -> the ORDER split is even, while the REVENUE split is not.
    assert rows["Google Ads"]["orders_share"] == 0.5
    assert rows["Direct"]["orders_share"] == 0.5
    assert rows["Google Ads"]["revenue_share"] == 0.75
    assert rows["Direct"]["revenue_share"] == 0.25
    assert abs(sum(r["orders_share"] for r in rows.values()) - 1.0) < 1e-3
    assert abs(sum(r["revenue_share"] for r in rows.values()) - 1.0) < 1e-3


def test_acquisition_always_lists_every_bucket(client, committed):
    rows = client.get(f"{BASE}/acquisition").json()["items"]
    assert [r["source"] for r in rows] == list(ACQUISITION_SOURCES)



# ── security ─────────────────────────────────────────────────────────────────

ANALYTICS_ENDPOINTS = [
    f"{BASE}/summary",
    f"{BASE}/channels",
    f"{BASE}/sales-over-time",
    f"{BASE}/products",
    f"{BASE}/products/top-by-units",
    f"{BASE}/products/top-by-revenue",
    f"{BASE}/acquisition",
]


@pytest.mark.parametrize("endpoint", ANALYTICS_ENDPOINTS)
def test_unauthenticated_request_is_rejected(client, endpoint):
    """Auth is NOT weakened: no token -> 401, exactly like the rest of admin."""
    app.dependency_overrides.pop(require_admin, None)
    try:
        assert client.get(endpoint).status_code == 401
    finally:
        app.dependency_overrides[require_admin] = lambda: {
            "id": 1, "email": "admin@test.com", "role": "ADMIN",
        }


@pytest.mark.parametrize("endpoint", ANALYTICS_ENDPOINTS)
def test_every_endpoint_depends_on_require_admin(endpoint):
    """Guards against a future endpoint being added without the auth guard."""
    from app.api.admin import analytics as module

    relative = endpoint.replace("/api/v1/admin", "")
    for route in module.router.routes:
        if route.path == relative:
            names = {getattr(d.call, "__name__", "")
                     for d in route.dependant.dependencies}
            assert "require_admin" in names, f"{endpoint} is missing require_admin"
            return
    pytest.fail(f"{endpoint} is not registered")


def test_real_admin_guard_rejects_an_unknown_token():
    """The actual guard refuses an unresolvable token, override or not."""
    import asyncio

    from fastapi import HTTPException

    from app.api.admin.deps import require_admin as real_guard

    class _Request:
        headers = {"authorization": "Bearer not-a-real-token"}

    with pytest.raises(HTTPException) as exc:
        asyncio.run(real_guard(_Request()))
    assert exc.value.status_code in (401, 403)


def test_real_admin_guard_rejects_a_missing_header():
    import asyncio

    from fastapi import HTTPException

    from app.api.admin.deps import require_admin as real_guard

    class _Request:
        headers = {}

    with pytest.raises(HTTPException) as exc:
        asyncio.run(real_guard(_Request()))
    assert exc.value.status_code == 401


# ── shared service unit tests ────────────────────────────────────────────────

def test_sale_statuses_come_from_the_model_not_a_local_copy():
    """The analytics layer must not define its own notion of a sale."""
    from app.models.order import SALE_STATUSES as model_statuses
    from app.services.analytics import sale_statuses

    assert sale_statuses() == model_statuses
    assert sale_statuses() == ("PAID", "SHIPPED", "DELIVERED")


def test_channels_cover_all_three_order_sources():
    from app.models.order import OrderChannel
    from app.services.analytics import CHANNELS

    assert set(CHANNELS) == {m.value for m in OrderChannel}


# ══════════════════════════════════════════════════════════════════════════
# sales-over-time: per-channel series (the multi-line chart's data source)
#
# The chart needs one line per channel, so each point carries a SALE-ORDER
# count per channel. These count ORDERS only -- never items or revenue -- so a
# DELIVERED marketplace order with zero order_items still contributes 1.
# ══════════════════════════════════════════════════════════════════════════


def _series(client, **params):
    return client.get(f"{BASE}/sales-over-time", params=params or None).json()


def test_every_point_carries_all_three_channels_even_at_zero(client, db_cursor):
    """A channel with no sales reads 0, never a missing key.

    Without this the chart would have to guess, and a missing value would break
    the three stable lines.
    """
    with patch("app.api.admin.analytics.can_fill_gaps", return_value=True), \
         patch("app.api.admin.analytics._gap_rows",
               return_value=[datetime(2026, 9, 1), datetime(2026, 9, 2)]):
        data = _series(client, group="day")
    assert len(data["items"]) == 2
    for point in data["items"]:
        for key in ("website", "rozetka", "prom"):
            assert key in point, f"point is missing the {key} series"
            assert point[key] == 0


def test_website_sale_increments_the_website_series(client, committed):
    """A website sale must land on the website line."""
    pid = committed.product("Chart Website")
    committed.order(channel="website", status="DELIVERED",
                    created="2026-09-09 12:00:00",
                    items=[(pid, 2, 250, "Chart Website")])
    point = _series(client, group="month",
                    **{"from": "2026-09-01", "to": "2026-09-30"})["items"][0]
    assert point["website"] == 1
    assert point["rozetka"] == 0 and point["prom"] == 0
    assert point["orders"] == 1


def test_rozetka_delivered_order_counts_even_with_zero_items(client, committed):
    """The real-world case: Rozetka sales have no order_items at all.

    The chart counts ORDERS, not items, so this line is non-zero even though
    units and revenue are zero.
    """
    committed.order(channel="rozetka", status="DELIVERED",
                    created="2026-09-10 12:00:00", items=[])
    point = _series(client, group="month",
                    **{"from": "2026-09-01", "to": "2026-09-30"})["items"][0]
    assert point["rozetka"] == 1, "a DELIVERED Rozetka order must count as one sale"
    assert point["orders"] == 1
    assert point["units"] == 0 and point["revenue"] == 0
    assert point["website"] == 0 and point["prom"] == 0


def test_prom_sale_increments_the_prom_series(client, committed):
    pid = committed.product("Chart Prom")
    committed.order(channel="prom", status="PAID",
                    created="2026-09-11 12:00:00",
                    items=[(pid, 1, 500, "Chart Prom")])
    point = _series(client, group="month",
                    **{"from": "2026-09-01", "to": "2026-09-30"})["items"][0]
    assert point["prom"] == 1
    assert point["rozetka"] == 0 and point["website"] == 0


def test_adding_items_does_not_inflate_the_order_count(client, committed):
    """Items must not be what the chart counts."""
    pid = committed.product("Chart WithItems")
    committed.order(channel="rozetka", status="DELIVERED",
                    created="2026-09-15 12:00:00",
                    items=[(pid, 5, 100, "Chart WithItems")])
    point = _series(client, group="month",
                    **{"from": "2026-09-01", "to": "2026-09-30"})["items"][0]
    assert point["rozetka"] == 1
    assert point["units"] == 5 and point["revenue"] == 500, "items feed units/revenue only"


def test_cancelled_and_processing_never_increment_any_series(client, committed):
    pid = committed.product("Chart NonSale")
    for status in ("CANCELLED", "PROCESSING", "PENDING"):
        committed.order(channel="rozetka", status=status,
                        created="2026-09-12 12:00:00",
                        items=[(pid, 1, 100, "NS")])
    items = _series(client, group="month",
                    **{"from": "2026-09-01", "to": "2026-09-30"})["items"]
    assert sum(p["rozetka"] for p in items) == 0, \
        "cancelled/processing/pending must not count as sales"
    assert sum(p["orders"] for p in items) == 0


def test_channel_series_sum_to_the_aggregate_order_count(client, committed):
    """`orders` must remain the total of the three channel series."""
    a = committed.product("Sum A")
    b = committed.product("Sum B")
    c2 = committed.product("Sum C")
    committed.order(channel="website", status="DELIVERED",
                    created="2026-09-13 10:00:00", items=[(a, 1, 100, "A")])
    committed.order(channel="rozetka", status="PAID",
                    created="2026-09-13 11:00:00", items=[(b, 2, 100, "B")])
    committed.order(channel="prom", status="SHIPPED",
                    created="2026-09-13 12:00:00", items=[(c2, 1, 100, "C")])
    point = _series(client, group="month",
                    **{"from": "2026-09-01", "to": "2026-09-30"})["items"][0]
    assert point["website"] == 1 and point["rozetka"] == 1 and point["prom"] == 1
    assert point["orders"] == point["website"] + point["rozetka"] + point["prom"] == 3


def test_channel_filter_still_narrows_the_series(client, committed):
    """The existing channel selector must keep working on this endpoint."""
    pid = committed.product("Filtered")
    committed.order(channel="rozetka", status="DELIVERED",
                    created="2026-09-14 10:00:00", items=[(pid, 1, 100, "F")])
    committed.order(channel="website", status="DELIVERED",
                    created="2026-09-14 11:00:00", items=[(pid, 1, 100, "F")])
    point = _series(client, group="month", channel="rozetka",
                    **{"from": "2026-09-01", "to": "2026-09-30"})["items"][0]
    assert point["rozetka"] == 1
    assert point["website"] == 0, "the channel filter must still exclude others"


def test_date_filtering_still_applies_to_the_series(client, committed):
    """The period selector must still narrow the buckets."""
    pid = committed.product("Dated")
    committed.order(channel="rozetka", status="DELIVERED",
                    created="2026-05-05 10:00:00", items=[(pid, 1, 100, "D")])
    in_range = _series(client, group="month",
                       **{"from": "2026-05-01", "to": "2026-05-31"})["items"]
    assert sum(p["rozetka"] for p in in_range) == 1
    out_range = _series(client, group="month",
                        **{"from": "2026-06-01", "to": "2026-06-30"})["items"]
    assert sum(p["rozetka"] for p in out_range) == 0
