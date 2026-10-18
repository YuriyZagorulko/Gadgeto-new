"""Google Merchant exporter: database-level integration tests.

Everything here runs inside the ``db_cursor`` fixture's transaction and is
rolled back at teardown, so the test database is left untouched and the live
development catalogue is never modified.

The Google channel row is created by these tests rather than assumed: a
migration must not be required to run the suite, and seeding inside the
transaction keeps the tests self-contained.
"""

from xml.etree.ElementTree import fromstring

import pytest

from app.channels.google.export import export_items
from app.channels.google.feed import _build_xml
from app.channels.google.model import GOOGLE_NS
from app.channels.google.taxonomy import (
    parse_taxonomy_lines,
    upsert_taxonomy,
)

pytestmark = pytest.mark.integration

NS = "{%s}" % GOOGLE_NS
SITE = "https://gadgeto.com.ua"


def _google_channel_id(cur) -> int:
    cur.execute(
        """INSERT INTO channels (code, name, is_enabled, created_at, updated_at)
           VALUES ('google', 'Google Merchant', FALSE, NOW(), NOW())
           ON CONFLICT (code) DO UPDATE SET updated_at = NOW()
           RETURNING id"""
    )
    return int(cur.fetchone()["id"])


def _category(cur, name, parent_id=None) -> int:
    cur.execute(
        "INSERT INTO categories (parent_id, name, slug, is_active, sort_order,"
        " created_at, updated_at) VALUES (%s, %s, %s, TRUE, 0, NOW(), NOW())"
        " RETURNING id",
        (parent_id, name, "slug-" + name.lower().replace(" ", "-")),
    )
    return int(cur.fetchone()["id"])


def _product(cur, name, *, price=19953, status="PUBLISHED", is_active=True,
             is_visible=True, description="Опис", short_description="",
             brand_id=None, slug=None) -> int:
    slug = slug or ("p-" + name.lower().replace(" ", "-")[:40])
    cur.execute(
        """INSERT INTO products
               (supplier_sku, sku, name, slug, description, short_description,
                price, currency, stock_qty, stock_status, is_active, is_visible,
                status, brand_id, created_at, updated_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, 'UAH', 0, 'in_stock', %s, %s,
                   %s::productstatus, %s, NOW(), NOW())
           RETURNING id""",
        (slug, slug, name, slug, description, short_description, price,
         is_active, is_visible, status, brand_id),
    )
    return int(cur.fetchone()["id"])


def _image(cur, product_id, url, *, sort_order=0, is_primary=False,
           is_suppressed=False) -> int:
    cur.execute(
        """INSERT INTO product_images
               (product_id, url, sort_order, is_primary,
                is_supplier_image, is_suppressed, created_at, updated_at)
           VALUES (%s, %s, %s, %s, FALSE, %s, NOW(), NOW()) RETURNING id""",
        (product_id, url, sort_order, is_primary, is_suppressed),
    )
    return int(cur.fetchone()["id"])


def _brand(cur, name) -> int:
    cur.execute(
        "INSERT INTO brands (name, slug, is_active, created_at, updated_at)"
        " VALUES (%s, %s, TRUE, NOW(), NOW()) RETURNING id",
        (name, "slug-" + name.lower().replace(" ", "-")),
    )
    return int(cur.fetchone()["id"])


def _items(cur):
    return export_items(cur, _google_channel_id(cur), site_url=SITE)


# ── product selection gates ────────────────────────────────────────────────

def test_published_product_with_image_is_exported(db_cursor):
    pid = _product(db_cursor, "Товар ОК")
    _image(db_cursor, pid, "https://cdn.example.com/ok.jpg", is_primary=True)
    result = _items(db_cursor)
    assert pid in {int(i["id"]) for i in result["items"]}


