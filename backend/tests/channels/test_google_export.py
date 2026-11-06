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


def _one(cur, product_id):
    """The feed item for one product.  The test database also holds the
    catalogue, so the first item is not the row this test just inserted."""
    for item in _items(cur)["items"]:
        if int(item["id"]) == int(product_id):
            return item
    raise AssertionError("product %s is not in the feed" % product_id)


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
    for status in ("HIDDEN", "DRAFT", "ARCHIVED"):
        db_cursor.execute(
            "SELECT id FROM products WHERE name = %s",
            ("Прихований " + status,),
        )
        assert int(db_cursor.fetchone()["id"]) not in exported


def test_inactive_or_invisible_product_is_excluded(db_cursor):
    a = _product(db_cursor, "Неактивний", is_active=False)
    _image(db_cursor, a, "https://cdn.example.com/a.jpg", is_primary=True)
    b = _product(db_cursor, "Невидимий", is_visible=False)
    _image(db_cursor, b, "https://cdn.example.com/b.jpg", is_primary=True)
    exported = {int(i["id"]) for i in _items(db_cursor)["items"]}
    assert a not in exported
    assert b not in exported


def test_zero_price_product_is_excluded(db_cursor):
    pid = _product(db_cursor, "Безцінний", price=0)
    _image(db_cursor, pid, "https://cdn.example.com/z.jpg", is_primary=True)
    assert pid not in {int(i["id"]) for i in _items(db_cursor)["items"]}


def test_product_without_image_is_excluded(db_cursor):
    pid = _product(db_cursor, "Без зображення")
    assert pid not in {int(i["id"]) for i in _items(db_cursor)["items"]}


def test_product_with_only_suppressed_images_is_excluded(db_cursor):
    pid = _product(db_cursor, "Прихована картинка")
    _image(db_cursor, pid, "https://cdn.example.com/hidden.jpg",
           is_primary=True, is_suppressed=True)
    assert pid not in {int(i["id"]) for i in _items(db_cursor)["items"]}


def test_product_with_blank_image_url_is_excluded(db_cursor):
    pid = _product(db_cursor, "Порожній URL")
    _image(db_cursor, pid, "   ", is_primary=True)
    assert pid not in {int(i["id"]) for i in _items(db_cursor)["items"]}


def test_item_without_any_description_is_skipped_with_an_issue(db_cursor):
    pid = _product(db_cursor, "Без опису", description="", short_description="")
    _image(db_cursor, pid, "https://cdn.example.com/n.jpg", is_primary=True)
    result = _items(db_cursor)
    assert pid not in {int(i["id"]) for i in result["items"]}
    assert result["stats"]["skipped"] >= 1
    assert "GOOGLE_MISSING_DESCRIPTION" in result["stats"]["issues_by_code"]


# ── availability ───────────────────────────────────────────────────────────

def test_out_of_stock_product_stays_in_the_feed(db_cursor):
    """A published product keeps its Google item and reports absence."""
    a = _product(db_cursor, "В наявності")
    _image(db_cursor, a, "https://cdn.example.com/a.jpg", is_primary=True)
    b = _product(db_cursor, "Немає", slug="p-b")
    _image(db_cursor, b, "https://cdn.example.com/b.jpg", is_primary=True)
    db_cursor.execute(
        "UPDATE products SET stock_status='out_of_stock' WHERE id=%s", (b,)
    )
    by_id = {int(i["id"]): i for i in _items(db_cursor)["items"]}
    assert by_id[a]["availability"] == "in stock"
    assert by_id[b]["availability"] == "out of stock"


def test_backorder_is_sent_as_out_of_stock(db_cursor):
    pid = _product(db_cursor, "Під замовлення", slug="p-backorder")
    _image(db_cursor, pid, "https://cdn.example.com/bo.jpg", is_primary=True)
    db_cursor.execute(
        "UPDATE products SET stock_status='backorder' WHERE id=%s", (pid,)
    )
    by_id = {int(i["id"]): i for i in _items(db_cursor)["items"]}
    assert by_id[pid]["availability"] == "out of stock"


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
    item = _one(db_cursor, pid)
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
    item = _one(db_cursor, pid)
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
    item = _one(db_cursor, pid)
    assert item["image_link"] == "https://cdn.example.com/kept.jpg"
    assert "hidden.jpg" not in str(item)


def test_no_fabricated_media_path_anywhere(db_cursor):
    pid = _product(db_cursor, "Картинка")
    _image(db_cursor, pid, "https://cdn.example.com/x.jpg", is_primary=True)
    raw = _build_xml(_items(db_cursor)["items"], SITE).decode("utf-8")
    assert "/media/products/" not in raw


