"""Product image local storage service tests (no real supplier HTTP)."""

from __future__ import annotations

import io
import os
import threading
from unittest.mock import MagicMock

import psycopg2.errors
import pytest
import requests

from app.core.config import Settings, get_settings
from app.imports.import_runner import ImportRunner
from app.services import product_image_storage as pis
from app.services.product_image_storage import (
    FetchFailure,
    StoredImage,
    detect_mime,
    download_and_store,
    validate_remote_url,
)


# Minimal 1x1 PNG
PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
    b"\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00\x01\x01\x01\x00"
    b"\x18\xdd\x8d\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class FakeMediaCursor:
    def __init__(self):
        self.media: dict[int, dict] = {}
        self.failures: list[dict] = []
        self._next = 1
        self._pending = None
        self.connection = self

    def cursor(self, cursor_factory=None):
        return self

    def execute(self, sql, params=None):
        s = " ".join(sql.split()).upper()
        if s.startswith("SAVEPOINT") or s.startswith("RELEASE SAVEPOINT"):
            return
        if s.startswith("ROLLBACK TO SAVEPOINT"):
            return
        # Supplier dedup queries carry an extra `storage_path NOT LIKE %s`
        # parameter that excludes manual custom-uploads files. Honour it so the
        # fake matches the real SQL semantics.
        exclude_custom = "STORAGE_PATH NOT LIKE" in s
        if "FROM MEDIA_FILES WHERE SOURCE_URL" in s:
            url = params[0]
            for row in self.media.values():
                if row.get("source_url") != url:
                    continue
                if exclude_custom and (row.get("storage_path") or "").startswith(
                    "custom-uploads/"
                ):
                    continue
                self._pending = row
                return
            self._pending = None
        elif "FROM MEDIA_FILES WHERE SHA256" in s:
            h = params[0]
            for row in self.media.values():
                if row.get("sha256") != h:
                    continue
                if exclude_custom and (row.get("storage_path") or "").startswith(
                    "custom-uploads/"
                ):
                    continue
                self._pending = row
                return
            self._pending = None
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
            ) = params
            mid = self._next
            self._next += 1
            self.media[mid] = {
                "id": mid,
                "filename": filename,
                "storage_path": storage_path,
                "url": url,
                "mime_type": mime,
                "size_bytes": size,
                "width": width,
                "height": height,
                "sha256": sha256,
                "source_url": source_url,
            }
            self._pending = {"id": mid}
        elif "UPDATE MEDIA_FILES SET SOURCE_URL" in s:
            mid, src = params[1], params[0]
            if mid in self.media and not self.media[mid].get("source_url"):
                self.media[mid]["source_url"] = src
            self._pending = None
        elif "INSERT INTO PRODUCT_IMAGE_FETCH_FAILURES" in s:
            self.failures.append({"params": params})
            self._pending = None
        elif "DELETE FROM PRODUCT_IMAGE_FETCH_FAILURES" in s:
            self._pending = None
        else:
            self._pending = None

    def fetchone(self):
        return self._pending

    def close(self):
        pass


@pytest.fixture
def media_root(tmp_path, monkeypatch):
    root = tmp_path / "media"
    root.mkdir()
    root_str = str(root)
    monkeypatch.setenv("PRODUCT_IMAGES_STORAGE_PATH", root_str)
    monkeypatch.setenv("MEDIA_DIR", root_str)
    get_settings.cache_clear()
    from app.core import config

    fresh = get_settings()
    monkeypatch.setattr(config, "settings", fresh)
    monkeypatch.setattr(pis, "settings", fresh)
    yield root
    get_settings.cache_clear()


def _mock_response(body: bytes, status=200, url=None):
    resp = MagicMock()
    resp.status_code = status
    resp.url = url or "https://cdn.example.com/a.png"
    resp.close = MagicMock()

    def iter_content(chunk_size=65536):
        yield body

    resp.iter_content = iter_content
    return resp


def test_detect_mime_png():
    assert detect_mime(PNG_1X1[:32]) == "image/png"


def test_ssrf_blocks_localhost():
    assert validate_remote_url("http://127.0.0.1/x.jpg") is not None
    assert validate_remote_url("http://localhost/x.jpg") is not None


def test_successful_download_and_store(media_root, monkeypatch):
    cur = FakeMediaCursor()
    url = "https://cdn.example.com/product.png"

    def http_get(u, timeout, stream):
        assert u == url
        return _mock_response(PNG_1X1, url=url)

    monkeypatch.setattr(pis, "validate_remote_url", lambda u: None)
    out = download_and_store(url, cur, http_get=http_get, supplier_code="erc")
    assert isinstance(out, StoredImage)
    assert out.url.startswith("/media/supplier-images/erc/")
    assert out.storage_path.startswith("supplier-images/erc/")
    path = media_root / out.storage_path
    assert path.is_file()
    assert path.read_bytes() == PNG_1X1


