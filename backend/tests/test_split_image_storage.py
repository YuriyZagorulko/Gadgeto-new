"""Split image storage: ``custom-uploads/`` (manual) vs ``supplier-images/``.

Covers the ``storage_path`` prefix discriminator that separates manual admin
uploads from supplier downloads without any new DB column, and guarantees the
two never share a physical file (dedup is scoped to the supplier tree).
"""

from __future__ import annotations

import hashlib
import os
import uuid

import pytest

from app.api.admin import media as media_api
from app.services import product_image_storage as pis
from app.services.product_image_storage import (
    CUSTOM_UPLOADS_PREFIX,
    SUPPLIER_IMAGES_PREFIX,
    _safe_supplier_code,
    download_and_store,
    lookup_by_sha256,
    lookup_by_source_url,
    supplier_rel_dir,
)

# Minimal 1x1 PNG
PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
    b"\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00\x01\x01\x01\x00"
    b"\x18\xdd\x8d\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)
PNG_SHA256 = hashlib.sha256(PNG_1X1).hexdigest()


@pytest.fixture
def split_media_root(db_cursor, tmp_path, monkeypatch):
    """Dedicated media root + schema for split-storage tests."""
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
    root = tmp_path / "media"
    root.mkdir()
    root_str = str(root)
    monkeypatch.setenv("PRODUCT_IMAGES_STORAGE_MODE", "local")
    monkeypatch.setenv("PRODUCT_IMAGES_STORAGE_PATH", root_str)
    monkeypatch.setenv("MEDIA_DIR", root_str)
    from app.core.config import get_settings
    from app.core import config
    import app.services.media_lifecycle as ml

    get_settings.cache_clear()
    fresh = get_settings()
    monkeypatch.setattr(config, "settings", fresh)
    monkeypatch.setattr(pis, "settings", fresh)
    monkeypatch.setattr(ml, "settings", fresh)
    monkeypatch.setattr(media_api, "settings", fresh)
    yield root
    get_settings.cache_clear()


def _fake_http_get(url, timeout, stream):
    from unittest.mock import MagicMock

    resp = MagicMock()
    resp.status_code = 200
    resp.url = url
    resp.close = MagicMock()

    def iter_content(chunk_size=65536):
        yield PNG_1X1

    resp.iter_content = iter_content
    return resp


def test_safe_supplier_code_sanitizes_traversal():
    assert _safe_supplier_code("ERC") == "erc"
    assert _safe_supplier_code("a/b..c") == "a-b-c"
    assert _safe_supplier_code(None) == "_unknown"
    assert _safe_supplier_code("   ") == "_unknown"
    assert _safe_supplier_code("../..") == "_unknown"


def test_supplier_rel_dir_uses_supplier_tree():
    assert supplier_rel_dir("dclink") == f"{SUPPLIER_IMAGES_PREFIX}/dclink"
    assert supplier_rel_dir(None).startswith(f"{SUPPLIER_IMAGES_PREFIX}/")


def test_manual_upload_lands_in_custom_uploads(split_media_root, db_cursor, monkeypatch):
    """save_upload() writes under custom-uploads/products/ with a /media/ URL."""

    class _NoCloseConn:
        def __init__(self, inner):
            self._inner = inner

        def close(self):
            return None

        def __getattr__(self, name):
            return getattr(self._inner, name)

    monkeypatch.setattr(
        media_api, "admin_cursor", lambda: (_NoCloseConn(db_cursor.connection), db_cursor)
    )
    row = media_api.save_upload(PNG_1X1, "image/png")
    assert row["storage_path"].startswith(f"{CUSTOM_UPLOADS_PREFIX}/products/")
    assert row["url"].startswith("/media/custom-uploads/products/")
    abs_path = split_media_root / row["storage_path"]
    assert abs_path.is_file()
    assert abs_path.read_bytes() == PNG_1X1



def test_supplier_download_lands_in_supplier_tree(split_media_root, db_cursor, monkeypatch):
    monkeypatch.setattr(pis, "validate_remote_url", lambda u: None)
    out = download_and_store(
        "https://cdn.example.com/x.png",
        db_cursor,
        http_get=_fake_http_get,
        supplier_code="erc",
    )
    assert out.storage_path.startswith(f"{SUPPLIER_IMAGES_PREFIX}/erc/")
    assert out.url.startswith(f"/media/{SUPPLIER_IMAGES_PREFIX}/erc/")
    assert (split_media_root / out.storage_path).is_file()