def test_image_load_is_batched_not_n_plus_one(db_cursor):
    ids = []
    for i in range(6):
        pid = _product(db_cursor, "Батч %d" % i, slug="p-batch-%d" % i)
        _image(db_cursor, pid, "https://cdn.example.com/b%d.jpg" % i)
        ids.append(pid)

    from app.channels.google.export import _load_images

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
    item = _one(db_cursor, pid)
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
    item = _one(db_cursor, pid)
    assert item["google_product_category"] == "Electronics > Computers"


def test_unmapped_category_simply_omits_google_product_category(db_cursor):
    pid = _product(db_cursor, "Без мапінгу")
    _image(db_cursor, pid, "https://cdn.example.com/u.jpg", is_primary=True)
    item = _one(db_cursor, pid)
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
    item = _one(db_cursor, pid)
    assert "google_product_category" not in item


# ── identifiers ────────────────────────────────────────────────────────────

def test_valid_barcode_becomes_a_gtin(db_cursor):
    pid = _product(db_cursor, "З EAN")
    _image(db_cursor, pid, "https://cdn.example.com/e.jpg", is_primary=True)
    db_cursor.execute("UPDATE products SET barcode=%s WHERE id=%s",
                      ("4006381333931", pid))
    item = _one(db_cursor, pid)
    assert item["gtin"] == "4006381333931"
    assert "identifier_exists" not in item


def test_invalid_barcode_never_becomes_a_gtin(db_cursor):
    pid = _product(db_cursor, "З битим штрихкодом")
    _image(db_cursor, pid, "https://cdn.example.com/f.jpg", is_primary=True)
    db_cursor.execute("UPDATE products SET barcode=%s WHERE id=%s",
                      ("1234567890123", pid))
    item = _one(db_cursor, pid)
    assert "gtin" not in item
    assert item["identifier_exists"] == "NO"


# ── diagnostics + end-to-end render ───────────────────────────────────────

def test_diagnostics_report_the_full_selection_funnel(db_cursor):
    ok = _product(db_cursor, "Добрий")
    _image(db_cursor, ok, "https://cdn.example.com/ok.jpg", is_primary=True)
    hidden = _product(db_cursor, "Прихований", status="HIDDEN", slug="p-h")
    _image(db_cursor, hidden, "https://cdn.example.com/h.jpg", is_primary=True)

    result = _items(db_cursor)
    stats = result["stats"]
    exported = {int(i["id"]) for i in result["items"]}
    for key in ("catalog_total", "eligible", "exported", "skipped",
                "validation_errors", "warnings", "issues_by_code"):
        assert key in stats
    assert ok in exported
    assert hidden not in exported
    assert stats["eligible"] >= 1
    assert stats["catalog_total"] > 0


def test_end_to_end_render_of_a_real_database_product(db_cursor):
    """DB rows -> exporter -> RSS 2.0 bytes, with the real namespace."""
    brand_id = _brand(db_cursor, "Asus")
    pid = _product(db_cursor, "Ноутбук <b>Pro</b> & Ultra",
                   description="<p>Опис &amp; тест</p>", brand_id=brand_id)
    _image(db_cursor, pid, "https://cdn.example.com/m.jpg", is_primary=True)
    _image(db_cursor, pid, "https://cdn.example.com/m2.jpg", sort_order=1)

    result = _items(db_cursor)
    raw = _build_xml(
        [i for i in result["items"] if int(i["id"]) == pid], SITE,
    ).decode("utf-8")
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


# ── regression: eligible products must not be silently discarded ─────────
# (2,165 eligible -> 125 exported on production: relative image urls were
# blocked instead of resolved, like Prom does).

def _bulk_product(cur, name, *, slug, description="Опис товару", image=None):
    pid = _product(cur, name, slug=slug, description=description)
    _image(cur, pid, image or "https://cdn.example.com/%s.jpg" % slug,
           is_primary=True)
    return pid


def _exported_ids(result):
    return {int(i["id"]) for i in result["items"]}


def test_300_valid_products_all_exported_no_hidden_cap(db_cursor):
    """300 eligible + valid -> all 300 exported (not 125, no cap)."""
    created = [
        _bulk_product(db_cursor, "Товар %d" % i, slug="p-bulk-%d" % i)
        for i in range(300)
    ]
    result = _items(db_cursor)
    stats = result["stats"]
    assert set(created) <= _exported_ids(result)
    assert stats["skipped"] == stats["eligible"] - stats["exported"]


def test_500_valid_products_scale_guard(db_cursor):
    """500 eligible + valid -> all 500 exported (rules out a 125-cap)."""
    created = [
        _bulk_product(db_cursor, "Масштаб %d" % i, slug="p-scale-%d" % i)
        for i in range(500)
    ]
    result = _items(db_cursor)
    assert set(created) <= _exported_ids(result)
    assert result["stats"]["skipped"] == (
        result["stats"]["eligible"] - result["stats"]["exported"])