def test_reimport_same_url_no_duplicate_file(media_root, monkeypatch):
    cur = FakeMediaCursor()
    url = "https://cdn.example.com/dup.png"
    monkeypatch.setattr(pis, "validate_remote_url", lambda u: None)

    def http_get(u, timeout, stream):
        return _mock_response(PNG_1X1, url=u)

    first = download_and_store(url, cur, http_get=http_get)
    second = download_and_store(url, cur, http_get=http_get)
    assert isinstance(first, StoredImage)
    assert isinstance(second, StoredImage)
    assert first.media_id == second.media_id
    assert len(list((media_root / "supplier-images" / "_unknown").glob("*.png"))) == 1


def test_http_404_is_permanent(media_root, monkeypatch):
    cur = FakeMediaCursor()
    monkeypatch.setattr(pis, "validate_remote_url", lambda u: None)

    def http_get(u, timeout, stream):
        return _mock_response(b"", status=404, url=u)

    out = download_and_store("https://cdn.example.com/missing.png", cur, http_get=http_get)
    assert isinstance(out, FetchFailure)
    assert out.code == "http_404"


def test_invalid_magic_rejected(media_root, monkeypatch):
    cur = FakeMediaCursor()
    monkeypatch.setattr(pis, "validate_remote_url", lambda u: None)

    def http_get(u, timeout, stream):
        return _mock_response(b"not-an-image", url=u)

    out = download_and_store("https://cdn.example.com/bad.bin", cur, http_get=http_get)
    assert isinstance(out, FetchFailure)
    assert out.code == "invalid_format"
    supplier_dir = media_root / "supplier-images" / "_unknown"
    assert not list(supplier_dir.glob("*.png"))


def test_partial_file_not_left_as_final(media_root, monkeypatch):
    cur = FakeMediaCursor()
    monkeypatch.setattr(pis, "validate_remote_url", lambda u: None)

    class HugeBody:
        def iter_content(self, chunk_size=65536):
            yield b"\x89PNG\r\n\x1a\n"
            yield b"x" * (pis.MAX_BYTES + 1)

    resp = MagicMock()
    resp.status_code = 200
    resp.url = "https://cdn.example.com/huge.png"
    resp.iter_content = HugeBody().iter_content
    resp.close = MagicMock()

    out = download_and_store(
        "https://cdn.example.com/huge.png",
        cur,
        http_get=lambda u, timeout, stream: resp,
    )
    assert isinstance(out, FetchFailure)
    assert out.code == "too_large"
    supplier_dir = media_root / "supplier-images" / "_unknown"
    assert not any(
        p.suffix == ".png" and not p.name.startswith(".") for p in supplier_dir.iterdir()
    )


def test_disk_write_error_handled(media_root, monkeypatch):
    cur = FakeMediaCursor()
    monkeypatch.setattr(pis, "validate_remote_url", lambda u: None)
    real_open = open

    def fail_open(path, mode="r", *a, **kw):
        if str(path).endswith(".part") and "w" in mode:
            raise OSError(28, "No space left on device")
        return real_open(path, mode, *a, **kw)

    monkeypatch.setattr("builtins.open", fail_open)

    def http_get(u, timeout, stream):
        return _mock_response(PNG_1X1, url=u)

    out = download_and_store("https://cdn.example.com/x.png", cur, http_get=http_get)
    assert isinstance(out, FetchFailure)
    assert out.code == "disk_error"


def test_parallel_downloads_same_url(media_root, monkeypatch):
    cur = FakeMediaCursor()
    url = "https://cdn.example.com/parallel.png"
    monkeypatch.setattr(pis, "validate_remote_url", lambda u: None)
    calls = {"n": 0}
    lock = threading.Lock()

    def http_get(u, timeout, stream):
        with lock:
            calls["n"] += 1
        return _mock_response(PNG_1X1, url=u)

    results = []

    def worker():
        results.append(download_and_store(url, cur, http_get=http_get))

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    stored = [r for r in results if isinstance(r, StoredImage)]
    assert len(stored) >= 1
    assert len(list((media_root / "supplier-images" / "_unknown").glob("*.png"))) == 1