def _insert_custom_upload(cur, *, sha256=None, source_url=None) -> int:
    """Insert a manual custom-uploads media row (optionally with sha/source)."""
    fn = f"{uuid.uuid4().hex}.png"
    rel = f"{CUSTOM_UPLOADS_PREFIX}/products/{fn}"
    url = f"/media/{rel}"
    cur.execute(
        """INSERT INTO media_files
               (filename, storage_path, url, mime_type, size_bytes, sha256, source_url,
                created_at, updated_at)
           VALUES (%s, %s, %s, 'image/png', %s, %s, %s, NOW(), NOW()) RETURNING id""",
        (fn, rel, url, len(PNG_1X1), sha256, source_url),
    )
    return cur.fetchone()["id"]


def test_dedup_by_sha256_never_links_manual_file(split_media_root, db_cursor, monkeypatch):
    """A supplier download must not reuse a manual file even with identical sha256."""
    manual_id = _insert_custom_upload(db_cursor, sha256=PNG_SHA256)
    monkeypatch.setattr(pis, "validate_remote_url", lambda u: None)
    out = download_and_store(
        "https://cdn.example.com/same-bytes.png",
        db_cursor,
        http_get=_fake_http_get,
        supplier_code="erc",
    )
    # New supplier row, not the manual one.
    assert out.media_id != manual_id
    assert out.storage_path.startswith(f"{SUPPLIER_IMAGES_PREFIX}/")
    db_cursor.execute("SELECT id FROM media_files WHERE id=%s", (manual_id,))
    assert db_cursor.fetchone() is not None


def test_dedup_by_source_url_never_links_manual_file(split_media_root, db_cursor, monkeypatch):
    """lookup_by_source_url must skip manual custom-uploads rows."""
    url = "https://cdn.example.com/unique.png"
    _insert_custom_upload(db_cursor, source_url=url)
    assert lookup_by_source_url(db_cursor, url) is None
    # A supplier-owned row with the same source_url IS found (file on disk).
    legacy = split_media_root / "products" / "s.png"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_bytes(PNG_1X1)
    db_cursor.execute(
        """INSERT INTO media_files
               (filename, storage_path, url, mime_type, size_bytes, source_url,
                created_at, updated_at)
           VALUES ('s.png', 'products/s.png', '/media/products/s.png', 'image/png',
                   10, %s, NOW(), NOW()) RETURNING id""",
        (url,),
    )
    found = lookup_by_source_url(db_cursor, url)
    assert found is not None
    assert found.storage_path == "products/s.png"


def test_supplier_dedup_within_tree_still_works(split_media_root, db_cursor, monkeypatch):
    """Two supplier downloads of identical bytes reuse the same media row."""
    monkeypatch.setattr(pis, "validate_remote_url", lambda u: None)
    a = download_and_store(
        "https://cdn.example.com/a.png", db_cursor, http_get=_fake_http_get, supplier_code="erc"
    )
    b = download_and_store(
        "https://cdn.example.com/b-alias.png",
        db_cursor,
        http_get=_fake_http_get,
        supplier_code="erc",
    )
    assert a.media_id == b.media_id


def test_iter_media_tree_walks_all_storage_trees(split_media_root):
    """Orphan detection helper walks custom-uploads, supplier-images and legacy."""
    for rel in (
        f"{CUSTOM_UPLOADS_PREFIX}/products/m.png",
        f"{SUPPLIER_IMAGES_PREFIX}/erc/s.png",
        "products/legacy.png",
    ):
        p = split_media_root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
    # Temp/lock artifacts are skipped.
    (split_media_root / f"{SUPPLIER_IMAGES_PREFIX}/erc/.abc.part").write_bytes(b"p")
    found = {rel for rel, _ in media_api._iter_media_tree(str(split_media_root))}
    assert f"{CUSTOM_UPLOADS_PREFIX}/products/m.png" in found
    assert f"{SUPPLIER_IMAGES_PREFIX}/erc/s.png" in found
    assert "products/legacy.png" in found
    assert not any(x.endswith(".part") for x in found)