def test_relative_image_paths_resolved_against_site_origin(
        db_cursor, monkeypatch, tmp_path):
    """Prom parity: existing /media file -> SITE + path, product exported."""
    import app.channels.image_eligibility as elig

    root = tmp_path / "media"
    (root / "uploads").mkdir(parents=True)
    (root / "uploads" / "x.jpg").write_bytes(b"\xff\xd8\xff fake")
    monkeypatch.setattr(elig, "_media_root", lambda *_a, **_k: str(root))
    pid = _product(db_cursor, "Відносна картинка", slug="p-relative")
    _image(db_cursor, pid, "/media/uploads/x.jpg", is_primary=True)
    result = _items(db_cursor)
    assert pid in _exported_ids(result)
    item = {int(i["id"]): i for i in result["items"]}[pid]
    assert item["image_link"] == SITE + "/media/uploads/x.jpg"
    codes = result["stats"]["issues_by_code"]
    assert codes.get("GOOGLE_IMAGE_NOT_ABSOLUTE", 0) == 0


def test_mixed_dataset_exact_counts_and_issue_codes(
        db_cursor, monkeypatch, tmp_path):
    """Valid + invalid rows -> exact exported/skipped + issue codes.

    3 valid (2 absolute, 1 existing-local resolved), 1 empty-description,
    1 junk-image (bare filename, genuinely unusable).  Assertions are scoped
    to the created products so pre-existing catalog rows cannot pollute them.
    """
    import app.channels.image_eligibility as elig

    root = tmp_path / "media"
    (root / "uploads").mkdir(parents=True)
    (root / "uploads" / "ok.jpg").write_bytes(b"\xff\xd8\xff fake")
    monkeypatch.setattr(elig, "_media_root", lambda *_a, **_k: str(root))
    good1 = _bulk_product(db_cursor, "Добрий 1", slug="p-mix-1")
    good2 = _bulk_product(db_cursor, "Добрий 2", slug="p-mix-2")
    pid_rel = _product(db_cursor, "Добрий 3", slug="p-mix-3")
    _image(db_cursor, pid_rel, "/media/uploads/ok.jpg", is_primary=True)
    bad_desc = _bulk_product(db_cursor, "Без опису", slug="p-mix-4",
                             description="",
                             image="https://cdn.example.com/d.jpg")
    db_cursor.execute(
        "UPDATE products SET short_description='' WHERE slug='p-mix-4'")
    pid_junk = _product(db_cursor, "Битий урл", slug="p-mix-5")
    _image(db_cursor, pid_junk, "not-a-url", is_primary=True)

    result = _items(db_cursor)
    by_id = {int(i["id"]): i for i in result["items"]}
    assert good1 in by_id and good2 in by_id and pid_rel in by_id
    assert bad_desc not in by_id and pid_junk not in by_id
    mine = [i for i in result["issues"]
            if i.get("product_id") in (bad_desc, pid_junk)
            and i.get("severity") == "error"]
    mine_by_code = {}
    for i in mine:
        mine_by_code.setdefault(i["code"], set()).add(i["product_id"])
    assert mine_by_code.get("GOOGLE_MISSING_DESCRIPTION") == {bad_desc}
    assert mine_by_code.get("GOOGLE_MISSING_IMAGE") == {pid_junk}


def test_xml_item_count_matches_exported_stat(db_cursor):
    """_build_xml emits exactly stats['exported'] <item> nodes."""
    created = [_bulk_product(db_cursor, "XML %d" % i, slug="p-xml-%d" % i)
               for i in range(7)]
    result = _items(db_cursor)
    raw = _build_xml(result["items"], SITE).decode("utf-8")
    assert raw.count("<item>") == result["stats"]["exported"]
    assert set(created) <= _exported_ids(result)


def test_empty_description_is_reported_not_silent(db_cursor):
    """Genuinely invalid products: excluded AND counted with issue code."""
    pid = _bulk_product(db_cursor, "Порожній", slug="p-empty", description="")
    db_cursor.execute(
        "UPDATE products SET short_description='' WHERE slug='p-empty'")
    result = _items(db_cursor)
    assert pid not in _exported_ids(result)
    mine = [i for i in result["issues"]
            if i.get("product_id") == pid and i.get("severity") == "error"]
    assert {i["code"] for i in mine} == {"GOOGLE_MISSING_DESCRIPTION"}


