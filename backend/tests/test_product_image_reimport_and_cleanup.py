"""Re-import (no redundant HTTP) and product media cleanup tests."""

from __future__ import annotations

import os
from unittest.mock import MagicMock

import pytest
import requests

from app.imports.import_runner import ImportRunner
from app.services import product_image_storage as pis
from app.services.media_lifecycle import release_product_media_urls
from app.services.product_image_storage import (
    download_and_store,
    lookup_by_source_url,
    stored_image_from_media_id,
)

PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
    b"\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00\x01\x01\x01\x00"
    b"\x18\xdd\x8d\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)
SUPPLIER_URL = "https://cdn.example.com/item.png"


class MediaRegistryCursor:
    """Minimal DB for media_files + product_images + homepage_slides."""

    def __init__(self):
        self.media: dict[int, dict] = {}
        self.product_images: list[dict] = []
        self.slides: list[dict] = []
        self.categories: list[dict] = []
        self._mid = 1
        self._pi = 1

    def execute(self, sql, params=None):
        s = " ".join(sql.split()).upper()
        p = params or ()
        self._one = None
        self._many = []
        # Supplier dedup queries carry an extra `storage_path NOT LIKE %s`
        # parameter that excludes manual custom-uploads files. Honour it so the
        # fake matches the real SQL semantics.
        exclude_custom = "STORAGE_PATH NOT LIKE" in s
        if "FROM MEDIA_FILES WHERE SOURCE_URL" in s:
            for row in self.media.values():
                if row.get("source_url") != p[0]:
                    continue
                if exclude_custom and (row.get("storage_path") or "").startswith(
                    "custom-uploads/"
                ):
                    continue
                self._one = row
                return
            self._one = None
        elif "FROM MEDIA_FILES WHERE SHA256" in s:
            for row in self.media.values():
                if row.get("sha256") != p[0]:
                    continue
                if exclude_custom and (row.get("storage_path") or "").startswith(
                    "custom-uploads/"
                ):
                    continue
                self._one = row
                return
            self._one = None
        elif "FROM MEDIA_FILES WHERE ID" in s:
            mid = p[0]
            self._one = self.media.get(mid)
        elif "INSERT INTO MEDIA_FILES" in s:
            (
                filename,
                storage_path,
                url,
                mime,
                size,
                width,
                height,
                sha256,
                source_url,
            ) = p
            mid = self._mid
            self._mid += 1
            self.media[mid] = {
                "id": mid,
                "filename": filename,
                "storage_path": storage_path,
                "url": url,
                "sha256": sha256,
                "source_url": source_url,
                "size_bytes": size,
            }
            self._one = {"id": mid}
        elif "UPDATE MEDIA_FILES SET SOURCE_URL" in s:
            src, mid = p[0], p[1]
            if mid in self.media and not self.media[mid].get("source_url"):
                self.media[mid]["source_url"] = src
            self._one = None
        elif "FROM PRODUCT_IMAGES PI" in s and "MEDIA_SOURCE_URL" in s:
            self._many = []
            for pi in self.product_images:
                if pi["product_id"] != p[0]:
                    continue
                mf = self.media.get(pi.get("media_id") or -1, {})
                row = dict(pi)
                row["media_source_url"] = mf.get("source_url")
                self._many.append(row)
        elif "FROM PRODUCT_IMAGES" in s and "WHERE URL=" in s and "COUNT" in s:
            url = p[0]
            self._one = {
                "c": sum(1 for pi in self.product_images if pi["url"] == url)
            }
        elif "FROM HOMEPAGE_SLIDES" in s and "WHERE IMAGE=" in s and "COUNT" in s:
            url = p[0]
            self._one = {"c": sum(1 for sl in self.slides if sl["image"] == url)}
        elif "FROM CATEGORIES" in s and "WHERE IMAGE=" in s and "COUNT" in s:
            url = p[0]
            self._one = {"c": sum(1 for cat in self.categories if cat.get("image") == url)}
        elif "FROM MEDIA_FILES" in s and "WHERE URL=" in s and "STORAGE_PATH" in s:
            url = p[0]
            for row in self.media.values():
                if row["url"] == url:
                    self._one = {"id": row["id"], "storage_path": row["storage_path"]}
                    return
            self._one = None
        elif "DELETE FROM MEDIA_FILES" in s and "WHERE ID" in s:
            self.media.pop(p[0], None)
            self._one = None
        elif "DELETE FROM PRODUCT_IMAGES WHERE ID = ANY" in s:
            ids = set(p[0])
            self.product_images = [r for r in self.product_images if r["id"] not in ids]
        elif "INSERT INTO PRODUCT_IMAGES" in s:
            pass
        elif "UPDATE PRODUCT_IMAGES" in s:
            pass
        elif "SELECT COUNT(*) AS CNT" in s:
            self._one = {"cnt": 1}
        elif "PRODUCT_IMAGE_FETCH_FAILURES" in s:
            self._one = None
        else:
            pass

    def fetchone(self):
        return self._one

    def fetchall(self):
        out = getattr(self, "_many", [])
        self._many = []
        return out


