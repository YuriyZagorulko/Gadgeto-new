"""Prom.ua feed image loader — SQL-level tests (needs ``TEST_DATABASE_URL``).

These live in a separate module from ``test_prom_feed.py`` on purpose: the
rendering tests there are pure ``unit`` tests, while everything here is about
what the DATABASE decides — which ``product_images`` rows reach the feed, in
what order, and that they arrive in a single batched query rather than one
query per product.

Runs inside the ``db_cursor`` fixture's transaction, which is rolled back at
teardown, so nothing is persisted.
"""

from xml.etree.ElementTree import fromstring

import pytest

from app.channels.prom.feed import (
    IMAGE_ORDER_SQL,
    _build_xml,
    load_exportable_images,
)
from app.channels.rozetka.payload import final_stock_quantity

pytestmark = pytest.mark.integration


def _make_product(cur, name: str) -> int:
    cur.execute(
        """INSERT INTO products
               (supplier_sku, sku, name, slug, price, currency, stock_qty,
                stock_status, is_active, is_visible, status, created_at, updated_at)
           VALUES (%s, %s, %s, %s, 100, 'UAH', 0, 'in_stock',
                   TRUE, TRUE, 'PUBLISHED', NOW(), NOW())
           RETURNING id""",
        (f"SKU-{name}", f"SKU-{name}", name, f"slug-{name}"),
    )
    return cur.fetchone()["id"]


def _add_image(cur, product_id: int, url: str, *, sort_order: int = 0,
               is_primary: bool = False, is_suppressed: bool = False) -> int:
    cur.execute(
        """INSERT INTO product_images
               (product_id, url, sort_order, is_primary,
                is_supplier_image, is_suppressed, created_at, updated_at)
           VALUES (%s, %s, %s, %s, FALSE, %s, NOW(), NOW())
           RETURNING id""",
        (product_id, url, sort_order, is_primary, is_suppressed),
    )
    return cur.fetchone()["id"]


class _CountingCursor:
    """Cursor proxy that records every statement it executes."""

    def __init__(self, cursor):
        self._cursor = cursor
        self.statements: list[str] = []

    def execute(self, sql, params=None):
        self.statements.append(" ".join(sql.split()))
        return self._cursor.execute(sql, params)

    def fetchall(self):
        return self._cursor.fetchall()


# ── ordering ────────────────────────────────────────────────────────────────


def test_primary_image_is_returned_first(db_cursor):
    """``is_primary`` wins even when the main image has the highest sort_order."""
    pid = _make_product(db_cursor, "PromOrderPrimary")
    _add_image(db_cursor, pid, "https://cdn.example.com/gal-2.jpg", sort_order=5)
    _add_image(db_cursor, pid, "https://cdn.example.com/gal-1.jpg", sort_order=1)
    _add_image(db_cursor, pid, "https://cdn.example.com/main.jpg",
               sort_order=9, is_primary=True)

    assert load_exportable_images(db_cursor, [pid]) == {
        pid: [
            "https://cdn.example.com/main.jpg",
            "https://cdn.example.com/gal-1.jpg",
            "https://cdn.example.com/gal-2.jpg",
        ]
    }


def test_remaining_images_fall_back_to_sort_order_then_id(db_cursor):
    """Without a primary flag, the storefront's sort_order, id order applies."""
    pid = _make_product(db_cursor, "PromSortOrder")
    _add_image(db_cursor, pid, "https://cdn.example.com/c.jpg", sort_order=3)
    _add_image(db_cursor, pid, "https://cdn.example.com/a.jpg", sort_order=1)
    _add_image(db_cursor, pid, "https://cdn.example.com/b.jpg", sort_order=2)

    assert load_exportable_images(db_cursor, [pid])[pid] == [
        "https://cdn.example.com/a.jpg",
        "https://cdn.example.com/b.jpg",
        "https://cdn.example.com/c.jpg",
    ]


def test_image_order_constant_matches_the_storefront_convention():
    """Guard against the feed drifting from the storefront's image order."""
    assert IMAGE_ORDER_SQL == "ORDER BY is_primary DESC, sort_order, id"



# ── suppression (Case 4) ────────────────────────────────────────────────────


def test_suppressed_image_is_excluded(db_cursor):
    """An admin-hidden image must not reach the marketplace feed."""
    pid = _make_product(db_cursor, "PromSuppressed")
    _add_image(db_cursor, pid, "https://cdn.example.com/hidden.jpg",
               is_primary=True, is_suppressed=True)
    _add_image(db_cursor, pid, "https://cdn.example.com/visible.jpg", sort_order=2)

    assert load_exportable_images(db_cursor, [pid]) == {
        pid: ["https://cdn.example.com/visible.jpg"]
    }


def test_product_with_only_suppressed_images_gets_no_entry(db_cursor):
    pid = _make_product(db_cursor, "PromAllSuppressed")
    _add_image(db_cursor, pid, "https://cdn.example.com/hidden.jpg",
               is_primary=True, is_suppressed=True)

    assert load_exportable_images(db_cursor, [pid]) == {}