def test_import_preserves_local_without_path_via_media_source(monkeypatch):
    """Legacy row: local url + media_id, path NULL, source only on media_files."""
    feed = "https://cdn.example.com/legacy.jpg"
    existing = [
        {
            "id": 10,
            "url": "/media/products/deadbeef.jpg",
            "path": None,
            "media_id": 5,
            "media_source_url": feed,
            "sort_order": 0,
            "is_supplier_image": True,
            "is_suppressed": False,
        }
    ]

    class Cur:
        def __init__(self):
            self.rows = list(existing)
            self._pending = []
            self.deleted = False

        def execute(self, sql, params=None):
            s = " ".join(sql.split()).upper()
            if "FROM PRODUCT_IMAGES" in s and "SELECT" in s and "PATH" in s:
                self._pending = list(self.rows)
            elif "DELETE FROM PRODUCT_IMAGES" in s:
                ids = set(params[0]) if params and params[0] else set()
                if ids:
                    self.deleted = True
                    self.rows = [r for r in self.rows if r["id"] not in ids]
            elif "UPDATE PRODUCT_IMAGES SET URL=" in s:
                url, media_id, path, rid = params
                for r in self.rows:
                    if r["id"] == rid:
                        r.update(url=url, media_id=media_id, path=path)
            elif "UPDATE PRODUCT_IMAGES SET PATH=" in s:
                path, rid = params
                for r in self.rows:
                    if r["id"] == rid:
                        r["path"] = path
            elif "SELECT COUNT(*)" in s:
                self._pending = [{"cnt": 1}]
            elif "UPDATE PRODUCT_IMAGES SET IS_PRIMARY" in s:
                pass
            elif "UPDATE PRODUCT_IMAGES SET SUPPLIER_SORT_ORDER" in s:
                pass
            elif "INSERT INTO PRODUCT_IMAGES" in s:
                pass
            else:
                self._pending = []

        def fetchone(self):
            if self._pending:
                r = self._pending[0]
                self._pending = self._pending[1:]
                return r
            return None

        def fetchall(self):
            out = list(self._pending)
            self._pending = []
            return out

    cur = Cur()
    monkeypatch.setattr(
        "app.imports.image_helper.download_supplier_image",
        lambda *a, **k: None,
    )
    ImportRunner(supplier_id=1, supplier_code="t", image_storage_mode="local")._upsert_images(
        cur, 1, [feed]
    )
    assert cur.rows[0]["url"].startswith("/media/")
    assert cur.rows[0]["media_id"] == 5
    assert not cur.deleted
    assert len(cur.rows) == 1


def test_import_preserves_local_when_download_fails(monkeypatch):
    """Transient supplier outage must not replace a working local image row."""

    class Row:
        def __init__(self, **kw):
            self._d = kw

        def __getitem__(self, k):
            return self._d[k]

        def get(self, k, default=None):
            return self._d.get(k, default)

    feed = "https://cdn.example.com/orig.jpg"
    existing = [
        {
            "id": 10,
            "url": "/media/products/abc.jpg",
            "path": feed,
            "media_id": 5,
            "sort_order": 0,
            "is_supplier_image": True,
            "is_suppressed": False,
        }
    ]

    class Cur:
        def __init__(self):
            self.rows = list(existing)
            self._pending = []

        def execute(self, sql, params=None):
            s = " ".join(sql.split()).upper()
            if "FROM PRODUCT_IMAGES" in s and "SELECT" in s and "PATH" in s:
                self._pending = list(self.rows)
            elif "DELETE FROM PRODUCT_IMAGES" in s:
                pass
            elif "UPDATE PRODUCT_IMAGES SET URL=" in s:
                pass
            elif "INSERT INTO PRODUCT_IMAGES" in s:
                pass
            elif "SELECT COUNT(*)" in s:
                self._pending = [{"cnt": 1}]
            elif "UPDATE PRODUCT_IMAGES SET IS_PRIMARY" in s:
                pass
            elif "UPDATE PRODUCT_IMAGES SET SUPPLIER_SORT_ORDER" in s:
                pass
            else:
                self._pending = []

        def fetchone(self):
            if self._pending:
                r = self._pending[0]
                self._pending = self._pending[1:]
                return r
            return None

        def fetchall(self):
            out = list(self._pending)
            self._pending = []
            return out

    cur = Cur()
    monkeypatch.setattr(
        "app.imports.image_helper.download_supplier_image",
        lambda *a, **k: None,
    )
    runner = ImportRunner(
        supplier_id=1, supplier_code="t", image_storage_mode="local"
    )
    runner._upsert_images(cur, 1, [feed])
    assert cur.rows[0]["url"] == "/media/products/abc.jpg"
    assert cur.rows[0]["media_id"] == 5


