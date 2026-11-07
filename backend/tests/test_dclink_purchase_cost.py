"""DC-Link dealer price must reach purchase_cost_draft and supplier_products.

Retail stays on NormalizedProduct.price via the unchanged calculate_price path.
"""

import uuid
from decimal import Decimal

import psycopg2.extras
import pytest

from app.imports.dclink import DCLinkImporter
from app.imports.import_runner import _upsert_supplier_snapshot
from app.imports.pricing_service import calculate_price
from app.imports.supplier_purchase_cost import (
    draft_from_uah_feed_price,
    draft_from_usd_feed_price,
)


def _item(**overrides):
    """One DC-Link list-endpoint product, shaped like the live JSON."""
    item = {
        "productID": 120601,
        "articul": "90NR0MZ6-M005L0",
        "name": "Ноутбук Asus TUF Gaming F16 FX607VJB-RL104",
        "categoryID": "556",
        "price_uah": "46990.00",
        "price": "1060.72",
        "retail_price_uah": "58990.00",
        "stocks": [67],
        "available": {"67": "*****"},
        "full_image": "https://source.dclink.com.ua/images/120601.jpg",
    }
    item.update(overrides)
    return item


def _importer():
    importer = DCLinkImporter()
    importer._process_attributes = lambda raw, sku="", category_id=None: ([], [], [])

    class _Resolver:
        def resolve_category(self, external_id=None):
            return "Ноутбуки" if external_id == "556" else None

    importer.resolver = _Resolver()
    return importer


def _parse_one(item):
    products = list(_importer().parse_products([item], {"556": "Ноутбуки"}))
    assert len(products) == 1
    return products[0]


def _pin_rates(monkeypatch):
    from app.imports import pricing_service
    from app.imports import supplier_purchase_cost as spc

    monkeypatch.setattr(pricing_service, "find_markup_multiplier", lambda *a, **k: 1.25)
    monkeypatch.setattr(pricing_service, "get_usd_rate", lambda: 44.3)
    monkeypatch.setattr(spc, "get_usd_rate_decimal", lambda: Decimal("44.3"))


def _has_purchase_columns(cur) -> bool:
    cur.execute(
        """
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'supplier_products' AND column_name = 'purchase_cost_usd'
        """
    )
    return cur.fetchone() is not None


@pytest.fixture
def dclink_db(db_connection):
    cur = db_connection.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    if not _has_purchase_columns(cur):
        pytest.skip("migration 098 is not applied on gadgeto_test")
    cur.execute("SELECT id FROM suppliers WHERE code = 'dclink' LIMIT 1")
    row = cur.fetchone()
    if not row:
        pytest.skip("dclink supplier is missing from gadgeto_test")
    return db_connection, cur, row["id"]


def _insert_product(cur) -> int:
    slug = f"dcl-cost-{uuid.uuid4().hex[:12]}"
    cur.execute(
        """
        INSERT INTO products (
            name, slug, price, currency, stock_qty, status, sku,
            is_active, is_visible, created_at, updated_at
        )
        VALUES ('DC-Link cost', %s, 10000, 'UAH', 0, 'PUBLISHED', %s, TRUE, TRUE, NOW(), NOW())
        RETURNING id
        """,
        (slug, f"SKU-{slug}"),
    )
    return cur.fetchone()["id"]


def _save(cur, supplier_id, product, product_id, job_id):
    _upsert_supplier_snapshot(cur, supplier_id, product_id, product, job_id=job_id)


def _stored(cur, supplier_id, supplier_sku):
    cur.execute(
        """
        SELECT source_purchase_amount, source_purchase_currency,
               purchase_cost_usd, purchase_usd_rate, purchase_cost_status
        FROM supplier_products
        WHERE supplier_id = %s AND supplier_sku = %s
        """,
        (supplier_id, supplier_sku),
    )
    return cur.fetchone()


def _reasons(cur, supplier_id, supplier_sku):
    cur.execute(
        """
        SELECT h.change_reason
        FROM supplier_product_purchase_cost_history h
        JOIN supplier_products sp ON sp.id = h.supplier_product_id
        WHERE sp.supplier_id = %s AND sp.supplier_sku = %s
        ORDER BY h.id
        """,
        (supplier_id, supplier_sku),
    )
    return [row["change_reason"] for row in cur.fetchall()]


def test_positive_price_uah_builds_purchase_draft(monkeypatch):
    _pin_rates(monkeypatch)
    product = _parse_one(_item())
    draft = product.purchase_cost_draft

    assert draft == draft_from_uah_feed_price(46990.0)
    assert draft.source_purchase_amount == Decimal("46990.00")
    assert draft.source_purchase_currency == "UAH"
    assert draft.purchase_cost_status == "confirmed"
    assert draft.purchase_cost_usd == Decimal("1060.7223")
    assert draft.purchase_usd_rate == Decimal("44.3")
    assert product.supplier_sku == "90NR0MZ6-M005L0"
    assert product.sku == "DCL-90NR0MZ6-M005L0"


def test_price_uah_alias_is_accepted(monkeypatch):
    _pin_rates(monkeypatch)
    item = _item(articul="ALIAS-UAH")
    item.pop("price_uah")
    item["PriceUAH"] = "46990.00"
    product = _parse_one(item)
    assert product.purchase_cost_draft == draft_from_uah_feed_price(46990.0)
    assert product.supplier_sku == "ALIAS-UAH"


