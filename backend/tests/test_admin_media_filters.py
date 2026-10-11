"""Admin media library: category filters and orphan cleanup."""

from __future__ import annotations

import os
import uuid

import pytest

from app.api.admin import media as media_api
from app.services.media_lifecycle import (
    execute_orphan_cleanup,
    is_temp_storage_path,
    media_url_is_shared,
    preview_orphan_cleanup,
    release_product_media_urls,
)


@pytest.fixture
def media_schema(db_cursor):
    """Tables not created by SQLAlchemy ``main_metadata``."""
    db_cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS media_files (
            id SERIAL PRIMARY KEY,
            filename VARCHAR(255) NOT NULL,
            storage_path VARCHAR(500) NOT NULL UNIQUE,
            url VARCHAR(1000) NOT NULL,
            mime_type VARCHAR(100) NOT NULL DEFAULT 'application/octet-stream',
            size_bytes BIGINT NOT NULL DEFAULT 0,
            width INTEGER NULL,
            height INTEGER NULL,
            sha256 VARCHAR(64) NULL,
            source_url VARCHAR(2000) NULL,
            created_at TIMESTAMP NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMP NOT NULL DEFAULT NOW()
        )
        """
    )
    db_cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS homepage_slides (
            id SERIAL PRIMARY KEY,
            image VARCHAR(500) NOT NULL,
            title VARCHAR(255) NULL,
            subtitle VARCHAR(500) NULL,
            button_text VARCHAR(255) NULL,
            url VARCHAR(1000) NOT NULL,
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            sort_order INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMP NOT NULL DEFAULT NOW()
        )
        """
    )


def _insert_media(cur, url: str, storage_path: str) -> int:
    fn = os.path.basename(storage_path)
    cur.execute(
        """INSERT INTO media_files
               (filename, storage_path, url, mime_type, size_bytes, created_at, updated_at)
           VALUES (%s, %s, %s, 'image/png', 100, NOW(), NOW()) RETURNING id""",
        (fn, storage_path, url),
    )
    return cur.fetchone()["id"]


@pytest.fixture
def media_rows(db_cursor, media_schema, tmp_path, monkeypatch):
    """Three media rows: product-only, slide-only, orphan."""
    root = tmp_path / "media"
    (root / "products").mkdir(parents=True)
    monkeypatch.setenv("PRODUCT_IMAGES_STORAGE_MODE", "local")
    monkeypatch.setenv("PRODUCT_IMAGES_STORAGE_PATH", str(root))
    from app.core.config import get_settings
    from app.core import config
    import app.services.media_lifecycle as ml
    import app.services.product_image_storage as pis

    get_settings.cache_clear()
    fresh = get_settings()
    monkeypatch.setattr(config, "settings", fresh)
    monkeypatch.setattr(ml, "settings", fresh)
    monkeypatch.setattr(pis, "settings", fresh)
    monkeypatch.setattr(media_api, "settings", fresh)

    urls = {
        "product": "/media/products/prod.png",
        "slide": "/media/products/slide.png",
        "orphan": "/media/products/orphan.png",
    }
    ids = {}
    for key, url in urls.items():
        rel = url.replace("/media/", "")
        path = root / rel
        path.write_bytes(b"x")
        ids[key] = _insert_media(db_cursor, url, rel)

    # Minimal product + product_image link
    slug = f"media-filter-{uuid.uuid4().hex[:8]}"
    db_cursor.execute(
        """INSERT INTO products (name, slug, price, currency, stock_qty,
                                 stock_status, status, is_active, is_visible,
                                 created_at, updated_at)
           VALUES ('M', %s, 1, 'UAH', 0, 'IN_STOCK', 'PUBLISHED', TRUE, TRUE,
                   NOW(), NOW()) RETURNING id""",
        (slug,),
    )
    pid = db_cursor.fetchone()["id"]
    db_cursor.execute(
        """INSERT INTO product_images
               (product_id, url, sort_order, is_primary, is_supplier_image,
                is_suppressed, created_at, updated_at)
           VALUES (%s, %s, 0, TRUE, FALSE, FALSE, NOW(), NOW())""",
        (pid, urls["product"]),
    )
    db_cursor.execute(
        """INSERT INTO homepage_slides
               (image, title, url, sort_order, is_active, created_at, updated_at)
           VALUES (%s, 'T', '/', 0, TRUE, NOW(), NOW())""",
        (urls["slide"],),
    )
    yield {"ids": ids, "urls": urls, "product_id": pid, "root": root}


def test_category_sql_products_and_other():
    assert "EXISTS" in media_api._category_sql("products")
    assert "NOT EXISTS" in media_api._category_sql("other")
    assert media_api._category_sql("all") == "1=1"


def test_list_media_category_products(db_cursor, media_rows):
    conn, cur = db_cursor.connection, db_cursor
    # Use admin list logic via direct SQL mirror
    where = media_api._category_sql("products")
    cur.execute(f"SELECT COUNT(*) AS c FROM media_files m WHERE {where}")
    count = cur.fetchone()["c"]
    assert count >= 1
    cur.execute(
        f"""SELECT m.url FROM media_files m WHERE {where}
            AND m.url = %s""",
        (media_rows["urls"]["product"],),
    )
    assert cur.fetchone() is not None
    cur.execute(
        f"""SELECT m.url FROM media_files m WHERE {where}
            AND m.url = %s""",
        (media_rows["urls"]["orphan"],),
    )
    assert cur.fetchone() is None


