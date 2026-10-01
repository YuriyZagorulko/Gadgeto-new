"""Tests for the channel-neutral marketplace order store (unit + integration).

Covers the pieces every marketplace sync depends on:
* money parsing -> kopiyky (never a silent 0, never a lost cent)
* timestamp parsing -> naive UTC, for the shapes Rozetka/Prom actually send
* status semantics: which internal statuses count as a sale
* order upsert idempotency on (channel_code, external_order_id)
* website orders are NEVER touched by a marketplace upsert
* order-item reconciliation, including the "empty payload preserves lines" rule
* product mapping through channel_listings, and honest unmapped reporting
"""

import pytest

from app.channels.order_store import (
    NON_SALE_STATUSES,
    SALE_STATUSES,
    NormalizedItem,
    NormalizedOrder,
    is_non_sale_status,
    is_sale_status,
    reconcile_order_items,
    resolve_product_ids,
    to_kopiyky,
    to_naive_datetime,
    upsert_order,
    validate_status,
)

from datetime import datetime


def _ensure_channel(cur, code: str) -> int:
    """Return the channel id for ``code``, creating the row when absent.

    ``channels`` is seeded by migrations in production but the test database is
    built from SQLAlchemy metadata, which creates the table empty.  Tests that
    exercise channel-scoped mapping must therefore seed their own row instead of
    depending on whatever ambient data the database happens to hold.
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


# ── money ────────────────────────────────────────────────────────────────────

@pytest.mark.unit
def test_money_decimal_string_becomes_kopiyky():
    assert to_kopiyky("1234.50") == 123450
    assert to_kopiyky("0.01") == 1
    assert to_kopiyky("100") == 10000


@pytest.mark.unit
def test_money_ukrainian_decimal_comma_and_space():
    assert to_kopiyky("1 234,56") == 123456
    assert to_kopiyky("1234,56") == 123456


@pytest.mark.unit
def test_money_float_does_not_lose_a_cent():
    """0.1 is not exactly representable; a float multiply would drift."""
    assert to_kopiyky(0.1) == 10
    assert to_kopiyky(1.005) == 101  # HALF UP, not banker's rounding


@pytest.mark.unit
def test_money_int_is_major_units():
    assert to_kopiyky(12) == 1200


@pytest.mark.unit
def test_money_missing_or_garbage_is_none_not_zero():
    """A free order must be an explicit decision, never a parse accident."""
    for value in (None, "", "   ", "abc", True, False):
        assert to_kopiyky(value) is None


# ── timestamps ───────────────────────────────────────────────────────────────

@pytest.mark.unit
def test_timestamp_rozetka_documented_format():
    """Rozetka order.created is documented as "YYYY-MM-DD H:i:s"."""
    assert to_naive_datetime("2024-01-15 13:45:00") == datetime(2024, 1, 15, 13, 45)


@pytest.mark.unit
def test_timestamp_aware_value_is_converted_to_utc():
    dt = to_naive_datetime("2024-01-15T13:45:00+02:00")
    assert dt == datetime(2024, 1, 15, 11, 45)
    assert dt.tzinfo is None


@pytest.mark.unit
def test_timestamp_z_suffix_and_date_only():
    assert to_naive_datetime("2024-01-15T13:45:00Z") == datetime(2024, 1, 15, 13, 45)
    assert to_naive_datetime("2024-01-15") == datetime(2024, 1, 15, 0, 0)


@pytest.mark.unit
def test_timestamp_garbage_is_none():
    for value in (None, "", "not-a-date", True):
        assert to_naive_datetime(value) is None


# ── status semantics ─────────────────────────────────────────────────────────

@pytest.mark.unit
def test_sale_statuses_match_the_preexisting_dashboard_convention():
    """Revenue has always meant PAID/SHIPPED/DELIVERED; do not drift."""
    assert SALE_STATUSES == ("PAID", "SHIPPED", "DELIVERED")


@pytest.mark.unit
def test_pending_is_never_a_sale():
    assert is_sale_status("PENDING") is False
    assert is_sale_status("PROCESSING") is False


@pytest.mark.unit
def test_cancelled_and_refunded_are_not_sales():
    for status in NON_SALE_STATUSES:
        assert is_sale_status(status) is False
    assert is_non_sale_status("CANCELLED") is True
    assert is_non_sale_status("REFUNDED") is True


@pytest.mark.unit
def test_validate_status_uppercases_and_rejects_unknown():
    assert validate_status("paid") == "PAID"
    with pytest.raises(ValueError):
        validate_status("RETURNED")


# ── persistence (integration) ────────────────────────────────────────────────

def _order(**overrides) -> NormalizedOrder:
    base = dict(
        channel_code="prom",
        external_order_id="900001",
        number="PROM-900001",
        status="PAID",
        total_amount=500000,
        subtotal_amount=500000,
        shipping_amount=0,
        buyer_name="Тест Покупець",
        email="t@example.com",
        phone="+380000000000",
        created_at=datetime(2026, 1, 15, 10, 0),
        items=[
            # product_id is None on purpose: the fixture must not depend on a
            # product row existing. Tests that need a real mapping create the
            # product themselves.
            NormalizedItem(
                external_product_id="42", product_id=None, name="Item",
                qty=2, unit_price=250000, line_total=500000,
            )
        ],
    )
    base.update(overrides)
    return NormalizedOrder(**base)


@pytest.mark.integration
def test_first_sync_creates_order_and_items(db_cursor):
    order_id, created = upsert_order(db_cursor, _order())
    assert created is True
    stats = reconcile_order_items(db_cursor, order_id, _order().items)
    # The fixture line has no resolved product, so it is honestly counted as
    # unmapped rather than silently dropped.
    assert stats == {"inserted": 1, "unmapped": 1, "items_preserved": False}

    db_cursor.execute(
        "SELECT channel_code, external_order_id, status FROM orders WHERE id=%s", (order_id,)
    )
    row = db_cursor.fetchone()
    assert row["channel_code"] == "prom"
    assert row["external_order_id"] == "900001"
    assert row["status"] == "PAID"


@pytest.mark.integration
def test_second_sync_updates_instead_of_duplicating(db_cursor):
    """Idempotency is the whole point: the same external id must not add a row."""
    first_id, created_first = upsert_order(db_cursor, _order())
    second_id, created_second = upsert_order(
        db_cursor, _order(status="DELIVERED", total_amount=600000)
    )
    assert created_first is True
    assert created_second is False
    assert first_id == second_id

    db_cursor.execute(
        "SELECT count(*) AS c FROM orders"
        " WHERE channel_code='prom' AND external_order_id='900001'"
    )
    assert db_cursor.fetchone()["c"] == 1

    db_cursor.execute("SELECT status, total_amount FROM orders WHERE id=%s", (first_id,))
    row = db_cursor.fetchone()
    assert row["status"] == "DELIVERED"
    assert row["total_amount"] == 600000


@pytest.mark.integration
def test_marketplace_upsert_never_touches_a_website_order(db_cursor):
    """A website order has NULL external_order_id, so the partial index cannot
    match it -- a marketplace sync is structurally unable to overwrite it."""
    db_cursor.execute(
        """INSERT INTO orders (number, channel_code, buyer_name, email, phone,
             status, total_amount, subtotal_amount, shipping_amount,
             created_at, updated_at)
           VALUES ('GDT-WEBSITE-1', 'website', 'Site Buyer', 's@example.com',
             '+380000000001', 'PENDING', 100, 100, 0, NOW(), NOW())
           RETURNING id"""
    )
    website_id = db_cursor.fetchone()["id"]

    upsert_order(db_cursor, _order(external_order_id="1", number="PROM-1"))

    db_cursor.execute("SELECT channel_code, total_amount FROM orders WHERE id=%s", (website_id,))
    row = db_cursor.fetchone()
    assert row["channel_code"] == "website"
    assert row["total_amount"] == 100


@pytest.mark.integration
def test_two_website_orders_may_share_a_missing_external_id(db_cursor):
    """NULL external ids must not collide: the index predicate excludes them."""
    for number in ("GDT-W1", "GDT-W2"):
        db_cursor.execute(
            """INSERT INTO orders (number, channel_code, buyer_name, email, phone,
                 status, total_amount, subtotal_amount, shipping_amount,
                 created_at, updated_at)
               VALUES (%s, 'website', 'B', 'b@example.com', '+380', 'PENDING',
                 1, 1, 0, NOW(), NOW())""",
            (number,),
        )
    db_cursor.execute(
        "SELECT count(*) AS c FROM orders"
        " WHERE number IN ('GDT-W1','GDT-W2')"
    )
    assert db_cursor.fetchone()["c"] == 2


@pytest.mark.integration
def test_same_external_id_in_two_channels_is_allowed(db_cursor):
    """(channel_code, external_order_id) is the key, not external_order_id alone."""
    a_id, _ = upsert_order(
        db_cursor, _order(channel_code="prom", external_order_id="777", number="PROM-777")
    )
    b_id, _ = upsert_order(
        db_cursor, _order(channel_code="rozetka", external_order_id="777", number="RZ-777")
    )
    assert a_id != b_id



@pytest.mark.integration
def test_reconcile_replaces_lines_and_reflects_reprice(db_cursor):
    order_id, _ = upsert_order(db_cursor, _order())
    reconcile_order_items(db_cursor, order_id, _order().items)
    # Second pass with a different price and quantity: the marketplace wins.
    reconcile_order_items(
        db_cursor, order_id,
        [NormalizedItem(external_product_id="42", product_id=None, name="Item",
                        qty=3, unit_price=200000, line_total=600000)],
    )
    db_cursor.execute("SELECT qty, price, total FROM order_items WHERE order_id=%s", (order_id,))
    row = db_cursor.fetchone()
    assert row["qty"] == 3
    assert row["price"] == 200000   # historical price, never products.price
    assert row["total"] == 600000


@pytest.mark.integration
def test_empty_payload_preserves_existing_lines(db_cursor):
    """A payload that simply omits items must not wipe revenue history."""
    order_id, _ = upsert_order(db_cursor, _order())
    reconcile_order_items(db_cursor, order_id, _order().items)

    stats = reconcile_order_items(db_cursor, order_id, [])
    assert stats["items_preserved"] is True

    db_cursor.execute("SELECT count(*) AS c FROM order_items WHERE order_id=%s", (order_id,))
    assert db_cursor.fetchone()["c"] == 1


@pytest.mark.integration
def test_unmapped_item_is_preserved_with_its_external_id(db_cursor):
    order_id, _ = upsert_order(db_cursor, _order())
    stats = reconcile_order_items(
        db_cursor, order_id,
        [NormalizedItem(external_product_id="does-not-exist", product_id=None,
                        name="Ghost", qty=1, unit_price=100, line_total=100)],
    )
    assert stats["unmapped"] == 1
    db_cursor.execute(
        "SELECT product_id, external_product_id FROM order_items WHERE order_id=%s",
        (order_id,),
    )
    row = db_cursor.fetchone()
    assert row["product_id"] is None
    assert row["external_product_id"] == "does-not-exist"


@pytest.mark.integration
def test_historical_price_is_independent_of_catalog_price(db_cursor):
    """Revenue must come from order_items, never products.price."""
    db_cursor.execute(
        """INSERT INTO products (name, slug, price, currency, stock_qty, status,
             is_active, is_visible, created_at, updated_at)
           VALUES ('Catalog', 'hist-test-prod', 99999999, 'UAH', 5, 'PUBLISHED',
             true, true, NOW(), NOW()) RETURNING id"""
    )
    product_id = db_cursor.fetchone()["id"]
    order = _order(items=[NormalizedItem(
        external_product_id=None, product_id=product_id, name="Catalog",
        qty=2, unit_price=12345, line_total=24690)])
    order_id, _ = upsert_order(db_cursor, order)
    reconcile_order_items(db_cursor, order_id, order.items)

    db_cursor.execute(
        "SELECT sum(price) AS p, sum(total) AS t FROM order_items WHERE order_id=%s",
        (order_id,),
    )
    row = db_cursor.fetchone()
    assert row["p"] == 12345       # the historical sale price
    assert row["t"] == 24690
    assert row["t"] != 99999999    # demonstrably not the catalog price


# ── product mapping (integration) ────────────────────────────────────────────

@pytest.mark.integration
def test_listing_mapping_wins_for_a_push_channel(db_cursor):
    channel_id = _ensure_channel(db_cursor, "rozetka")
    db_cursor.execute(
        """INSERT INTO products (name, slug, price, currency, stock_qty, status,
             is_active, is_visible, created_at, updated_at)
           VALUES ('Mapped', 'map-test-prod', 1, 'UAH', 1, 'PUBLISHED', true, true,
             NOW(), NOW()) RETURNING id"""
    )
    product_id = db_cursor.fetchone()["id"]
    db_cursor.execute(
        """INSERT INTO channel_listings (product_id, channel_id, external_id,
             publication_status, sync_status, created_at, updated_at)
           VALUES (%s, %s, '555001', 'PUBLISHED', 'SUCCESS', NOW(), NOW())""",
        (product_id, channel_id),
    )
    mapping = resolve_product_ids(db_cursor, "rozetka", ["555001"])
    assert mapping == {"555001": product_id}


@pytest.mark.integration
def test_feed_channel_external_id_resolves_to_the_internal_id(db_cursor):
    """Prom publishes offer id=str(products.id); that contract is documented."""
    db_cursor.execute(
        """INSERT INTO products (name, slug, price, currency, stock_qty, status,
             is_active, is_visible, created_at, updated_at)
           VALUES ('Feed', 'feed-test-prod', 1, 'UAH', 1, 'PUBLISHED', true, true,
             NOW(), NOW()) RETURNING id"""
    )
    product_id = db_cursor.fetchone()["id"]
    mapping = resolve_product_ids(db_cursor, "prom", [str(product_id)])
    assert mapping == {str(product_id): product_id}


@pytest.mark.integration
def test_unresolvable_external_id_is_absent_from_the_mapping(db_cursor):
    mapping = resolve_product_ids(db_cursor, "prom", ["999999999", "not-a-number"])
    assert mapping == {}
