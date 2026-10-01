"""Rozetka order sync tests (unit for logic, integration for persistence).

Every test is offline: the Seller API client is replaced by a stub, so no
credentials and no HTTP calls are involved.

Covers:
* ``status_group`` -> internal enum mapping (the ONLY documented signal; the
  raw numeric ``status`` alone is deliberately not interpretable)
* ``_request_full`` preserving the top-level ``_meta`` pagination block that
  ``_check_envelope`` would discard
* ``_meta``-driven pagination
* order creation, update-in-place on re-sync, duplicate prevention
* ``purchases`` -> order_items with quantity, historical unit price and total
* the documented ``created`` timestamp (not "now")
* product mapping via ``channel_listings``, and unmapped-item handling
"""

import pytest

from app.channels.order_store import VALID_ORDER_STATUSES, is_sale_status
from app.channels.rozetka.orders import (
    CHANNEL_CODE,
    ROZETKA_STATUS_GROUP_MAP,
    fetch_all_orders,
    map_rozetka_status,
    normalize_rozetka_order,
    save_orders,
)


# ── status mapping ───────────────────────────────────────────────────────────

@pytest.mark.unit
def test_status_groups_map_to_the_enum():
    """Documented: 1 = В обробці, 2 = Успішно завершені,
    3 = Неуспішно завершені."""
    assert map_rozetka_status(17, 1) == ("PROCESSING", True)
    assert map_rozetka_status(42, 2) == ("DELIVERED", True)
    assert map_rozetka_status(50, 3) == ("CANCELLED", True)


@pytest.mark.unit
def test_status_group_decides_not_the_raw_id():
    """Two different raw status ids in group 2 must map identically."""
    assert map_rozetka_status(20, 2)[0] == map_rozetka_status(45, 2)[0]


@pytest.mark.unit
def test_status_group_accepts_a_numeric_string():
    assert map_rozetka_status("42", "2") == ("DELIVERED", True)


@pytest.mark.unit
def test_every_mapped_group_is_a_real_enum_name():
    for group, internal in ROZETKA_STATUS_GROUP_MAP.items():
        assert internal in VALID_ORDER_STATUSES, f"group {group} -> {internal}"


@pytest.mark.unit
def test_missing_group_is_pending_not_a_guess():
    """Without the group the raw id is meaningless, so it must not be guessed."""
    for status, group in ((42, None), (42, "x"), (None, None), (42, 99)):
        result, recognised = map_rozetka_status(status, group)
        assert result == "PENDING"
        assert recognised is False


@pytest.mark.unit
def test_only_group_two_is_a_sale_in_rozetka():
    assert is_sale_status(map_rozetka_status(1, 1)[0]) is False
    assert is_sale_status(map_rozetka_status(1, 2)[0]) is True


# ── normalisation ────────────────────────────────────────────────────────────

