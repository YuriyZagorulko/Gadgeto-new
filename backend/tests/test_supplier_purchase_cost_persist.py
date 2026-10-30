"""Integration tests for supplier_products purchase cost persistence."""

import uuid
from decimal import Decimal

import psycopg2.extras
import pytest

from app.imports.import_runner import _upsert_supplier_snapshot
from app.imports.itlink import ITLinkImporter, NormalizedProduct
from app.imports.supplier_purchase_cost import draft_from_uah_feed_price


def _insert_test_product(cur, slug: str) -> int:
    cur.execute(
        """
        INSERT INTO products (
            name, slug, price, currency, stock_qty, status, sku,
            is_active, is_visible, created_at, updated_at
        )
        VALUES ('PC test', %s, 10000, 'UAH', 0, 'PUBLISHED', %s, TRUE, TRUE, NOW(), NOW())
        RETURNING id
        """,
        (slug, f"SKU-{slug}"),
    )
    return cur.fetchone()["id"]


def _has_migration_098(cur) -> bool:
    cur.execute(
        """
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'supplier_products' AND column_name = 'purchase_cost_usd'
        """
    )
    return cur.fetchone() is not None


@pytest.fixture
def _require_098(db_connection):
    cur = db_connection.cursor()
    if not _has_migration_098(cur):
        pytest.skip(
            "migration 098 not applied on TEST_DATABASE_URL; "
            "run: DATABASE_URL=postgresql+asyncpg://gadgeto_test:...@localhost:5432/gadgeto_test "
            "alembic -c migrations/alembic.ini upgrade head"
        )
    return db_connection


def test_persist_purchase_cost_and_history(_require_098, monkeypatch):
    from app.imports import supplier_purchase_cost as spc

    db_connection = _require_098
    monkeypatch.setattr(spc, "get_usd_rate_decimal", lambda: Decimal("50"))

    cur = db_connection.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute("SELECT id FROM suppliers WHERE code = 'itlink' LIMIT 1")
    row = cur.fetchone()
    if not row:
        pytest.skip("itlink supplier missing")
    supplier_id = row["id"]
    slug = f"pc-test-{uuid.uuid4().hex[:10]}"
    sku = f"PC-TEST-{uuid.uuid4().hex[:8]}"

    product_id = _insert_test_product(cur, slug)

    draft = draft_from_uah_feed_price(500)
    prod = NormalizedProduct(
        supplier_sku=sku,
        sku=f"ITL-{sku}",
        name="PC test",
        price=12500,
        purchase_cost_draft=draft,
    )
    _upsert_supplier_snapshot(cur, supplier_id, product_id, prod, job_id=999001)

    cur.execute(
        """
        SELECT purchase_cost_usd, source_purchase_amount, purchase_usd_rate,
               purchase_cost_status, last_price
        FROM supplier_products
        WHERE supplier_id = %s AND supplier_sku = %s
        """,
        (supplier_id, sku),
    )
    sp = cur.fetchone()
    assert float(sp["purchase_cost_usd"]) == pytest.approx(10.0, rel=1e-4)
    assert float(sp["source_purchase_amount"]) == 500.0
    assert float(sp["purchase_usd_rate"]) == 50.0
    assert sp["purchase_cost_status"] == "confirmed"
    assert int(sp["last_price"]) == 12500

    cur.execute(
        """
        SELECT COUNT(*) AS c FROM supplier_product_purchase_cost_history h
        JOIN supplier_products sp ON sp.id = h.supplier_product_id
        WHERE sp.supplier_id = %s AND sp.supplier_sku = %s
        """,
        (supplier_id, sku),
    )
    assert cur.fetchone()["c"] == 1

    _upsert_supplier_snapshot(cur, supplier_id, product_id, prod, job_id=999002)
    cur.execute(
        """
        SELECT COUNT(*) AS c FROM supplier_product_purchase_cost_history h
        JOIN supplier_products sp ON sp.id = h.supplier_product_id
        WHERE sp.supplier_id = %s AND sp.supplier_sku = %s
        """,
        (supplier_id, sku),
    )
    assert cur.fetchone()["c"] == 1