def test_unpublished_product_is_excluded_not_out_of_stock(db_cursor):
    """The task-critical rule: no 'hide as out_of_stock' semantics."""
    for status in ("HIDDEN", "DRAFT", "ARCHIVED"):
        pid = _product(db_cursor, "Прихований " + status, status=status)
        _image(db_cursor, pid, "https://cdn.example.com/h.jpg", is_primary=True)
    result = _items(db_cursor)
    exported = {int(i["id"]) for i in result["items"]}
    assert exported == set()
    assert result["stats"]["exported"] == 0
    # The feed has no out_of_stock stand-in for them at all.
    assert result["items"] == []


def test_inactive_or_invisible_product_is_excluded(db_cursor):
    a = _product(db_cursor, "Неактивний", is_active=False)
    _image(db_cursor, a, "https://cdn.example.com/a.jpg", is_primary=True)
    b = _product(db_cursor, "Невидимий", is_visible=False)
    _image(db_cursor, b, "https://cdn.example.com/b.jpg", is_primary=True)
    assert _items(db_cursor)["items"] == []


def test_zero_price_product_is_excluded(db_cursor):
    pid = _product(db_cursor, "Безцінний", price=0)
    _image(db_cursor, pid, "https://cdn.example.com/z.jpg", is_primary=True)
    assert _items(db_cursor)["items"] == []


def test_product_without_image_is_excluded(db_cursor):
    pid = _product(db_cursor, "Без зображення")
    assert _items(db_cursor)["items"] == []
    assert pid not in {int(i["id"]) for i in _items(db_cursor)["items"]}


def test_product_with_only_suppressed_images_is_excluded(db_cursor):
    pid = _product(db_cursor, "Прихована картинка")
    _image(db_cursor, pid, "https://cdn.example.com/hidden.jpg",
           is_primary=True, is_suppressed=True)
    assert _items(db_cursor)["items"] == []


def test_product_with_blank_image_url_is_excluded(db_cursor):
    pid = _product(db_cursor, "Порожній URL")
    _image(db_cursor, pid, "   ", is_primary=True)
    assert _items(db_cursor)["items"] == []


def test_item_without_any_description_is_skipped_with_an_issue(db_cursor):
    pid = _product(db_cursor, "Без опису", description="", short_description="")
    _image(db_cursor, pid, "https://cdn.example.com/n.jpg", is_primary=True)
    result = _items(db_cursor)
    assert pid not in {int(i["id"]) for i in result["items"]}
    assert result["stats"]["skipped"] >= 1
    assert "GOOGLE_MISSING_DESCRIPTION" in result["stats"]["issues_by_code"]


# ── availability ───────────────────────────────────────────────────────────

def test_out_of_stock_product_is_excluded_from_feed(db_cursor):
    """Same rule as Prom: only ``in_stock`` products are exportable."""
    a = _product(db_cursor, "В наявності")
    _image(db_cursor, a, "https://cdn.example.com/a.jpg", is_primary=True)
    b = _product(db_cursor, "Немає", slug="p-b")
    _image(db_cursor, b, "https://cdn.example.com/b.jpg", is_primary=True)
    db_cursor.execute(
        "UPDATE products SET stock_status='out_of_stock' WHERE id=%s", (b,)
    )
    exported = {int(i["id"]) for i in _items(db_cursor)["items"]}
    assert a in exported
    assert b not in exported
    assert _items(db_cursor)["items"][0]["availability"] == "in stock"


def test_backorder_product_is_excluded(db_cursor):
    pid = _product(db_cursor, "Під замовлення", slug="p-backorder")
    _image(db_cursor, pid, "https://cdn.example.com/bo.jpg", is_primary=True)
    db_cursor.execute(
        "UPDATE products SET stock_status='backorder' WHERE id=%s", (pid,)
    )
    assert pid not in {int(i["id"]) for i in _items(db_cursor)["items"]}


def test_in_stock_with_zero_qty_is_still_exported(db_cursor):
    """DC-Link pattern: ``stock_qty=0`` but ``in_stock`` stays eligible."""
    pid = _product(db_cursor, "Нуль qty in_stock", slug="p-zero-qty")
    _image(db_cursor, pid, "https://cdn.example.com/zq.jpg", is_primary=True)
    db_cursor.execute(
        "UPDATE products SET stock_qty=0, stock_status='in_stock' WHERE id=%s",
        (pid,),
    )
    exported = {int(i["id"]) for i in _items(db_cursor)["items"]}
    assert pid in exported