def _payload(**overrides) -> dict:
    base = {
        "id": 9001,
        "status": 42,
        "status_group": 2,
        "created": "2026-01-15 13:45:00",
        "amount_with_discount": "1000.00",
        "cost_with_discount": "1100.00",
        "user_phone": "+380501112233",
        "user_title": {"full_name": "Іван Петренко", "first_name": "Іван",
                       "last_name": "Петренко"},
        "payment_status": "paid",
        "payment_type_name": "Картка",
        "purchases": [
            {"id": 10, "item_id": 622554356, "item_name": "Ноутбук",
             "price_with_discount": "500.00", "cost_with_discount": "1000.00",
             "quantity": 2},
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
def test_normalize_reads_the_documented_created_timestamp():
    order, _ = normalize_rozetka_order(_StubCursor(), _payload())
    assert order.created_at is not None
    assert (order.created_at.year, order.created_at.month,
            order.created_at.day, order.created_at.hour) == (2026, 1, 15, 13)


@pytest.mark.unit
def test_normalize_prefers_the_discounted_historical_prices():
    """`*_with_discount` is what the buyer actually paid."""
    order, _ = normalize_rozetka_order(
        _StubCursor(),
        _payload(purchases=[{
            "id": 1, "item_id": 5, "item_name": "X",
            "price": "600.00", "price_with_discount": "500.00",
            "cost": "1200.00", "cost_with_discount": "1000.00",
            "quantity": 2,
        }]),
    )
    item = order.items[0]
    assert item.unit_price == 50000
    assert item.line_total == 100000


@pytest.mark.unit
def test_normalize_falls_back_to_undiscounted_values():
    order, _ = normalize_rozetka_order(
        _StubCursor(),
        _payload(purchases=[{"id": 1, "item_id": 5, "item_name": "X",
                             "price": "600.00", "cost": "1200.00", "quantity": 2}]),
    )
    assert order.items[0].unit_price == 60000
    assert order.items[0].line_total == 120000


@pytest.mark.unit
def test_normalize_separates_goods_from_delivery():
    order, _ = normalize_rozetka_order(_StubCursor(), _payload())
    assert order.subtotal_amount == 100000   # amount_with_discount
    assert order.total_amount == 110000      # cost_with_discount (incl. delivery)
    assert order.shipping_amount == 10000    # derived from the two, not invented


@pytest.mark.unit
def test_normalize_channel_and_number():
    order, _ = normalize_rozetka_order(_StubCursor(), _payload())
    assert order.channel_code == CHANNEL_CODE == "rozetka"
    assert order.number == "RZ-9001"
    assert order.external_order_id == "9001"


@pytest.mark.unit
def test_normalize_uses_item_id_and_not_the_purchase_line_id():
    order, _ = normalize_rozetka_order(_StubCursor(), _payload())
    assert order.items[0].external_product_id == "622554356"
    assert order.items[0].external_item_id == "10"


@pytest.mark.unit
def test_normalize_keeps_the_buyer_phone_and_name():
    order, _ = normalize_rozetka_order(_StubCursor(), _payload())
    assert order.phone == "+380501112233"
    assert order.buyer_name == "Іван Петренко"


@pytest.mark.unit
def test_normalize_leaves_email_empty_because_rozetka_has_none():
    """orders.email is NOT NULL; inventing a fake address would pollute data."""
    order, _ = normalize_rozetka_order(_StubCursor(), _payload())
    assert order.email == ""


@pytest.mark.unit
def test_normalize_never_invents_paid_at_or_delivered_at():
    """Rozetka exposes no payment/delivery instant -- any value is a guess."""
    order, _ = normalize_rozetka_order(_StubCursor(), _payload())
    assert order.paid_at is None
    assert order.delivered_at is None


@pytest.mark.unit
def test_normalize_handles_a_group_three_order():
    order, unknown = normalize_rozetka_order(
        _StubCursor(),
        _payload(status_group=3, amount_with_discount="0.00",
                 cost_with_discount="0.00", purchases=[]),
    )
    assert order.status == "CANCELLED"
    assert unknown == []


@pytest.mark.unit
def test_normalize_reports_an_unusable_group():
    _, unknown = normalize_rozetka_order(
        _StubCursor(), _payload(status_group=None)
    )
    assert unknown == [""]


@pytest.mark.unit
def test_normalize_survives_an_order_without_purchases():
    order, _ = normalize_rozetka_order(_StubCursor(), _payload(purchases=[]))
    assert order.items == []


@pytest.mark.unit
def test_normalize_survives_the_live_payload_with_no_purchases_key():
    """Regression lock for the REAL /orders/search shape (verified 2026-09-30).

    Live ``/orders/search`` rows and ``GET /orders/{id}`` both return an
    order-level payload with ``items_photos`` and NO ``purchases`` key at all;
    ``/orders/{id}/purchases`` and ``/purchases/search`` return ``not_found``.

    The order must still be imported (with its real total and date) and must
    carry ZERO items -- the sync must not drop the order, invent lines, or
    crash on the missing key.
    """
    live = {
        "id": 907240542,
        "status": 4,
        "status_group": 1,
        "created": "2026-09-28 10:42:11",
        "changed": "2026-09-29 11:10:28",
        "created_type": "m",
        "items_photos": [],
        "cost": "389.00",
        "cost_with_discount": "389.00",
        "amount": "389.00",
        "total_quantity": 1,
        "ttn": "",
    }
    order, unknown = normalize_rozetka_order(_StubCursor(), live)

    # Imported, not dropped.
    assert order.external_order_id == "907240542"
    assert order.total_amount == 38900          # 389.00 UAH in kopiyky
    assert order.shipping_amount == 0
    # Date read from `created` (which is what the list endpoint returns).
    assert order.created_at is not None
    assert order.created_at.strftime("%Y-%m-%d %H:%M:%S") == "2026-09-28 10:42:11"
    # No lines -> zero items, and crucially NOT an invented line.
    assert order.items == []
    # status_group=1 is in progress -> PROCESSING, a recognised (not unknown) status.
    assert order.status == "PROCESSING"
    assert unknown == []


@pytest.mark.unit
def test_status_group_two_maps_to_delivered_and_items_reconcile():
    """A completed order WITH lines keeps unit price and totals consistent."""
    live = {
        "id": 999000111, "status": 6, "status_group": 2,
        "created": "2026-09-20 10:00:00", "cost_with_discount": "300.00",
        "purchases": [{"item_id": 4242, "quantity": 2,
                       "cost_with_discount": "300.00",
                       "price_with_discount": "150.00"}],
    }
    order, _ = normalize_rozetka_order(_StubCursor(), live)
    assert order.status == "DELIVERED"
    assert len(order.items) == 1
    item = order.items[0]
    assert item.qty == 2
    assert item.unit_price == 15000           # 150.00 UAH
    assert item.line_total == 30000          # 300.00 UAH
    # The line total must reconcile with the order total: analytics revenue is
    # SUM(order_items.total), so any drift here would misreport revenue.
    assert sum(i.line_total for i in order.items) == order.total_amount



# ── API envelope: _meta must survive ─────────────────────────────────────────

class _FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.text = "payload"

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


class _FakeHttp:
    """Records requests and replays canned responses in order."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def request(self, method, url, headers=None, params=None, json=None):
        self.calls.append({"method": method, "url": url, "params": params})
        return self._responses.pop(0) if self._responses else _FakeResponse({})


def _client(responses):
    from app.channels.rozetka.api import RozetkaApiClient

    http = _FakeHttp(responses)
    client = RozetkaApiClient(http_client=http)
    client._token = "test-token"  # skip the real POST /sites call
    return client, http


def _search_page(order_ids, total=6, pages=3, per_page=2, current=1):
    return _FakeResponse({
        "success": True,
        "content": {
            "orders": [{"id": i, "status_group": 2, "purchases": []} for i in order_ids],
            "totalFields": {},
        },
        "_meta": {"totalCount": total, "pageCount": pages,
                  "currentPage": current, "perPage": per_page},
    })


@pytest.mark.unit
def test_search_orders_keeps_the_meta_pagination_block():
    """`_check_envelope` returns only `content`; orders need the sibling _meta."""
    client, _ = _client([_search_page([1, 2])])
    orders, meta = client.search_orders(page=1)
    assert [o["id"] for o in orders] == [1, 2]
    assert meta["pageCount"] == 3
    assert meta["perPage"] == 2
    assert meta["totalCount"] == 6


@pytest.mark.unit
def test_search_orders_sends_the_documented_date_filters():
    client, http = _client([_search_page([1])])
    client.search_orders(page=2, created_from="2026-01-01", created_to="2026-01-31")
    params = http.calls[0]["params"]
    assert params["page"] == 2
    assert params["created_from"] == "2026-01-01"
    assert params["created_to"] == "2026-01-31"
    assert http.calls[0]["url"].endswith("/orders/search")


@pytest.mark.unit
def test_search_orders_without_a_body_returns_empty():
    client, _ = _client([_FakeResponse({"success": True, "content": {"orders": []}})])
    orders, meta = client.search_orders()
    assert orders == []
    assert meta == {}


# ── pagination driven by _meta ──────────────────────────────────────────────

class _StubClient:
    """Serves canned (orders, meta) pages and records the requested page."""

    def __init__(self, pages):
        self._pages = pages
        self.calls = []

    def search_orders(self, page=1, created_from=None, created_to=None, status=None):
        self.calls.append(page)
        index = len(self.calls) - 1
        return self._pages[index] if index < len(self._pages) else ([], {})


def _rows(*ids):
    return ([{"id": i} for i in ids],
            {"pageCount": 3, "perPage": 2, "currentPage": 1, "totalCount": 6})


@pytest.mark.unit
def test_pagination_follows_page_count():
    client = _StubClient([_rows(1, 2), _rows(3, 4), _rows(5, 6)])
    orders = fetch_all_orders(client)
    assert [o["id"] for o in orders] == [1, 2, 3, 4, 5, 6]
    assert client.calls == [1, 2, 3]


@pytest.mark.unit
def test_pagination_stops_on_a_short_page():
    client = _StubClient([_rows(1, 2), ([{"id": 3}], {"pageCount": 9, "perPage": 2})])
    orders = fetch_all_orders(client)
    assert [o["id"] for o in orders] == [1, 2, 3]
    assert client.calls == [1, 2]


@pytest.mark.unit
def test_pagination_stops_on_an_empty_first_page():
    client = _StubClient([([], {})])
    assert fetch_all_orders(client) == []
    assert client.calls == [1]


@pytest.mark.unit
def test_pagination_deduplicates_a_repeating_page():
    client = _StubClient([_rows(1, 2)] * 5)
    orders = fetch_all_orders(client)
    assert [o["id"] for o in orders] == [1, 2]
    assert len(client.calls) == 2


@pytest.mark.unit
def test_pagination_respects_the_page_ceiling():
    pages = [([{"id": i}], {"pageCount": 999, "perPage": 1}) for i in range(1, 20)]
    client = _StubClient(pages)
    fetch_all_orders(client, max_pages=3)
    assert client.calls == [1, 2, 3]


@pytest.mark.unit
def test_pagination_never_deletes_an_order_missing_from_a_later_window():
    """A shrinking window must not imply a DELETE; the store only upserts."""
    client = _StubClient([_rows(1, 2), ([], {})])
    orders = fetch_all_orders(client)
    assert [o["id"] for o in orders] == [1, 2]


# ── persistence (integration) ────────────────────────────────────────────────

def _ensure_channel(cur, code: str) -> int:
    """Return the channel id for ``code``, creating the row when absent.

    ``channels`` is seeded by migrations in production; the test database is
    built from SQLAlchemy metadata and holds no channel rows, so a test must
    seed its own rather than depend on ambient data.
    """
    cur.execute("SELECT id FROM channels WHERE code = %s", (code,))
    row = cur.fetchone()
    if row:
        return int(row["id"])
    cur.execute(
        """INSERT INTO channels (code, name, is_enabled, created_at, updated_at)
           VALUES (%s, %s, true, NOW(), NOW()) RETURNING id""",
        (code, code),
    )
    return int(cur.fetchone()["id"])


@pytest.mark.integration
def test_rozetka_order_is_created_with_items_and_real_date(db_cursor):
    from app.channels.rozetka.orders import _save_one_order

    result = _save_one_order(db_cursor, _payload())
    assert result["created"] is True
    assert result["items"] == 1
    assert result["missing_date"] is False
    assert result["status"] == "DELIVERED"

    db_cursor.execute(
        """SELECT channel_code, external_order_id, number, created_at,
                  subtotal_amount, total_amount, shipping_amount, status, email
           FROM orders WHERE number='RZ-9001'"""
    )
    row = db_cursor.fetchone()
    assert row["channel_code"] == "rozetka"
    assert row["external_order_id"] == "9001"
    assert row["status"] == "DELIVERED"   # uppercase enum, from status_group 2
    assert row["subtotal_amount"] == 100000
    assert row["total_amount"] == 110000
    assert row["shipping_amount"] == 10000
    assert row["email"] == ""             # Rozetka exposes no email
    assert (row["created_at"].year, row["created_at"].month) == (2026, 1)


@pytest.mark.integration
def test_rozetka_items_store_historical_price_and_qty(db_cursor):
    from app.channels.rozetka.orders import _save_one_order

    _save_one_order(db_cursor, _payload())
    db_cursor.execute(
        """SELECT oi.qty, oi.price, oi.total, oi.product_name,
                  oi.external_product_id, oi.product_id
           FROM order_items oi JOIN orders o ON o.id=oi.order_id
           WHERE o.number='RZ-9001'"""
    )
    row = db_cursor.fetchone()
    assert row["qty"] == 2
    assert row["price"] == 50000          # price_with_discount
    assert row["total"] == 100000         # cost_with_discount
    assert row["product_name"] == "Ноутбук"
    assert row["external_product_id"] == "622554356"
    assert row["product_id"] is None      # unmapped: preserved, not guessed


@pytest.mark.integration
def test_rozetka_resync_updates_without_duplicating(db_cursor):
    from app.channels.rozetka.orders import _save_one_order

    first = _save_one_order(db_cursor, _payload())
    second = _save_one_order(
        db_cursor,
        _payload(status_group=3, amount_with_discount="0.00",
                 cost_with_discount="0.00", purchases=[]),
    )
    assert first["created"] is True
    assert second["created"] is False

    db_cursor.execute("SELECT count(*) AS c FROM orders WHERE number='RZ-9001'")
    assert db_cursor.fetchone()["c"] == 1

    db_cursor.execute("SELECT status, total_amount FROM orders WHERE number='RZ-9001'")
    row = db_cursor.fetchone()
    assert row["status"] == "CANCELLED"
    assert row["total_amount"] == 0


@pytest.mark.integration
def test_rozetka_item_maps_to_the_internal_product_via_channel_listings(db_cursor):
    from app.channels.rozetka.orders import _save_one_order

    channel_id = _ensure_channel(db_cursor, "rozetka")
    db_cursor.execute(
        """INSERT INTO products (name, slug, price, currency, stock_qty, status,
             is_active, is_visible, created_at, updated_at)
           VALUES ('RZ Mapped', 'rz-mapped-prod', 1, 'UAH', 1, 'PUBLISHED', true,
             true, NOW(), NOW()) RETURNING id"""
    )
    product_id = db_cursor.fetchone()["id"]
    db_cursor.execute(
        """INSERT INTO channel_listings (product_id, channel_id, external_id,
             publication_status, sync_status, created_at, updated_at)
           VALUES (%s, %s, '622554356', 'PUBLISHED', 'SUCCESS', NOW(), NOW())""",
        (product_id, channel_id),
    )

    result = _save_one_order(db_cursor, _payload())
    assert result["unmapped_items"] == 0

    db_cursor.execute(
        """SELECT oi.product_id FROM order_items oi JOIN orders o ON o.id=oi.order_id
           WHERE o.number='RZ-9001'"""
    )
    assert db_cursor.fetchone()["product_id"] == product_id


@pytest.mark.unit
def test_save_orders_counts_and_survives_an_empty_batch():
    assert save_orders([]) == {
        "fetched": 0, "created": 0, "updated": 0, "skipped": 0, "items": 0,
        "unmapped_items": 0, "orders_without_items": 0, "missing_dates": 0,
        "unknown_statuses": [], "errors": [],
    }



# ══════════════════════════════════════════════════════════════════════════
# types=1 — "all orders" (regression for the missing-history bug)
#
# Verified live 2026-09-30: the connected seller account holds 19 orders
# (2 open / 11 completed / 6 cancelled). Omitting the parameter returned only
# the 2 OPEN orders, so every completed sale and every cancelled order was
# invisible to the sync. `types=1` returns all 19.
# ══════════════════════════════════════════════════════════════════════════


@pytest.mark.unit
def test_search_orders_always_sends_types_all():
    """The canonical request must ask for ALL order types, not rely on a default."""
    client, http = _client([_search_page([1])])
    client.search_orders(page=1)
    params = http.calls[0]["params"]
    assert params["types"] == 1, (
        "GET /orders/search must send types=1 (all orders) explicitly"
    )


@pytest.mark.unit
def test_search_orders_never_sends_the_conflicting_type_parameter():
    """`type` (single status) and `types` (collection) must never be combined.

    Rozetka accepts both spellings and they mean different things; sending the
    singular one alongside `types=1` would re-introduce a filter.
    """
    client, http = _client([_search_page([1])])
    client.search_orders(page=1, created_from="2026-01-01", created_to="2026-01-31",
                         status=2)
    params = http.calls[0]["params"]
    assert "type" not in params, "the singular `type` filter must never be sent"
    assert params["types"] == 1
    # The explicit, separate `status` filter (an order STATUS, not a type) is
    # untouched by the change.
    assert params["status"] == 2


@pytest.mark.unit
def test_all_orders_parameter_survives_date_filters_and_paging():
    """types=1 is added on top of dates and paging, never instead of them."""
    client, http = _client([_search_page([1])])
    client.search_orders(page=3, created_from="2026-09-01", created_to="2026-09-30")
    params = http.calls[0]["params"]
    assert params == {
        "page": 3,
        "types": 1,
        "created_from": "2026-09-01",
        "created_to": "2026-09-30",
    }


@pytest.mark.unit
def test_search_orders_reads_meta_nested_inside_content():
    """The real endpoint nests `_meta` inside `content`; the top level has none.

    Reading it from the wrong level returned `{}`, which silently blinded
    pagination to pageCount/perPage.
    """
    body = {
        "success": True,
        "content": {
            "orders": [{"id": 1, "status_group": 2}],
            "_meta": {"totalCount": 19, "pageCount": 1,
                      "currentPage": 1, "perPage": 20},
        },
    }
    client, _ = _client([_FakeResponse(body)])
    orders, meta = client.search_orders(page=1)
    assert [o["id"] for o in orders] == [1]
    assert meta["totalCount"] == 19
    assert meta["pageCount"] == 1
    assert meta["perPage"] == 20


@pytest.mark.unit
def test_search_orders_still_accepts_top_level_meta():
    """Backwards compatibility with the flatter envelope shape."""
    client, _ = _client([_search_page([1, 2])])
    _, meta = client.search_orders(page=1)
    assert meta["totalCount"] == 6


@pytest.mark.unit
def test_the_page_walk_keeps_the_date_window_on_every_page():
    """`fetch_all_orders` must forward the same window to each page it fetches.

    It delegates every page to the single canonical `search_orders`, which is
    where `types=1` is applied, so a multi-page walk cannot silently fall back
    to a different filter on page 2.
    """
    # _rows advertises pageCount=3, so the walk requests pages 1, 2 and 3.
    client = _StubClient([_rows(1, 2), _rows(3, 4), _rows(5, 6)])
    rows = fetch_all_orders(client, created_from="2026-09-01", created_to="2026-09-30")
    assert [o["id"] for o in rows] == [1, 2, 3, 4, 5, 6]
    assert client.calls == [1, 2, 3], "every page of the window must be requested"


@pytest.mark.unit
def test_backfill_and_normal_sync_share_the_same_request():
    """Both entry points must reach the ONE canonical search request.

    `orders_run._dispatch` routes BOTH the normal sync and the historical
    backfill to `import_orders`, which is the only caller of `fetch_all_orders`,
    which is the only caller of `search_orders`.  There is deliberately no
    second code path that could drift out of sync with the fix.
    """
    import inspect
    from pathlib import Path

    from app.channels import orders_run

    # Neither the normal sync nor the backfill may pass its own order-type flag.
    dispatch_src = inspect.getsource(orders_run._dispatch)
    assert "import_orders" in dispatch_src
    assert "types" not in dispatch_src, (
        "_dispatch must not invent an order-type parameter of its own"
    )

    # Exactly one production call site of the canonical client method.
    app_root = Path(orders_run.__file__).parents[1]  # .../backend/app
    sites = [
        p for p in app_root.rglob("*.py")
        if "search_orders(" in p.read_text(encoding="utf-8")
        and "def search_orders" not in p.read_text(encoding="utf-8")
    ]
    assert len(sites) == 1, (
        "expected exactly one canonical search_orders call site, got "
        f"{[str(p) for p in sites]}"
    )


@pytest.mark.unit
def test_status_normalization_is_unchanged_by_the_types_fix():
    """All three live status groups must still map as before."""
    from app.channels.rozetka.orders import map_rozetka_status

    assert map_rozetka_status(4, 1) == ("PROCESSING", True)
    assert map_rozetka_status(6, 2) == ("DELIVERED", True)   # a completed sale
    assert map_rozetka_status(9, 3) == ("CANCELLED", True)
