"""Root-category artwork: public API, admin writes, backfill, media refs."""

from __future__ import annotations

import uuid
from importlib.machinery import SourceFileLoader
from pathlib import Path

from app.api.admin import categories as categories_api
from app.services.media_lifecycle import media_url_is_shared

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "migrations" / "versions" / "077_category_images.py"
PUBLIC_DIR = ROOT / "frontend" / "public" / "images" / "categories"

EXPECTED_SLUGS = (
    "avtotovary",
    "audio-foto-video",
    "dzherela-zhyvlennya",
    "dim-dacha-ta-sad",
    "dozvillya-navchannya-rozvitok",
    "instrumenty-y-avtotovari",
    "inshe",
    "kompyutery",
    "krasa-ta-zdorovya",
    "merezheve-obladnannya",
    "ofisna-tekhnika",
    "sistema-bezpeki",
    "smart-gadzhety-ta-elektrotransport",
    "sport-turizm-aktivniy-vidpochinok",
    "tb-audio-ta-video",
    "televizory-ta-multimedia",
    "telefoniya",
    "teknika-dlya-domu",
    "teknika-dlya-kuchni",
    "tovari-dlya-ditey",
    "utsinka",
)


def _migration():
    return SourceFileLoader("m077_category_images", str(MIGRATION)).load_module()


def _psycopg_sql(sql: str) -> str:
    return (
        sql.replace(":image", "%(image)s")
        .replace(":slug", "%(slug)s")
        .replace(":static_prefix", "%(static_prefix)s")
    )


def test_migration_covers_all_root_slugs_and_webp_files():
    mod = _migration()
    assert tuple(mod.CATEGORY_IMAGE_SLUGS) == EXPECTED_SLUGS
    assert len(mod.CATEGORY_IMAGE_SLUGS) == 21
    assert mod.DEFAULT_IMAGE_EXT == "webp"
    for slug in EXPECTED_SLUGS:
        path = PUBLIC_DIR / f"{slug}.webp"
        assert path.is_file(), f"missing {path}"
        assert path.stat().st_size > 4000, f"{path} is too small to be a photo"
        assert not (PUBLIC_DIR / f"{slug}.svg").exists()


def test_backfill_assigns_defaults_and_preserves_custom_media(db_cursor):
    mod = _migration()
    token = uuid.uuid4().hex[:8]
    assign_sql = _psycopg_sql(mod.ASSIGN_SQL)
    clear_sql = _psycopg_sql(mod.CLEAR_SQL)

    def insert(slug, image):
        db_cursor.execute(
            """INSERT INTO categories (name, slug, parent_id, is_active, sort_order,
                                       image, created_at, updated_at)
               VALUES (%s, %s, NULL, TRUE, 0, %s, NOW(), NOW()) RETURNING id""",
            (f"Cat {token} {slug}", slug, image),
        )
        return db_cursor.fetchone()["id"]

    empty_slug = f"empty-{token}"
    svg_slug = f"svg-{token}"
    custom_slug = f"custom-{token}"
    child_slug = f"child-{token}"
    empty_id = insert(empty_slug, None)
    svg_id = insert(svg_slug, "/images/categories/old.svg")
    custom_id = insert(custom_slug, "/media/custom-uploads/products/keep.webp")
    db_cursor.execute(
        """INSERT INTO categories (name, slug, parent_id, is_active, sort_order,
                                   image, created_at, updated_at)
           VALUES (%s, %s, %s, TRUE, 0, %s, NOW(), NOW()) RETURNING id""",
        (f"Child {token}", child_slug, empty_id, None),
    )
    child_id = db_cursor.fetchone()["id"]

    for slug in (empty_slug, svg_slug, custom_slug, child_slug):
        db_cursor.execute(
            assign_sql,
            {
                "image": mod.default_image_url(slug),
                "slug": slug,
                "static_prefix": mod.STATIC_PREFIX,
            },
        )

    db_cursor.execute("SELECT image FROM categories WHERE id=%s", (empty_id,))
    assert db_cursor.fetchone()["image"] == mod.default_image_url(empty_slug)
    db_cursor.execute("SELECT image FROM categories WHERE id=%s", (svg_id,))
    assert db_cursor.fetchone()["image"] == mod.default_image_url(svg_slug)
    db_cursor.execute("SELECT image FROM categories WHERE id=%s", (custom_id,))
    assert db_cursor.fetchone()["image"] == "/media/custom-uploads/products/keep.webp"
    db_cursor.execute("SELECT image FROM categories WHERE id=%s", (child_id,))
    assert db_cursor.fetchone()["image"] is None

    for slug in (empty_slug, svg_slug, custom_slug):
        db_cursor.execute(
            clear_sql,
            {"slug": slug, "static_prefix": mod.STATIC_PREFIX},
        )
    db_cursor.execute("SELECT image FROM categories WHERE id=%s", (empty_id,))
    assert db_cursor.fetchone()["image"] is None
    db_cursor.execute("SELECT image FROM categories WHERE id=%s", (custom_id,))
    assert db_cursor.fetchone()["image"] == "/media/custom-uploads/products/keep.webp"