# ── price ──────────────────────────────────────────────────────────────────

def test_price_is_storefront_price_without_markup(db_cursor):
    pid = _product(db_cursor, "Ціновий", price=123456)
    _image(db_cursor, pid, "https://cdn.example.com/p.jpg", is_primary=True)
    item = _items(db_cursor)["items"][0]
    assert item["price"] == "1234.56 UAH"
    assert item["price_value"] == 1234.56


# ── images: real urls, ordering, no N+1 ────────────────────────────────────

def test_images_use_real_product_image_urls_in_catalogue_order(db_cursor):
    pid = _product(db_cursor, "Багато картинок")
    # Inserted "out of order": the primary is inserted last on purpose.
    _image(db_cursor, pid, "https://cdn.example.com/third.jpg", sort_order=3)
    _image(db_cursor, pid, "https://cdn.example.com/first.jpg", sort_order=1)
    _image(db_cursor, pid, "https://cdn.example.com/second.jpg", sort_order=2)
    _image(db_cursor, pid, "https://cdn.example.com/main.jpg",
           sort_order=9, is_primary=True)
    item = _items(db_cursor)["items"][0]
    assert item["image_link"] == "https://cdn.example.com/main.jpg"
    assert item["additional_image_links"] == [
        "https://cdn.example.com/first.jpg",
        "https://cdn.example.com/second.jpg",
        "https://cdn.example.com/third.jpg",
    ]


def test_suppressed_image_never_reaches_the_feed(db_cursor):
    pid = _product(db_cursor, "Із прихованою")
    _image(db_cursor, pid, "https://cdn.example.com/hidden.jpg",
           is_primary=True, is_suppressed=True)
    _image(db_cursor, pid, "https://cdn.example.com/kept.jpg", sort_order=2)
    item = _items(db_cursor)["items"][0]
    assert item["image_link"] == "https://cdn.example.com/kept.jpg"
    assert "hidden.jpg" not in str(item)


def test_no_fabricated_media_path_anywhere(db_cursor):
    pid = _product(db_cursor, "Картинка")
    _image(db_cursor, pid, "https://cdn.example.com/x.jpg", is_primary=True)
    raw = _build_xml(_items(db_cursor)["items"], SITE).decode("utf-8")
    assert "/media/products/" not in raw


def test_image_load_is_batched_not_n_plus_one(db_cursor):
    for i in range(6):
        pid = _product(db_cursor, "Батч %d" % i, slug="p-batch-%d" % i)
        _image(db_cursor, pid, "https://cdn.example.com/b%d.jpg" % i)
    channel_id = _google_channel_id(db_cursor)

    from app.channels.google.export import _ELIGIBLE_SQL, _load_images

    db_cursor.execute(_ELIGIBLE_SQL)
    ids = [r["id"] for r in db_cursor.fetchall()]

    class _Counting:
        def __init__(self, cur):
            self._cur = cur
            self.statements = []

        def execute(self, sql, params=None):
            self.statements.append(" ".join(sql.split()))
            return self._cur.execute(sql, params)

        def fetchall(self):
            return self._cur.fetchall()

    counting = _Counting(db_cursor)
    images = _load_images(counting, ids)
    assert len(images) == 6
    assert len(counting.statements) == 1, counting.statements


# ── brand ──────────────────────────────────────────────────────────────────

def test_brand_is_resolved_from_the_brands_table(db_cursor):
    brand_id = _brand(db_cursor, "ТестБренд")
    with_brand = _product(db_cursor, "З брендом", brand_id=brand_id)
    _image(db_cursor, with_brand, "https://cdn.example.com/br.jpg", is_primary=True)
    without = _product(db_cursor, "Без бренду", slug="p-nobrand")
    _image(db_cursor, without, "https://cdn.example.com/nb.jpg", is_primary=True)

    by_id = {int(i["id"]): i for i in _items(db_cursor)["items"]}
    assert by_id[with_brand]["brand"] == "ТестБренд"
    assert "brand" not in by_id[without]