def test_import_records_failure_on_download_error(media_root, monkeypatch):
    """Failed fetch should be recorded when product_id is supplied."""
    from app.services.product_image_storage import download_and_store, FetchFailure

    recorded = []

    class Cur:
        def execute(self, sql, params=None):
            if "PRODUCT_IMAGE_FETCH_FAILURES" in " ".join(sql.split()).upper():
                recorded.append(params)

        def fetchone(self):
            return None

        def fetchall(self):
            return []

    monkeypatch.setattr(
        "app.services.product_image_storage.validate_remote_url",
        lambda u: None,
    )

    def boom(u, timeout, stream):
        raise requests.exceptions.ConnectionError("offline")

    out = download_and_store(
        "https://cdn.example.com/x.png",
        Cur(),
        product_id=42,
        http_get=boom,
    )
    assert isinstance(out, FetchFailure)
    assert recorded, "expected product_image_fetch_failures INSERT"


def test_effective_mode_uses_per_supplier_config():
    """Per-supplier admin config drives the mode; missing/invalid → supplier_url."""
    from app.services.image_storage_mode import effective_image_storage_mode

    assert effective_image_storage_mode("local") == "local"
    assert effective_image_storage_mode("supplier_url") == "supplier_url"
    assert effective_image_storage_mode(None) == "supplier_url"
    assert effective_image_storage_mode("") == "supplier_url"
    assert effective_image_storage_mode("bogus") == "supplier_url"


def test_effective_mode_toggle_changes_next_import():
    """Admin toggle (suppliers.config_json.image_storage_mode) affects the next import."""
    import json

    from app.services.image_storage_mode import effective_image_storage_mode

    def resolve(config_json):
        # Mirrors app.imports.importer_service: reads the supplier config_json.
        return effective_image_storage_mode(
            ((json.loads(config_json) if config_json else None) or {}).get(
                "image_storage_mode", "supplier_url"
            )
        )

    assert resolve(json.dumps({"image_storage_mode": "supplier_url"})) == "supplier_url"
    assert resolve(json.dumps({"image_storage_mode": "local"})) == "local"
    assert resolve(json.dumps({})) == "supplier_url"
    assert resolve(None) == "supplier_url"          # config_json column NULL
    assert resolve("null") == "supplier_url"        # literal JSON null


def test_env_var_no_longer_overrides_mode(monkeypatch):
    """PRODUCT_IMAGES_STORAGE_MODE was removed: the env value must be inert."""
    monkeypatch.setenv("PRODUCT_IMAGES_STORAGE_MODE", "local")
    get_settings.cache_clear()
    from app.core.config import Settings
    from app.services.image_storage_mode import effective_image_storage_mode

    fresh = Settings()
    # The field is gone and pydantic-settings ignores the unknown env var.
    assert not hasattr(fresh, "PRODUCT_IMAGES_STORAGE_MODE")
    assert effective_image_storage_mode("supplier_url") == "supplier_url"
    assert effective_image_storage_mode(None) == "supplier_url"
    get_settings.cache_clear()


def test_homepage_still_requires_image_url():
    from pathlib import Path

    from app.api.v1.catalog_new import publicly_visible_image_sql

    src = Path(__file__).resolve().parents[1] / "app/api/v1/homepage.py"
    text = src.read_text(encoding="utf-8")
    # Homepage merchandising must only count rows the public payload would
    # actually serve (local-mode suppliers: local /media/ rows only).
    assert "publicly_visible_image_sql" in text
    assert "NULLIF(BTRIM(" in publicly_visible_image_sql("i", "p.supplier_id")


def test_local_media_url_compatible_with_storefront_rewrite():
    """Local images use /media/... which Next.js rewrites to the backend."""
    from pathlib import Path

    cfg = Path(__file__).resolve().parents[2] / "frontend/next.config.js"
    text = cfg.read_text(encoding="utf-8")
    assert "/media/:path*" in text


class _NoopCur:
    """Minimal cursor: SELECTs return nothing, writes are recorded."""

    def __init__(self):
        self.statements: list = []

    def execute(self, sql, params=None):
        self.statements.append((sql, params))

    def fetchone(self):
        return None

    def fetchall(self):
        return []


def _local_runner(supplier_id=1, supplier_code="t"):
    return ImportRunner(
        supplier_id=supplier_id,
        supplier_code=supplier_code,
        image_storage_mode="local",
    )


def test_local_mode_http500_never_falls_back_to_supplier_url(monkeypatch):
    """Scenario 2: supplier HTTP 500 → no external URL is emitted."""
    import app.imports.image_helper as image_helper

    monkeypatch.setattr(
        image_helper, "download_supplier_image", lambda *a, **k: None
    )
    runner = _local_runner()
    url, media_id = runner._resolve_supplier_image(
        _NoopCur(), "https://cdn.it-link.ua/img/cooler-500.jpg", product_id=7
    )
    assert (url, media_id) == (None, None)
    assert any("cdn.it-link.ua" in w for w in runner.warnings)