@pytest.fixture
def media_root(tmp_path, monkeypatch):
    root = tmp_path / "media"
    (root / "products").mkdir(parents=True)
    root_str = str(root)
    monkeypatch.setenv("PRODUCT_IMAGES_STORAGE_PATH", root_str)
    get_settings = __import__(
        "app.core.config", fromlist=["get_settings"]
    ).get_settings
    get_settings.cache_clear()
    from app.core import config

    fresh = get_settings()
    monkeypatch.setattr(config, "settings", fresh)
    monkeypatch.setattr(pis, "settings", fresh)
    yield root
    get_settings.cache_clear()


def _mock_response(body: bytes, url: str):
    resp = MagicMock()
    resp.status_code = 200
    resp.url = url
    resp.close = MagicMock()

    def iter_content(chunk_size=65536):
        yield body

    resp.iter_content = iter_content
    return resp


def test_first_import_downloads_once_second_import_no_http(media_root, monkeypatch):
    http_calls: list[str] = []

    def http_get(url, timeout, stream):
        http_calls.append(url)
        return _mock_response(PNG_1X1, url)

    monkeypatch.setattr(pis, "validate_remote_url", lambda u: None)
    cur = MediaRegistryCursor()

    out1 = download_and_store(SUPPLIER_URL, cur, http_get=http_get)
    assert len(http_calls) == 1
    assert out1.media_id == 1

    http_calls.clear()
    out2 = download_and_store(SUPPLIER_URL, cur, http_get=http_get)
    assert http_calls == []
    assert out2.media_id == out1.media_id


def test_reimport_via_runner_skips_http_when_local_file_exists(media_root, monkeypatch):
    http_calls: list[str] = []

    def http_get(url, timeout, stream):
        http_calls.append(url)
        return _mock_response(PNG_1X1, url)

    monkeypatch.setattr(pis, "validate_remote_url", lambda u: None)
    monkeypatch.setattr(
        "app.imports.image_helper.download_supplier_image",
        lambda url, cur, **kw: pis.download_supplier_image(
            url, cur, http_get=http_get, **kw
        ),
    )

    cur = MediaRegistryCursor()
    runner = ImportRunner(supplier_id=1, supplier_code="t", image_storage_mode="local")

    # Seed: one successful download creates media on disk + registry
    first = download_and_store(SUPPLIER_URL, cur, http_get=http_get)
    assert len(http_calls) == 1
    path = media_root / first.storage_path
    assert path.is_file()

    cur.product_images = [
        {
            "id": 1,
            "product_id": 9,
            "url": first.url,
            "path": SUPPLIER_URL,
            "media_id": first.media_id,
            "sort_order": 0,
            "is_supplier_image": True,
            "is_suppressed": False,
        }
    ]

    http_calls.clear()
    runner._upsert_images(cur, 9, [SUPPLIER_URL])
    assert http_calls == []


def test_missing_disk_file_triggers_redownload_not_reuse(media_root, monkeypatch):
    http_calls: list[str] = []

    def http_get(url, timeout, stream):
        http_calls.append(url)
        return _mock_response(PNG_1X1, url)

    monkeypatch.setattr(pis, "validate_remote_url", lambda u: None)
    cur = MediaRegistryCursor()
    stored = download_and_store(SUPPLIER_URL, cur, http_get=http_get)
    assert len(http_calls) == 1

    # Remove physical file — DB row remains
    os.remove(media_root / stored.storage_path)
    assert lookup_by_source_url(cur, SUPPLIER_URL) is None
    assert stored_image_from_media_id(cur, stored.media_id) is None

    http_calls.clear()
    again = download_and_store(SUPPLIER_URL, cur, http_get=http_get)
    assert len(http_calls) == 1
    assert again.media_id >= 1