# ── product_type from the internal category tree ───────────────────────────

def test_product_type_uses_the_full_internal_category_path(db_cursor):
    root = _category(db_cursor, "Головна")
    mid = _category(db_cursor, "Середня", parent_id=root)
    leaf = _category(db_cursor, "Листова", parent_id=mid)
    pid = _product(db_cursor, "В категорії")
    _image(db_cursor, pid, "https://cdn.example.com/c.jpg", is_primary=True)
    db_cursor.execute(
        "INSERT INTO product_categories (product_id, category_id,"
        " created_at, updated_at) VALUES (%s, %s, NOW(), NOW())", (pid, leaf),
    )
    item = _items(db_cursor)["items"][0]
    assert item["product_type"] == "Головна > Середня > Листова"


# ── google_product_category via the EXISTING mapping tables ────────────────

def test_google_product_category_comes_from_channel_category_mappings(db_cursor):
    channel_id = _google_channel_id(db_cursor)
    internal = _category(db_cursor, "Внутрішня")
    pid = _product(db_cursor, "Маплений")
    _image(db_cursor, pid, "https://cdn.example.com/g.jpg", is_primary=True)
    db_cursor.execute(
        "INSERT INTO product_categories (product_id, category_id,"
        " created_at, updated_at) VALUES (%s, %s, NOW(), NOW())", (pid, internal),
    )
    # Import a tiny taxonomy, then accept a mapping through the shared table.
    upsert_taxonomy(db_cursor, channel_id,
                    [("2271", "Computers", "Electronics > Computers")])
    db_cursor.execute(
        """INSERT INTO channel_category_mappings
               (channel_id, internal_category_id, external_category_id,
                external_category_name, status, source, created_at, updated_at)
           VALUES (%s, %s, '2271', 'Computers', 'accepted', 'manual', NOW(), NOW())""",
        (channel_id, internal),
    )
    item = export_items(db_cursor, channel_id, site_url=SITE)["items"][0]
    assert item["google_product_category"] == "Electronics > Computers"


def test_unmapped_category_simply_omits_google_product_category(db_cursor):
    pid = _product(db_cursor, "Без мапінгу")
    _image(db_cursor, pid, "https://cdn.example.com/u.jpg", is_primary=True)
    item = _items(db_cursor)["items"][0]
    assert "google_product_category" not in item
    # ...and that is only a warning, never a blocker.
    assert item["identifier_exists"] == "NO"


def test_rejected_mapping_is_not_used(db_cursor):
    channel_id = _google_channel_id(db_cursor)
    internal = _category(db_cursor, "Відхилена")
    pid = _product(db_cursor, "Відхилений мапінг")
    _image(db_cursor, pid, "https://cdn.example.com/r.jpg", is_primary=True)
    db_cursor.execute(
        "INSERT INTO product_categories (product_id, category_id,"
        " created_at, updated_at) VALUES (%s, %s, NOW(), NOW())", (pid, internal),
    )
    upsert_taxonomy(db_cursor, channel_id,
                    [("9999", "X", "Electronics > X")])
    db_cursor.execute(
        """INSERT INTO channel_category_mappings
               (channel_id, internal_category_id, external_category_id,
                external_category_name, status, source, created_at, updated_at)
           VALUES (%s, %s, '9999', 'X', 'rejected', 'manual', NOW(), NOW())""",
        (channel_id, internal),
    )
    item = export_items(db_cursor, channel_id, site_url=SITE)["items"][0]
    assert "google_product_category" not in item


# ── identifiers ────────────────────────────────────────────────────────────

def test_valid_barcode_becomes_a_gtin(db_cursor):
    pid = _product(db_cursor, "З EAN")
    _image(db_cursor, pid, "https://cdn.example.com/e.jpg", is_primary=True)
    db_cursor.execute("UPDATE products SET barcode=%s WHERE id=%s",
                      ("4006381333931", pid))
    item = _items(db_cursor)["items"][0]
    assert item["gtin"] == "4006381333931"
    assert "identifier_exists" not in item