def test_usd_price_is_fallback_when_uah_is_missing(monkeypatch):
    _pin_rates(monkeypatch)
    item = _item(articul="APEX300", price="899.50")
    item.pop("price_uah")
    product = _parse_one(item)
    draft = product.purchase_cost_draft

    assert draft == draft_from_usd_feed_price(899.50)
    assert draft.source_purchase_amount == Decimal("899.50")
    assert draft.source_purchase_currency == "USD"
    assert draft.purchase_cost_usd == Decimal("899.5000")
    assert draft.purchase_usd_rate is None
    assert draft.purchase_cost_status == "confirmed"
    assert product.supplier_sku == "APEX300"


def test_usd_alias_and_zero_uah_use_positive_usd(monkeypatch):
    _pin_rates(monkeypatch)
    item = _item(articul="USD-ALIAS", price_uah="0", Price="120.00")
    item.pop("price")
    product = _parse_one(item)
    assert product.purchase_cost_draft == draft_from_usd_feed_price(120.0)
    assert product.supplier_sku == "USD-ALIAS"


def test_missing_prices_leave_draft_unset():
    item = _item(articul="NO-PRICE")
    item.pop("price_uah")
    item.pop("price")
    product = _parse_one(item)
    assert product.purchase_cost_draft is None
    assert product.supplier_sku == "NO-PRICE"


def test_zero_and_negative_prices_leave_draft_unset():
    zero = _parse_one(_item(articul="ZERO", price_uah="0.00", price="0"))
    negative = _parse_one(_item(articul="NEG", price_uah="-15.50", price="-1"))
    blank = _parse_one(_item(articul="BLANK", price_uah="", price=""))
    assert zero.purchase_cost_draft is None
    assert negative.purchase_cost_draft is None
    assert blank.purchase_cost_draft is None


def test_retail_stays_on_calculate_price(monkeypatch):
    _pin_rates(monkeypatch)

    uah = _parse_one(_item())
    assert uah.price == calculate_price(
        price_uah=46990.0,
        supplier_code="dclink",
        category_path="Ноутбуки",
    )
    assert uah.price == round(46990.0 * 1.25 * 100)
    assert uah.purchase_cost_draft.source_purchase_amount == Decimal("46990.00")

    usd_item = _item(articul="USD-RETAIL", price="899.50")
    usd_item.pop("price_uah")
    usd = _parse_one(usd_item)
    assert usd.price == calculate_price(
        price_usd=899.50,
        supplier_code="dclink",
        category_path="Ноутбуки",
    )
    assert usd.price == round(899.50 * 44.3 * 1.25 * 100)

    # A negative UAH value is still consumed by the retail path and blocks
    # the USD field there. The purchase draft follows the positive USD price.
    mixed = _parse_one(_item(articul="MIXED", price_uah="-5", price="100.00"))
    assert mixed.price == calculate_price(
        price_uah=-5.0,
        supplier_code="dclink",
        category_path="Ноутбуки",
    )
    assert mixed.price == 0
    assert mixed.purchase_cost_draft.source_purchase_currency == "USD"
    assert mixed.purchase_cost_draft.source_purchase_amount == Decimal("100.00")


def test_initial_save_update_repeat_and_blank_do_not_wipe(dclink_db, monkeypatch):
    _pin_rates(monkeypatch)
    _conn, cur, supplier_id = dclink_db
    articul = f"DCL-{uuid.uuid4().hex[:8]}"
    product_id = _insert_product(cur)

    first = _parse_one(_item(articul=articul, price_uah="46990.00"))
    _save(cur, supplier_id, first, product_id, job_id=991001)
    stored = _stored(cur, supplier_id, articul)
    assert stored["purchase_cost_status"] == "confirmed"
    assert Decimal(stored["source_purchase_amount"]) == Decimal("46990.00")
    assert stored["source_purchase_currency"] == "UAH"
    assert _reasons(cur, supplier_id, articul) == ["initial"]

    again = _parse_one(_item(articul=articul, price_uah="46990.00"))
    _save(cur, supplier_id, again, product_id, job_id=991002)
    assert _reasons(cur, supplier_id, articul) == ["initial"]
    assert Decimal(_stored(cur, supplier_id, articul)["source_purchase_amount"]) == Decimal(
        "46990.00"
    )

    updated = _parse_one(_item(articul=articul, price_uah="48000.00"))
    _save(cur, supplier_id, updated, product_id, job_id=991003)
    assert Decimal(_stored(cur, supplier_id, articul)["source_purchase_amount"]) == Decimal(
        "48000.00"
    )
    assert _reasons(cur, supplier_id, articul) == ["initial", "source_price"]

    missing = _item(articul=articul)
    missing.pop("price_uah")
    missing.pop("price")
    _save(cur, supplier_id, _parse_one(missing), product_id, job_id=991004)
    zero = _parse_one(_item(articul=articul, price_uah="0", price="0"))
    _save(cur, supplier_id, zero, product_id, job_id=991005)
    kept = _stored(cur, supplier_id, articul)
    assert Decimal(kept["source_purchase_amount"]) == Decimal("48000.00")
    assert kept["purchase_cost_status"] == "confirmed"
    assert _reasons(cur, supplier_id, articul) == ["initial", "source_price"]