def test_fx_rate_change_writes_history_row(_require_098, monkeypatch):
    from app.imports import supplier_purchase_cost as spc

    db_connection = _require_098
    cur = db_connection.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute("SELECT id FROM suppliers WHERE code = 'itlink' LIMIT 1")
    row = cur.fetchone()
    if not row:
        pytest.skip("itlink supplier missing")
    supplier_id = row["id"]
    sku = f"FX-{uuid.uuid4().hex[:8]}"
    slug = f"fx-{uuid.uuid4().hex[:10]}"

    product_id = _insert_test_product(cur, slug)

    monkeypatch.setattr(spc, "get_usd_rate_decimal", lambda: Decimal("40"))
    prod1 = NormalizedProduct(
        supplier_sku=sku,
        sku=f"ITL-{sku}",
        name="FX",
        price=10000,
        purchase_cost_draft=draft_from_uah_feed_price(400),
    )
    _upsert_supplier_snapshot(cur, supplier_id, product_id, prod1, job_id=999101)

    monkeypatch.setattr(spc, "get_usd_rate_decimal", lambda: Decimal("50"))
    prod2 = NormalizedProduct(
        supplier_sku=sku,
        sku=f"ITL-{sku}",
        name="FX",
        price=10000,
        purchase_cost_draft=draft_from_uah_feed_price(400),
    )
    _upsert_supplier_snapshot(cur, supplier_id, product_id, prod2, job_id=999102)

    cur.execute(
        """
        SELECT change_reason FROM supplier_product_purchase_cost_history h
        JOIN supplier_products sp ON sp.id = h.supplier_product_id
        WHERE sp.supplier_id = %s AND sp.supplier_sku = %s
        ORDER BY h.id
        """,
        (supplier_id, sku),
    )
    reasons = [r["change_reason"] for r in cur.fetchall()]
    assert reasons == ["initial", "fx_rate"]


def test_two_suppliers_same_product_independent_purchase(_require_098, monkeypatch):
    from app.imports import supplier_purchase_cost as spc

    db_connection = _require_098
    monkeypatch.setattr(spc, "get_usd_rate_decimal", lambda: Decimal("40"))

    cur = db_connection.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute("SELECT id FROM suppliers WHERE code = 'itlink' LIMIT 1")
    itl = cur.fetchone()
    cur.execute("SELECT id FROM suppliers WHERE code = 'royaltoys' LIMIT 1")
    rt = cur.fetchone()
    if not itl or not rt:
        pytest.skip("suppliers missing")

    slug = f"multi-{uuid.uuid4().hex[:10]}"
    product_id = _insert_test_product(cur, slug)

    for sid, sku, amount in (
        (itl["id"], f"MULTI-A-{uuid.uuid4().hex[:6]}", 400),
        (rt["id"], f"MULTI-B-{uuid.uuid4().hex[:6]}", 800),
    ):
        prod = NormalizedProduct(
            supplier_sku=sku,
            sku=f"X-{sku}",
            name="Multi",
            price=10000,
            purchase_cost_draft=draft_from_uah_feed_price(amount),
        )
        _upsert_supplier_snapshot(cur, sid, product_id, prod, job_id=999010)

    cur.execute(
        """
        SELECT supplier_id, purchase_cost_usd FROM supplier_products
        WHERE product_id = %s ORDER BY supplier_id
        """,
        (product_id,),
    )
    rows = cur.fetchall()
    assert len(rows) == 2
    usd_values = sorted(float(r["purchase_cost_usd"]) for r in rows)
    assert usd_values == [10.0, 20.0]


def test_royaltoys_parse_attaches_uah_purchase_draft(tmp_path, monkeypatch):
    from app.imports.royaltoys_importer import RoyalToysImporter
    from app.imports import supplier_purchase_cost as spc
    from tests.test_royaltoys_importer import _MINIMAL_YML, _make_resolver

    monkeypatch.setattr(spc, "get_usd_rate_decimal", lambda: Decimal("44.3"))
    feed = tmp_path / "f.xml"
    feed.write_text(_MINIMAL_YML.replace("<price>100</price>", "<price>443</price>"), encoding="utf-8")
    importer = RoyalToysImporter(feed_path=str(feed))
    importer.resolver = _make_resolver()
    products = list(importer.run("full").products)
    assert len(products) == 1
    draft = products[0].purchase_cost_draft
    assert draft.source_purchase_currency == "UAH"
    assert draft.purchase_cost_usd == Decimal("10.0000")