def test_admin_update_persists_and_clears_image(db_cursor, monkeypatch):
    token = uuid.uuid4().hex[:8]
    slug = f"admin-img-{token}"
    db_cursor.execute(
        """INSERT INTO categories (name, slug, parent_id, is_active, sort_order,
                                   created_at, updated_at)
           VALUES (%s, %s, NULL, TRUE, 0, NOW(), NOW()) RETURNING id""",
        (f"Admin img {token}", slug),
    )
    cid = db_cursor.fetchone()["id"]
    conn = db_cursor.connection

    class _NoCloseConn:
        def __init__(self, inner):
            self._inner = inner

        def close(self):
            return None

        def __getattr__(self, name):
            return getattr(self._inner, name)

    monkeypatch.setattr(
        categories_api, "admin_cursor", lambda: (_NoCloseConn(conn), db_cursor)
    )

    body = categories_api.CategoryIn(
        name=f"Admin img {token}",
        image="/images/categories/kompyutery.webp",
    )
    result = categories_api.update_category(cid, body, user={"id": 1})
    assert result["ok"] is True
    db_cursor.execute("SELECT image FROM categories WHERE id=%s", (cid,))
    assert db_cursor.fetchone()["image"] == "/images/categories/kompyutery.webp"

    listed = categories_api.list_categories(user={"id": 1})
    match = next(row for row in listed["items"] if row["id"] == cid)
    assert match["image"] == "/images/categories/kompyutery.webp"

    cleared = categories_api.CategoryIn(name=f"Admin img {token}", image="")
    categories_api.update_category(cid, cleared, user={"id": 1})
    db_cursor.execute("SELECT image FROM categories WHERE id=%s", (cid,))
    assert db_cursor.fetchone()["image"] is None


def test_category_media_is_not_an_orphan(db_cursor, tmp_path, monkeypatch):
    from app.api.admin import media as media_api
    from app.core import config
    from app.core.config import get_settings
    import app.services.media_lifecycle as ml

    root = tmp_path / "media"
    (root / "custom-uploads" / "products").mkdir(parents=True)
    monkeypatch.setenv("PRODUCT_IMAGES_STORAGE_PATH", str(root))
    get_settings.cache_clear()
    fresh = get_settings()
    monkeypatch.setattr(config, "settings", fresh)
    monkeypatch.setattr(ml, "settings", fresh)
    monkeypatch.setattr(media_api, "settings", fresh)

    url = f"/media/custom-uploads/products/cat-{uuid.uuid4().hex[:8]}.webp"
    rel = url.replace("/media/", "")
    (root / rel).write_bytes(b"webp-bytes")
    db_cursor.execute(
        """INSERT INTO media_files
               (filename, storage_path, url, mime_type, size_bytes, created_at, updated_at)
           VALUES (%s, %s, %s, 'image/webp', 10, NOW(), NOW()) RETURNING id""",
        (Path(rel).name, rel, url),
    )
    db_cursor.execute(
        """INSERT INTO categories (name, slug, parent_id, is_active, sort_order,
                                   image, created_at, updated_at)
           VALUES (%s, %s, NULL, TRUE, 0, %s, NOW(), NOW())""",
        (f"Media cat {uuid.uuid4().hex[:8]}", f"media-cat-{uuid.uuid4().hex[:8]}", url),
    )
    assert media_url_is_shared(db_cursor, url) is True
    from app.services.media_lifecycle import find_orphan_media_candidates

    urls = {row["url"] for row in find_orphan_media_candidates(db_cursor)}
    assert url not in urls