def test_invalid_barcode_never_becomes_a_gtin(db_cursor):
    pid = _product(db_cursor, "З битим штрихкодом")
    _image(db_cursor, pid, "https://cdn.example.com/f.jpg", is_primary=True)
    db_cursor.execute("UPDATE products SET barcode=%s WHERE id=%s",
                      ("1234567890123", pid))
    item = _items(db_cursor)["items"][0]
    assert "gtin" not in item
    assert item["identifier_exists"] == "NO"


# ── diagnostics + end-to-end render ───────────────────────────────────────

def test_diagnostics_report_the_full_selection_funnel(db_cursor):
    ok = _product(db_cursor, "Добрий")
    _image(db_cursor, ok, "https://cdn.example.com/ok.jpg", is_primary=True)
    hidden = _product(db_cursor, "Прихований", status="HIDDEN", slug="p-h")
    _image(db_cursor, hidden, "https://cdn.example.com/h.jpg", is_primary=True)

    stats = _items(db_cursor)["stats"]
    for key in ("catalog_total", "eligible", "exported", "skipped",
                "validation_errors", "warnings", "issues_by_code"):
        assert key in stats
    assert stats["exported"] == 1
    assert stats["eligible"] >= 1
    assert stats["catalog_total"] > stats["eligible"]


def test_end_to_end_render_of_a_real_database_product(db_cursor):
    """DB rows -> exporter -> RSS 2.0 bytes, with the real namespace."""
    brand_id = _brand(db_cursor, "Asus")
    pid = _product(db_cursor, "Ноутбук <b>Pro</b> & Ultra",
                   description="<p>Опис &amp; тест</p>", brand_id=brand_id)
    _image(db_cursor, pid, "https://cdn.example.com/m.jpg", is_primary=True)
    _image(db_cursor, pid, "https://cdn.example.com/m2.jpg", sort_order=1)

    result = _items(db_cursor)
    raw = _build_xml(result["items"], SITE).decode("utf-8")
    item = fromstring(raw).find(".//item")

    assert item.find(NS + "id").text == str(pid)
    assert item.find("title").text == "Ноутбук Pro & Ultra"
    assert item.find("description").text == "Опис & тест"
    assert item.find("link").text.startswith(SITE + "/product/")
    assert item.find(NS + "image_link").text == "https://cdn.example.com/m.jpg"
    assert item.find(NS + "additional_image_link").text == (
        "https://cdn.example.com/m2.jpg"
    )
    assert item.find(NS + "price").text == "199.53 UAH"
    assert item.find(NS + "availability").text == "in stock"
    assert item.find(NS + "condition").text == "new"
    assert item.find(NS + "brand").text == "Asus"
    assert item.find(NS + "identifier_exists").text == "NO"


# ── taxonomy parsing ───────────────────────────────────────────────────────

def test_taxonomy_parser_reads_the_google_text_format():
    rows, skipped = parse_taxonomy_lines([
        "2271\tElectronics > Computers",
        "2781\tElectronics > Computers > Monitors",
        "7722\tApparel & Accessories > Shoes",
        "",
        "# a comment",
        "not-a-number\tBroken",
        "123",
    ])
    assert skipped == 2
    assert ("2271", "Computers", "Electronics > Computers") in rows
    # An ampersand in a taxonomy name is preserved verbatim.
    assert any(r[1] == "Shoes" and "&" in r[2] for r in rows)


def test_taxonomy_upsert_is_idempotent(db_cursor):
    channel_id = _google_channel_id(db_cursor)
    rows = [("2271", "Computers", "Electronics > Computers")]
    first = upsert_taxonomy(db_cursor, channel_id, rows)
    second = upsert_taxonomy(db_cursor, channel_id, rows)
    assert first["created"] == 1 and first["updated"] == 0
    assert second["created"] == 0 and second["updated"] == 1
    db_cursor.execute(
        "SELECT count(*) c FROM channel_external_categories WHERE channel_id=%s",
        (channel_id,),
    )
    assert db_cursor.fetchone()["c"] == 1
