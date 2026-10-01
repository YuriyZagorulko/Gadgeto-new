"""Order source normalisation tests (integration).

Guards the contract the whole marketplace-sync layer depends on:

* ``orders.channel_code`` is NOT NULL and defaults to 'website', so every
  pre-existing website order is backfilled without touching its business state
* ``(channel_code, external_order_id)`` is unique ONLY where the external id
  exists, so marketplace syncs are idempotent while website orders stay free
* a marketplace order and a website order may share an external id value
* the order channel enum exposes exactly website / prom / rozetka
* ``order_items.external_product_id`` keeps an unmapped line auditable
"""

import pytest


@pytest.mark.integration
def test_channel_code_column_exists_and_defaults_to_website(db_cursor):
    db_cursor.execute(
        """INSERT INTO orders (number, buyer_name, email, phone, status,
             total_amount, subtotal_amount, shipping_amount, created_at, updated_at)
           VALUES ('GDT-DEFAULT-1', 'B', 'b@example.com', '+380', 'PENDING',
             1, 1, 0, NOW(), NOW())
           RETURNING channel_code, external_order_id"""
    )
    row = db_cursor.fetchone()
    assert row["channel_code"] == "website"
    # A website order has no marketplace id -> the partial index cannot match it.
    assert row["external_order_id"] is None


@pytest.mark.integration
def test_all_three_channels_are_accepted(db_cursor):
    for channel, number in (("website", "GDT-C1"), ("prom", "PROM-C1"),
                             ("rozetka", "RZ-C1")):
        db_cursor.execute(
            """INSERT INTO orders (number, channel_code, buyer_name, email, phone,
                 status, total_amount, subtotal_amount, shipping_amount,
                 created_at, updated_at)
               VALUES (%s, %s, 'B', 'b@example.com', '+380', 'PENDING',
                 1, 1, 0, NOW(), NOW())""",
            (number, channel),
        )
    db_cursor.execute(
        "SELECT count(*) AS c FROM orders"
        " WHERE channel_code IN ('website','prom','rozetka')"
    )
    assert db_cursor.fetchone()["c"] >= 3


@pytest.mark.integration
def test_an_unknown_channel_code_is_rejected(db_cursor):
    import psycopg2

    with pytest.raises(psycopg2.errors.InvalidTextRepresentation):
        db_cursor.execute(
            """INSERT INTO orders (number, channel_code, buyer_name, email, phone,
                 status, total_amount, subtotal_amount, shipping_amount,
                 created_at, updated_at)
               VALUES ('GDT-BAD', 'amazon', 'B', 'b@example.com', '+380',
                 'PENDING', 1, 1, 0, NOW(), NOW())"""
        )
    db_cursor.connection.rollback()


@pytest.mark.integration
def test_duplicate_marketplace_order_is_rejected_by_the_index(db_cursor):
    """The database is the last line of defence against duplicate syncs."""
    import psycopg2

    values = ("PROM-DUP-1", "prom", "5001")
    for _ in range(2):
        try:
            db_cursor.execute(
                """INSERT INTO orders (number, channel_code, external_order_id,
                     buyer_name, email, phone, status, total_amount,
                     subtotal_amount, shipping_amount, created_at, updated_at)
                   VALUES (%s, %s, %s, 'B', 'b@example.com', '+380', 'PENDING',
                     1, 1, 0, NOW(), NOW())""",
                values,
            )
        except psycopg2.errors.UniqueViolation:
            db_cursor.connection.rollback()
            break
    else:
        pytest.fail("duplicate (channel_code, external_order_id) was accepted")


@pytest.mark.integration
def test_paid_at_and_delivered_at_default_to_null(db_cursor):
    """They stay NULL until a marketplace actually reports the event."""
    db_cursor.execute(
        """INSERT INTO orders (number, channel_code, external_order_id,
             buyer_name, email, phone, status, total_amount, subtotal_amount,
             shipping_amount, created_at, updated_at)
           VALUES ('PROM-DATES-1', 'prom', '5002', 'B', 'b@example.com', '+380',
             'PENDING', 1, 1, 0, NOW(), NOW())
           RETURNING paid_at, delivered_at"""
    )
    row = db_cursor.fetchone()
    assert row["paid_at"] is None
    assert row["delivered_at"] is None


@pytest.mark.integration
def test_external_product_id_is_stored_on_order_items(db_cursor):
    db_cursor.execute(
        """INSERT INTO orders (number, channel_code, external_order_id,
             buyer_name, email, phone, status, total_amount, subtotal_amount,
             shipping_amount, created_at, updated_at)
           VALUES ('PROM-ITEM-1', 'prom', '5003', 'B', 'b@example.com', '+380',
             'PENDING', 100, 100, 0, NOW(), NOW()) RETURNING id"""
    )
    order_id = db_cursor.fetchone()["id"]
    db_cursor.execute(
        """INSERT INTO order_items (order_id, product_id, product_name, qty,
             price, total, external_product_id, created_at, updated_at)
           VALUES (%s, NULL, 'Ghost', 1, 100, 100, '999999999', NOW(), NOW())
           RETURNING product_id, external_product_id, price, total""",
        (order_id,),
    )
    row = db_cursor.fetchone()
    assert row["product_id"] is None
    assert row["external_product_id"] == "999999999"
    assert row["price"] == 100
    assert row["total"] == 100


@pytest.mark.unit
def test_order_channel_enum_has_exactly_the_three_sources():
    from app.models.order import OrderChannel

    assert [m.value for m in OrderChannel] == ["website", "prom", "rozetka"]


@pytest.mark.unit
def test_sale_statuses_are_a_stable_explicit_tuple():
    from app.models.order import NON_SALE_STATUSES, SALE_STATUSES

    assert SALE_STATUSES == ("PAID", "SHIPPED", "DELIVERED")
    assert NON_SALE_STATUSES == ("CANCELLED", "REFUNDED")
    # Disjoint: a status can never be both a sale and a non-sale.
    assert not set(SALE_STATUSES) & set(NON_SALE_STATUSES)


@pytest.mark.integration
def test_analytics_supporting_indexes_exist(db_cursor):
    """Future sales queries filter channel + status and bucket by time."""
    db_cursor.execute(
        "SELECT indexname FROM pg_indexes"
        " WHERE tablename IN ('orders','order_items')"
    )
    names = {r["indexname"] for r in db_cursor.fetchall()}
    assert "uq_orders_channel_external" in names
    assert "ix_orders_channel_status_created" in names