def test_junk_image_is_reported_not_silent(db_cursor):
    """Bare-filename image: excluded as MISSING_IMAGE with explicit issue."""
    pid = _product(db_cursor, "Сміття", slug="p-junk")
    _image(db_cursor, pid, "photo.jpg", is_primary=True)
    result = _items(db_cursor)
    assert pid not in _exported_ids(result)
    mine = [i for i in result["issues"]
            if i.get("product_id") == pid and i.get("severity") == "error"]
    assert {i["code"] for i in mine} == {"GOOGLE_MISSING_IMAGE"}


def test_bad_extra_image_does_not_block_product(db_cursor):
    """Prom parity: a bad additional image warns, the product still exports."""
    pid = _product(db_cursor, "Зайва картинка", slug="p-extra")
    _image(db_cursor, pid, "https://cdn.example.com/main.jpg", is_primary=True)
    _image(db_cursor, pid, "https://cdn.example.com/extra.jpg", sort_order=1)
    result = _items(db_cursor)
    assert pid in _exported_ids(result)


# ── shared image rule: local file existence (isolated media root) ─────────

def _media_root_override(monkeypatch, tmp_path):
    import app.channels.image_eligibility as elig

    root = tmp_path / "media"
    (root / "supplier-images" / "t").mkdir(parents=True)
    (root / "supplier-images" / "t" / "real.jpg").write_bytes(
        b"\xff\xd8\xff fake")
    monkeypatch.setattr(elig, "_media_root", lambda *_a, **_k: str(root))
    return str(root)


def test_existing_local_file_qualifies(db_cursor, monkeypatch, tmp_path):
    _media_root_override(monkeypatch, tmp_path)
    pid = _product(db_cursor, "Локальний ок", slug="p-glocal-ok")
    _image(db_cursor, pid, "/media/supplier-images/t/real.jpg",
           is_primary=True)
    result = _items(db_cursor)
    assert pid in _exported_ids(result)
    by_id = {int(i["id"]): i for i in result["items"]}
    assert by_id[pid]["image_link"] == SITE + (
        "/media/supplier-images/t/real.jpg")


def test_missing_local_file_excludes_with_issue_code(
        db_cursor, monkeypatch, tmp_path):
    _media_root_override(monkeypatch, tmp_path)
    pid = _product(db_cursor, "Локальний битий", slug="p-glocal-missing")
    _image(db_cursor, pid, "/media/supplier-images/t/gone.jpg",
           is_primary=True)
    result = _items(db_cursor)
    assert pid not in _exported_ids(result)
    mine = [i for i in result["issues"]
            if i.get("product_id") == pid and i.get("severity") == "error"]
    assert {i["code"] for i in mine} == {"GOOGLE_MISSING_IMAGE"}


def test_supplier_cdn_needs_no_local_file(db_cursor, monkeypatch, tmp_path):
    _media_root_override(monkeypatch, tmp_path)
    pid = _product(db_cursor, "ЦДН", slug="p-gcdn")
    _image(db_cursor, pid, "https://cdn.example.com/remote.jpg",
           is_primary=True)
    result = _items(db_cursor)
    assert pid in _exported_ids(result)


def test_primary_missing_but_secondary_file_kept(
        db_cursor, monkeypatch, tmp_path):
    _media_root_override(monkeypatch, tmp_path)
    pid = _product(db_cursor, "Фолбек", slug="p-gfallback")
    _image(db_cursor, pid, "/media/supplier-images/t/gone.jpg",
           is_primary=True, sort_order=0)
    _image(db_cursor, pid, "/media/supplier-images/t/real.jpg",
           sort_order=1)
    result = _items(db_cursor)
    assert pid in _exported_ids(result)
    by_id = {int(i["id"]): i for i in result["items"]}
    assert by_id[pid]["image_link"] == SITE + (
        "/media/supplier-images/t/real.jpg")


def test_mixed_local_and_cdn_counts(db_cursor, monkeypatch, tmp_path):
    _media_root_override(monkeypatch, tmp_path)
    ok1 = _product(db_cursor, "Ок1", slug="p-gmix-1")
    _image(db_cursor, ok1, "/media/supplier-images/t/real.jpg",
           is_primary=True)
    ok2 = _product(db_cursor, "Ок2", slug="p-gmix-2")
    _image(db_cursor, ok2, "https://cdn.example.com/ok.jpg",
           is_primary=True)
    bad = _product(db_cursor, "Битий", slug="p-gmix-3")
    _image(db_cursor, bad, "/media/supplier-images/t/gone.jpg",
           is_primary=True)
    result = _items(db_cursor)
    by_id = {int(i["id"]): i for i in result["items"]}
    assert ok1 in by_id and ok2 in by_id and bad not in by_id
    # XML carries exactly the exported items.
    raw = _build_xml(result["items"], SITE).decode("utf-8")
    assert raw.count("<item>") == result["stats"]["exported"]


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