def test_suppressed_image_never_reaches_the_rendered_feed(db_cursor):
    """End-to-end: loader -> ``<picture>`` — the hidden url is absent."""
    pid = _make_product(db_cursor, "PromRenderSuppressed")
    _add_image(db_cursor, pid, "https://cdn.example.com/hidden.jpg",
               is_primary=True, is_suppressed=True)
    _add_image(db_cursor, pid, "https://cdn.example.com/kept.jpg", sort_order=2)

    product = {
        "id": pid,
        "name": "Товар",
        "price": 1000,
        "stock_qty": 0,
        "stock_status": "in_stock",
        "product_status": "PUBLISHED",
        "external_category_id": "2001",
        "brand_name": "Brand",
        "image_urls": load_exportable_images(db_cursor, [pid]).get(pid, []),
    }
    product["export_qty"] = final_stock_quantity(product)
    product["available"] = product["export_qty"] > 0
    product["export_price"] = 10.0

    raw = _build_xml({"2001": "Корпуси"}, [product], "").decode("utf-8")
    offer = fromstring(raw.split("?>", 1)[-1]).find(".//offer")
    assert [el.text for el in offer.findall("picture")] == [
        "https://cdn.example.com/kept.jpg"
    ]
    assert "hidden.jpg" not in raw
    assert "/media/products/" not in raw


# ── unusable rows ───────────────────────────────────────────────────────────


def test_blank_urls_are_dropped(db_cursor):
    pid = _make_product(db_cursor, "PromBlank")
    _add_image(db_cursor, pid, "   ", sort_order=0)
    _add_image(db_cursor, pid, "https://cdn.example.com/ok.jpg", sort_order=1)

    assert load_exportable_images(db_cursor, [pid]) == {
        pid: ["https://cdn.example.com/ok.jpg"]
    }


def test_stored_url_is_returned_stripped(db_cursor):
    """Stray whitespace must not end up inside the <picture> value."""
    pid = _make_product(db_cursor, "PromStrip")
    _add_image(db_cursor, pid, "  https://cdn.example.com/pad.jpg  ")

    assert load_exportable_images(db_cursor, [pid]) == {
        pid: ["https://cdn.example.com/pad.jpg"]
    }


def test_product_without_images_yields_no_entry(db_cursor):
    pid = _make_product(db_cursor, "PromNoImages")
    assert load_exportable_images(db_cursor, [pid]) == {}


# ── shared rule: local file must exist, supplier CDN needs no file ───────


def _media_root_override(monkeypatch, tmp_path):
    """Point the shared helper at an isolated media root for this test."""
    import app.channels.image_eligibility as elig

    root = tmp_path / "media"
    (root / "supplier-images" / "t").mkdir(parents=True)
    real = root / "supplier-images" / "t" / "real.jpg"
    real.write_bytes(b"\xff\xd8\xff fake")
    monkeypatch.setattr(elig, "_media_root", lambda *_a, **_k: str(root))
    return str(root)


def test_existing_local_file_qualifies(db_cursor, monkeypatch, tmp_path):
    _media_root_override(monkeypatch, tmp_path)
    pid = _make_product(db_cursor, "PromLocalOk")
    _add_image(db_cursor, pid, "/media/supplier-images/t/real.jpg",
               is_primary=True)
    assert load_exportable_images(db_cursor, [pid]) == {
        pid: ["/media/supplier-images/t/real.jpg"]}


def test_missing_local_file_excludes_product(db_cursor, monkeypatch, tmp_path):
    _media_root_override(monkeypatch, tmp_path)
    pid = _make_product(db_cursor, "PromLocalMissing")
    _add_image(db_cursor, pid, "/media/supplier-images/t/gone.jpg",
               is_primary=True)
    assert load_exportable_images(db_cursor, [pid]) == {}


def test_supplier_cdn_needs_no_local_file(db_cursor, monkeypatch, tmp_path):
    _media_root_override(monkeypatch, tmp_path)
    pid = _make_product(db_cursor, "PromCdn")
    _add_image(db_cursor, pid, "https://cdn.example.com/remote.jpg",
               is_primary=True)
    assert load_exportable_images(db_cursor, [pid]) == {
        pid: ["https://cdn.example.com/remote.jpg"]}


def test_primary_missing_but_secondary_local_file_kept(
        db_cursor, monkeypatch, tmp_path):
    _media_root_override(monkeypatch, tmp_path)
    pid = _make_product(db_cursor, "PromFallback")
    _add_image(db_cursor, pid, "/media/supplier-images/t/gone.jpg",
               is_primary=True, sort_order=0)
    _add_image(db_cursor, pid, "/media/supplier-images/t/real.jpg",
               sort_order=1)
    # Primary is missing on disk -> dropped; secondary file kept in order.
    assert load_exportable_images(db_cursor, [pid]) == {
        pid: ["/media/supplier-images/t/real.jpg"]}


# ── batching (no N+1) ───────────────────────────────────────────────────────


def test_empty_batch_returns_empty_without_querying(db_cursor):
    assert load_exportable_images(db_cursor, []) == {}


def test_image_load_is_batched_not_n_plus_one(db_cursor):
    """A whole export batch must be served by exactly ONE query."""
    pids = []
    for i in range(5):
        pid = _make_product(db_cursor, f"PromBatch{i}")
        _add_image(db_cursor, pid, f"https://cdn.example.com/b{i}.jpg")
        pids.append(pid)

    counting = _CountingCursor(db_cursor)
    images = load_exportable_images(counting, pids)

    assert len(images) == 5
    assert len(counting.statements) == 1, counting.statements
    assert "FROM product_images" in counting.statements[0]


def test_only_requested_product_ids_are_returned(db_cursor):
    a = _make_product(db_cursor, "PromOnlyA")
    b = _make_product(db_cursor, "PromOnlyB")
    _add_image(db_cursor, a, "https://cdn.example.com/a.jpg")
    _add_image(db_cursor, b, "https://cdn.example.com/b.jpg")

    assert load_exportable_images(db_cursor, [a]) == {
        a: ["https://cdn.example.com/a.jpg"]
    }