def test_two_products_share_one_download(media_root, monkeypatch):
    http_calls: list[str] = []

    def http_get(url, timeout, stream):
        http_calls.append(url)
        return _mock_response(PNG_1X1, url)

    monkeypatch.setattr(pis, "validate_remote_url", lambda u: None)
    cur = MediaRegistryCursor()
    a = download_and_store(SUPPLIER_URL, cur, http_get=http_get)
    assert len(http_calls) == 1
    other_url = "https://cdn.example.com/alias.png"
    http_calls.clear()
    b = download_and_store(other_url, cur, http_get=http_get)
    # Second URL still requires one HTTP read to compute sha256; file is not duplicated.
    assert len(http_calls) == 1
    assert b.media_id == a.media_id
    assert len(list((media_root / "supplier-images" / "_unknown").glob("*.png"))) == 1


def test_release_media_keeps_shared_file(media_root, monkeypatch):
    _patch_settings(media_root, monkeypatch)
    rel = "products/shared.png"
    abs_path = media_root / "products" / "shared.png"
    abs_path.write_bytes(PNG_1X1)
    url = "/media/products/shared.png"
    cur = MediaRegistryCursor()
    cur.media[1] = {
        "id": 1,
        "storage_path": rel,
        "url": url,
        "filename": "shared.png",
    }
    cur.product_images = [
        {"id": 1, "product_id": 1, "url": url},
        {"id": 2, "product_id": 2, "url": url},
    ]
    # Product 1 removed — product 2 still references
    cur.product_images = [pi for pi in cur.product_images if pi["product_id"] != 1]
    stats = release_product_media_urls(cur, [url])
    assert stats["kept_shared"] == 1
    assert abs_path.is_file()
    assert 1 in cur.media


def _patch_settings(media_root, monkeypatch):
    root_str = str(media_root)
    monkeypatch.setenv("PRODUCT_IMAGES_STORAGE_PATH", root_str)
    monkeypatch.setenv("MEDIA_DIR", root_str)
    from app.core.config import get_settings
    from app.core import config

    get_settings.cache_clear()
    fresh = get_settings()
    import app.services.media_lifecycle as ml

    monkeypatch.setattr(config, "settings", fresh)
    monkeypatch.setattr(pis, "settings", fresh)
    monkeypatch.setattr(ml, "settings", fresh)


def test_release_media_deletes_when_last_reference(media_root, monkeypatch):
    _patch_settings(media_root, monkeypatch)
    rel = "products/only.png"
    abs_path = media_root / "products" / "only.png"
    abs_path.write_bytes(PNG_1X1)
    url = "/media/products/only.png"
    cur = MediaRegistryCursor()
    cur.media[1] = {
        "id": 1,
        "storage_path": rel,
        "url": url,
        "filename": "only.png",
    }
    stats = release_product_media_urls(cur, [url])
    assert stats["released"] == 1
    assert not abs_path.exists()


def test_release_media_keeps_file_used_by_homepage_slide(media_root, monkeypatch):
    _patch_settings(media_root, monkeypatch)
    rel = "products/slide.png"
    abs_path = media_root / "products" / "slide.png"
    abs_path.write_bytes(PNG_1X1)
    url = "/media/products/slide.png"
    cur = MediaRegistryCursor()
    cur.media[1] = {"id": 1, "storage_path": rel, "url": url, "filename": "x"}
    cur.slides = [{"image": url}]
    stats = release_product_media_urls(cur, [url])
    assert stats["kept_shared"] == 1
    assert abs_path.is_file()


def test_fs_delete_error_keeps_media_row(media_root, monkeypatch):
    _patch_settings(media_root, monkeypatch)
    rel = "products/locked.png"
    abs_path = media_root / "products" / "locked.png"
    abs_path.write_bytes(PNG_1X1)
    url = "/media/products/locked.png"
    cur = MediaRegistryCursor()
    cur.media[1] = {"id": 1, "storage_path": rel, "url": url, "filename": "x"}

    import app.services.media_lifecycle as ml

    def fail_remove(path):
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(ml.os, "remove", fail_remove)
    stats = release_product_media_urls(cur, [url])
    assert stats["errors"]
    assert 1 in cur.media