def test_local_mode_timeout_never_falls_back_to_supplier_url(monkeypatch):
    """Scenario 3: supplier timeout → no external URL is emitted."""
    import app.imports.image_helper as image_helper

    def _timeout(*a, **k):
        raise TimeoutError("supplier timed out")

    monkeypatch.setattr(image_helper, "download_supplier_image", _timeout)
    runner = _local_runner()
    url, media_id = runner._resolve_supplier_image(
        _NoopCur(), "https://cdn.it-link.ua/img/cooler-timeout.jpg", product_id=8
    )
    assert (url, media_id) == (None, None)


def test_local_mode_failure_creates_no_public_row(monkeypatch):
    """Scenario 4: failed download for a NEW product inserts nothing."""
    import app.imports.image_helper as image_helper

    monkeypatch.setattr(
        image_helper, "download_supplier_image", lambda *a, **k: None
    )
    cur = _NoopCur()
    _local_runner()._upsert_images(
        cur, 99, ["https://cdn.it-link.ua/img/cooler-new.jpg"]
    )
    assert not any(
        "INSERT INTO PRODUCT_IMAGES" in " ".join(sql.split()).upper()
        for sql, _ in cur.statements
    )


def test_supplier_url_mode_still_allows_external_url():
    """Scenario 5: `supplier_url` mode keeps the intentional hot-link."""
    runner = ImportRunner(
        supplier_id=1, supplier_code="t", image_storage_mode="supplier_url"
    )
    url, media_id = runner._resolve_supplier_image(
        _NoopCur(), "https://cdn.it-link.ua/img/cooler-ext.jpg", product_id=9
    )
    assert url == "https://cdn.it-link.ua/img/cooler-ext.jpg"
    assert media_id is None


def test_local_mode_partial_success_shows_only_local_images(monkeypatch):
    """Scenario 6: mixed feed — only the downloaded entry gets a URL."""
    import app.imports.image_helper as image_helper

    ok_url = "https://cdn.it-link.ua/img/cooler-ok.jpg"
    bad_url = "https://cdn.it-link.ua/img/cooler-bad.jpg"

    def _fake_download(feed_url, cur, **kwargs):
        if feed_url == ok_url:
            return {"url": "/media/supplier-images/t/abc123.jpg", "media_id": 11}
        return None

    monkeypatch.setattr(image_helper, "download_supplier_image", _fake_download)
    inserted: list = []

    class _InsertCur(_NoopCur):
        def execute(self, sql, params=None):
            super().execute(sql, params)
            if "INSERT INTO PRODUCT_IMAGES" in " ".join(sql.split()).upper():
                inserted.append(params)

    _local_runner()._upsert_images(_InsertCur(), 100, [ok_url, bad_url])
    assert len(inserted) == 1
    # INSERT columns: (product_id, url, path, media_id, sort_order, feed_pos)
    assert inserted[0][1] == "/media/supplier-images/t/abc123.jpg"
    assert inserted[0][2] == ok_url
    assert inserted[0][3] == 11


def test_local_mode_retry_succeeds_after_failure(monkeypatch):
    """Scenario 7: next import retries via path match and publishes."""
    import app.imports.image_helper as image_helper

    feed = "https://cdn.it-link.ua/img/cooler-retry.jpg"
    monkeypatch.setattr(
        image_helper,
        "download_supplier_image",
        lambda *a, **k: {"url": "/media/supplier-images/t/retry.jpg",
                         "media_id": 21},
    )
    updates: list = []

    class _RetryCur(_NoopCur):
        def execute(self, sql, params=None):
            super().execute(sql, params)
            s = " ".join(sql.split()).upper()
            if "FROM PRODUCT_IMAGES" in s and "SELECT" in s:
                return
            if s.startswith("UPDATE PRODUCT_IMAGES SET URL="):
                updates.append(params)

        def fetchall(self):
            return [
                {
                    "id": 5,
                    "url": "",
                    "path": feed,
                    "media_id": None,
                    "sort_order": 0,
                    "is_supplier_image": True,
                    "is_suppressed": False,
                    "media_source_url": None,
                }
            ]

    _local_runner()._upsert_images(_RetryCur(), 101, [feed])
    assert updates, "expected the blank placeholder row to gain its local URL"
    assert updates[0][0] == "/media/supplier-images/t/retry.jpg"
    assert updates[0][1] == 21


def test_public_payload_predicate_covers_local_guard():
    """Scenario 8: predicate hides supplier-CDN rows for local suppliers."""
    from app.api.v1.catalog_new import publicly_visible_image_sql

    sql = publicly_visible_image_sql("pi", "p.supplier_id")
    assert "is_supplier_image = FALSE" in sql
    assert "LIKE '/media/%%'" in sql
    assert "image_storage_mode" in sql