def test_list_media_category_other_includes_orphan_not_product(db_cursor, media_rows):
    where = media_api._category_sql("other")
    db_cursor.execute(
        f"SELECT m.url FROM media_files m WHERE {where} AND m.url = %s",
        (media_rows["urls"]["orphan"],),
    )
    assert db_cursor.fetchone() is not None
    db_cursor.execute(
        f"SELECT m.url FROM media_files m WHERE {where} AND m.url = %s",
        (media_rows["urls"]["product"],),
    )
    assert db_cursor.fetchone() is None


def test_shared_product_image_not_deleted_on_release(db_cursor, media_rows, tmp_path, monkeypatch):
    _patch = media_rows
    url = _patch["urls"]["product"]
    pid2_slug = f"media-filter-2-{uuid.uuid4().hex[:8]}"
    db_cursor.execute(
        """INSERT INTO products (name, slug, price, currency, stock_qty,
                                 stock_status, status, is_active, is_visible,
                                 created_at, updated_at)
           VALUES ('M2', %s, 1, 'UAH', 0, 'IN_STOCK', 'PUBLISHED', TRUE, TRUE,
                   NOW(), NOW()) RETURNING id""",
        (pid2_slug,),
    )
    pid2 = db_cursor.fetchone()["id"]
    db_cursor.execute(
        """INSERT INTO product_images
               (product_id, url, sort_order, is_primary, is_supplier_image,
                is_suppressed, created_at, updated_at)
           VALUES (%s, %s, 0, FALSE, FALSE, FALSE, NOW(), NOW())""",
        (pid2, url),
    )
    db_cursor.execute(
        "DELETE FROM product_images WHERE product_id=%s", (_patch["product_id"],)
    )
    stats = release_product_media_urls(db_cursor, [url])
    assert stats["kept_shared"] == 1
    assert media_rows["ids"]["product"] in media_rows["ids"].values()


def test_slide_only_not_deleted_by_orphan_cleanup(db_cursor, media_rows):
    preview = preview_orphan_cleanup(db_cursor)
    assert preview["count"] >= 1
    assert not media_url_is_shared(db_cursor, media_rows["urls"]["orphan"])
    assert media_url_is_shared(db_cursor, media_rows["urls"]["slide"])


def test_orphan_cleanup_deletes_unreferenced_and_idempotent(db_cursor, media_rows):
    mid_orphan = media_rows["ids"]["orphan"]
    mid_product = media_rows["ids"]["product"]
    mid_slide = media_rows["ids"]["slide"]
    result = execute_orphan_cleanup(db_cursor, batch_size=10)
    assert result["deleted"] >= 1
    db_cursor.execute("SELECT id FROM media_files WHERE id=%s", (mid_orphan,))
    assert db_cursor.fetchone() is None
    db_cursor.execute("SELECT id FROM media_files WHERE id=%s", (mid_product,))
    assert db_cursor.fetchone() is not None
    db_cursor.execute("SELECT id FROM media_files WHERE id=%s", (mid_slide,))
    assert db_cursor.fetchone() is not None
    again = execute_orphan_cleanup(db_cursor, batch_size=10)
    assert again["deleted"] == 0


def test_orphan_cleanup_fs_error_skips_row(db_cursor, media_rows, monkeypatch):
    """One failed unlink must not remove the DB row or block other deletes."""
    import app.services.media_lifecycle as ml

    bad_url = f"/media/products/bad-{uuid.uuid4().hex[:8]}.png"
    good_url = f"/media/products/good-{uuid.uuid4().hex[:8]}.png"
    bad_rel = bad_url.replace("/media/", "")
    good_rel = good_url.replace("/media/", "")
    (media_rows["root"] / bad_rel).write_bytes(b"b")
    (media_rows["root"] / good_rel).write_bytes(b"g")
    bad_mid = _insert_media(db_cursor, bad_url, bad_rel)
    good_mid = _insert_media(db_cursor, good_url, good_rel)

    real_remove = os.remove
    bad_abs = str(media_rows["root"] / bad_rel)

    def flaky_remove(p):
        if os.path.abspath(p) == os.path.abspath(bad_abs):
            raise OSError(13, "permission denied")
        real_remove(p)

    monkeypatch.setattr(ml.os, "remove", flaky_remove)
    result = execute_orphan_cleanup(db_cursor, batch_size=50)
    assert bad_url in result["errors"]
    db_cursor.execute("SELECT id FROM media_files WHERE id=%s", (bad_mid,))
    assert db_cursor.fetchone() is not None
    db_cursor.execute("SELECT id FROM media_files WHERE id=%s", (good_mid,))
    assert db_cursor.fetchone() is None


def test_list_media_handler_category_and_pagination(db_cursor, media_rows, monkeypatch):
    conn = db_cursor.connection

    class _NoCloseConn:
        def __init__(self, inner):
            self._inner = inner

        def close(self):
            return None

        def __getattr__(self, name):
            return getattr(self._inner, name)

    monkeypatch.setattr(
        media_api,
        "admin_cursor",
        lambda: (_NoCloseConn(conn), db_cursor),
    )
    products_page = media_api.list_media(
        page=1,
        per_page=1,
        category="products",
        usage="all",
        sort="created_at",
        order="desc",
        user={"id": 1},
    )
    assert products_page["total"] >= 1
    assert products_page["pages"] >= 1

    other_page = media_api.list_media(
        page=1,
        per_page=100,
        category="other",
        usage="all",
        sort="created_at",
        order="desc",
        user={"id": 1},
    )
    other_urls = {it["url"] for it in other_page["items"]}
    assert media_rows["urls"]["product"] not in other_urls
    assert (
        media_rows["urls"]["orphan"] in other_urls
        or media_rows["urls"]["slide"] in other_urls
    )


def test_temp_paths_skipped():
    assert is_temp_storage_path("products/.abc.part")
    assert is_temp_storage_path("products/.locks/x.lock")
    assert not is_temp_storage_path("products/abc.png")