def test_public_surfaces_use_visibility_predicate():
    """Scenario 9: catalog / homepage / cart share the same guard."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "app/api/v1"
    for name in ("catalog_new.py", "homepage.py", "cart.py"):
        assert "publicly_visible_image_sql" in (root / name).read_text(
            encoding="utf-8"
        ), name


def test_public_surfaces_exclude_local_supplier_cdn_urls():
    """Scenario 9 (SQL): only /media/ rows pass for a `local` supplier.

    Exercises the same predicate every public product query embeds
    against SQLite rows that mirror the production shapes:
    a legacy supplier-CDN row, a downloaded local row, a manual admin
    row and a neutralized blank row.
    """
    import sqlite3

    from app.api.v1.catalog_new import publicly_visible_image_sql

    sql = publicly_visible_image_sql("pi", "p.supplier_id")
    # psycopg2 escapes a literal % as %%; SQLite needs a single %.
    # BTRIM/regex are PostgreSQL-only: TRIM + LIKE are equivalent for the
    # fixture values below (exact config_json blobs, no exotic spacing).
    import re

    # PostgreSQL-only regex over config_json → a LIKE the fixture values
    # satisfy. NOTE: the LIKE '/media/%%' de-escape must happen AFTER this
    # regex, otherwise the [[:space:]] class inside the pattern gets
    # corrupted. The predicate embeds the supplier column reference
    # directly (no %s placeholder), so the outer query binds only the
    # product id.
    sql = re.sub(
        r"COALESCE\(s\.config_json, ''\)\s*~\*\s*'[^']+'",
        "COALESCE(s.config_json, '') LIKE '%local%'",
        sql,
        count=1,
    )
    sql = sql.replace("%%", "%")
    sql = sql.replace("BTRIM(", "TRIM(")
    assert "%s" not in sql
    ddl = """
        CREATE TABLE suppliers (id INTEGER PRIMARY KEY, config_json TEXT);
        CREATE TABLE products (id INTEGER PRIMARY KEY, supplier_id INTEGER);
        CREATE TABLE product_images (
            id INTEGER PRIMARY KEY,
            product_id INTEGER,
            url TEXT,
            is_supplier_image INTEGER,
            is_suppressed INTEGER
        );
        INSERT INTO suppliers (id, config_json) VALUES
            (1, '{"image_storage_mode": "local"}'),
            (2, '{"image_storage_mode": "supplier_url"}');
        INSERT INTO products (id, supplier_id) VALUES (10, 1), (20, 2);
        INSERT INTO product_images
            (id, product_id, url, is_supplier_image, is_suppressed) VALUES
            (101, 10, 'https://cdn.it-link.ua/img/cooler.jpg', 1, 0),
            (102, 10, '/media/supplier-images/t/cooler.jpg', 1, 0),
            (103, 10, '/media/custom-uploads/products/manual.jpg', 0, 0),
            (104, 10, '', 1, 0),
            (105, 20, 'https://cdn.example.com/ext.jpg', 1, 0);
    """
    con = sqlite3.connect(":memory:")
    con.executescript(ddl)
    rows = con.execute(
        f"SELECT pi.id FROM product_images pi "
        f"JOIN products p ON p.id = pi.product_id "
        f"WHERE pi.product_id = ? AND pi.is_suppressed = 0 AND {sql} "
        f"ORDER BY pi.id",
        (10,),
    ).fetchall()
    assert [r[0] for r in rows] == [102, 103]
    rows = con.execute(
        f"SELECT pi.id FROM product_images pi "
        f"JOIN products p ON p.id = pi.product_id "
        f"WHERE pi.product_id = ? AND pi.is_suppressed = 0 AND {sql} "
        f"ORDER BY pi.id",
        (20,),
    ).fetchall()
    assert [r[0] for r in rows] == [105]
    con.close()


def _make_unique_violation(constraint: str = "media_files_storage_path_key"):
    return psycopg2.errors.UniqueViolation(
        f'duplicate key value violates unique constraint "{constraint}"'
    )


class _PgLikeConn:
    """Minimal PostgreSQL transaction + savepoint semantics for media insert tests."""

    def __init__(self):
        self.aborted = False
        self.media: dict[int, dict] = {}
        self.storage_paths: set[str] = set()
        self._next_id = 1

    def cursor(self, cursor_factory=None):
        return _PgLikeCursor(self)


class _PgLikeCursor:
    def __init__(self, conn: _PgLikeConn):
        self.conn = conn
        self._pending = None

    @property
    def connection(self):
        return self.conn

    def execute(self, sql, params=None):
        if self.conn.aborted:
            raise psycopg2.errors.InFailedSqlTransaction(
                "current transaction is aborted, commands ignored until end of "
                "transaction block"
            )
        s = " ".join(sql.split()).upper()
        if s.startswith("SAVEPOINT") or s.startswith("RELEASE SAVEPOINT"):
            return
        if s.startswith("ROLLBACK TO SAVEPOINT"):
            self.conn.aborted = False
            return
        exclude_custom = "STORAGE_PATH NOT LIKE" in s
        if "FROM MEDIA_FILES WHERE SOURCE_URL" in s:
            url = params[0]
            for row in self.conn.media.values():
                if row.get("source_url") != url:
                    continue
                if exclude_custom and (row.get("storage_path") or "").startswith(
                    "custom-uploads/"
                ):
                    continue
                self._pending = row
                return
            self._pending = None
        elif "FROM MEDIA_FILES WHERE SHA256" in s:
            h = params[0]
            for row in self.conn.media.values():
                if row.get("sha256") != h:
                    continue
                if exclude_custom and (row.get("storage_path") or "").startswith(
                    "custom-uploads/"
                ):
                    continue
                self._pending = row
                return
            self._pending = None
        elif "FROM MEDIA_FILES WHERE STORAGE_PATH" in s:
            path = params[0]
            row = next(
                (r for r in self.conn.media.values() if r.get("storage_path") == path),
                None,
            )
            self._pending = row
        elif "INSERT INTO MEDIA_FILES" in s:
            storage_path = params[1]
            if storage_path in self.conn.storage_paths:
                self.conn.aborted = True
                raise _make_unique_violation()
            mid = self.conn._next_id
            self.conn._next_id += 1
            row = {
                "id": mid,
                "filename": params[0],
                "storage_path": storage_path,
                "url": params[2],
                "mime_type": params[3],
                "size_bytes": params[4],
                "width": params[5],
                "height": params[6],
                "sha256": params[7],
                "source_url": params[8],
            }
            self.conn.media[mid] = row
            self.conn.storage_paths.add(storage_path)
            self._pending = {"id": mid}
        elif "UPDATE MEDIA_FILES SET SOURCE_URL" in s:
            src, mid = params[0], params[1]
            if mid in self.conn.media and not self.conn.media[mid].get("source_url"):
                self.conn.media[mid]["source_url"] = src
            self._pending = None
        else:
            self._pending = None

    def fetchone(self):
        return self._pending

    def close(self):
        pass


def test_storage_path_unique_violation_reuses_row_without_aborted_transaction(
    media_root, monkeypatch
):
    """23505 on media_files.storage_path must not poison the outer transaction."""
    import hashlib

    from app.services.product_image_storage import _download_once

    url = "https://cdn.example.com/race.png"
    sha = hashlib.sha256(PNG_1X1).hexdigest()
    rel = f"supplier-images/dclink/{sha}.png"
    abs_path = media_root / rel
    abs_path.parent.mkdir(parents=True, exist_ok=True)
    abs_path.write_bytes(PNG_1X1)

    conn = _PgLikeConn()
    conn.storage_paths.add(rel)
    conn.media[99] = {
        "id": 99,
        "filename": f"{sha}.png",
        "storage_path": rel,
        "url": f"/media/{rel}",
        "sha256": sha,
        "source_url": "https://cdn.example.com/other.png",
    }

    cur = conn.cursor()
    monkeypatch.setattr(pis, "validate_remote_url", lambda u: None)

    out = _download_once(
        url,
        cur,
        lambda u, timeout, stream: _mock_response(PNG_1X1, url=u),
        product_id=1,
        media_root=str(media_root),
        supplier_code="dclink",
    )
    assert isinstance(out, StoredImage)
    assert out.media_id == 99
    assert out.sha256 == sha
    assert conn.aborted is False
    cur.execute("SELECT 1")
    assert cur.fetchone() is None


def test_storage_path_conflict_without_reusable_row_raises_not_aborted(
    media_root, monkeypatch
):
    """Unresolvable 23505 propagates as db_error; transaction stays usable."""
    from app.services.product_image_storage import _download_once

    url = "https://cdn.example.com/orphan.png"
    conn = _PgLikeConn()
    cur = conn.cursor()
    monkeypatch.setattr(pis, "validate_remote_url", lambda u: None)

    def fail_insert(cur, **kwargs):
        raise _make_unique_violation()

    monkeypatch.setattr(pis, "_insert_media", fail_insert)

    with pytest.raises(pis._PermanentDownloadError) as excinfo:
        _download_once(
            url,
            cur,
            lambda u, timeout, stream: _mock_response(PNG_1X1, url=u),
            product_id=1,
            media_root=str(media_root),
            supplier_code="dclink",
        )
    assert "23505" not in str(excinfo.value) or "duplicate key" in str(excinfo.value).lower()
    assert conn.aborted is False
    cur.execute("SELECT 1")


def test_non_storage_path_unique_violation_propagates(media_root, monkeypatch):
    from app.services.product_image_storage import _download_once

    url = "https://cdn.example.com/other-unique.png"
    conn = _PgLikeConn()
    cur = conn.cursor()
    monkeypatch.setattr(pis, "validate_remote_url", lambda u: None)

    def bad_insert(cur, **kwargs):
        raise _make_unique_violation("media_files_url_key")

    monkeypatch.setattr(pis, "_insert_media", bad_insert)

    with pytest.raises(psycopg2.errors.UniqueViolation):
        _download_once(
            url,
            cur,
            lambda u, timeout, stream: _mock_response(PNG_1X1, url=u),
            product_id=1,
            media_root=str(media_root),
            supplier_code="dclink",
        )


def test_non_duplicate_db_error_propagates(media_root, monkeypatch):
    from app.services.product_image_storage import _download_once

    url = "https://cdn.example.com/db-broken.png"
    conn = _PgLikeConn()
    cur = conn.cursor()
    monkeypatch.setattr(pis, "validate_remote_url", lambda u: None)

    def broken_insert(cur, **kwargs):
        raise psycopg2.errors.UndefinedColumn("column \"nope\" does not exist")

    monkeypatch.setattr(pis, "_insert_media", broken_insert)

    with pytest.raises(psycopg2.errors.UndefinedColumn):
        _download_once(
            url,
            cur,
            lambda u, timeout, stream: _mock_response(PNG_1X1, url=u),
            product_id=1,
            media_root=str(media_root),
            supplier_code="dclink",
        )


def test_unique_violation_without_savepoint_recovery_blocks_followup_select():
    """Documents the production failure mode: SELECT after 23505 without rollback."""
    conn = _PgLikeConn()
    cur = conn.cursor()
    sha = "abc123"
    rel = f"supplier-images/dclink/{sha}.png"
    conn.storage_paths.add(rel)
    conn.media[1] = {
        "id": 1,
        "storage_path": rel,
        "url": f"/media/{rel}",
        "sha256": sha,
        "source_url": "https://old.example/x.png",
    }
    with pytest.raises(psycopg2.errors.UniqueViolation):
        cur.execute(
            """INSERT INTO media_files
               (filename, storage_path, url, mime_type, size_bytes,
                width, height, sha256, source_url, created_at, updated_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,NOW(),NOW())""",
            (
                f"{sha}.png",
                rel,
                f"/media/{rel}",
                "image/png",
                1,
                1,
                1,
                sha,
                "https://cdn.example.com/new.png",
            ),
        )
    with pytest.raises(psycopg2.errors.InFailedSqlTransaction):
        pis.lookup_by_sha256(cur, sha)


def test_nested_import_savepoint_survives_storage_path_race(
    media_root, monkeypatch
):
    """ImportRunner-style outer savepoint stays usable after image 23505 recovery."""
    import hashlib

    from app.services.product_image_storage import _download_once

    sha = hashlib.sha256(PNG_1X1).hexdigest()
    rel = f"supplier-images/dclink/{sha}.png"
    abs_path = media_root / rel
    abs_path.parent.mkdir(parents=True, exist_ok=True)
    abs_path.write_bytes(PNG_1X1)

    conn = _PgLikeConn()
    conn.storage_paths.add(rel)
    conn.media[99] = {
        "id": 99,
        "filename": f"{sha}.png",
        "storage_path": rel,
        "url": f"/media/{rel}",
        "sha256": sha,
        "source_url": "https://cdn.example.com/preexisting.png",
    }
    cur = conn.cursor()
    monkeypatch.setattr(pis, "validate_remote_url", lambda u: None)

    cur.execute("SAVEPOINT batch_product_0")
    first = _download_once(
        "https://cdn.example.com/nested-race.png",
        cur,
        lambda u, timeout, stream: _mock_response(PNG_1X1, url=u),
        product_id=1,
        media_root=str(media_root),
        supplier_code="dclink",
    )
    cur.execute("RELEASE SAVEPOINT batch_product_0")
    assert isinstance(first, StoredImage)

    cur.execute("SAVEPOINT batch_product_1")
    second = _download_once(
        "https://cdn.example.com/fresh.png",
        cur,
        lambda u, timeout, stream: _mock_response(PNG_1X1, url=u),
        product_id=2,
        media_root=str(media_root),
        supplier_code="dclink",
    )
    cur.execute("RELEASE SAVEPOINT batch_product_1")
    assert isinstance(second, StoredImage)
    assert conn.aborted is False
