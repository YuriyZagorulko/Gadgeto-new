"""Royal Toys supplier integration tests (no live site or secrets)."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.imports.registry import SUPPLIERS
from app.imports.royaltoys_importer import RoyalToysImporter
from app.suppliers.royaltoys.client import (
    _find_latest_export_link,
    _normalize_href,
    _validate_credentials,
    _wait_for_generation,
    GENERATION_POLL_TIMEOUT_SECONDS,
)
from app.suppliers.royaltoys.download import (
    download_price_list,
    _looks_like_xml_price,
)
from app.imports.pricing_service import find_markup_multiplier, calculate_price
from app.suppliers.royaltoys.exceptions import (
    AuthenticationError,
    ConfigurationError,
    DownloadError,
    GenerationTimeout,
)
from app.suppliers.royaltoys.lock import RoyalToysImportBusyError, royal_toys_import_lock

_MIGRATION_RELATIVE = ("migrations", "versions", "073_royaltoys_supplier.py")

_MINIMAL_YML = """<?xml version="1.0" encoding="UTF-8"?>
<yml_catalog date="2026-01-01">
  <shop>
    <categories>
      <category id="10">Іграшки</category>
    </categories>
    <offers>
      <offer id="1" available="true">
        <vendorCode>RT-001</vendorCode>
        <name>Test Toy</name>
        <vendor>BrandX</vendor>
        <categoryId>10</categoryId>
        <price>100</price>
        <currencyId>UAH</currencyId>
        <picture>https://cdn.example/toy.jpg</picture>
        <param name="Колір">Червоний</param>
      </offer>
    </offers>
  </shop>
</yml_catalog>
"""

# Royal Toys–style YML: description element + stock_quantity (no param "Опис").
_ROYAL_TOYS_STYLE_YML = """<?xml version="1.0" encoding="UTF-8"?>
<yml_catalog date="2026-01-01">
  <shop>
    <currencies><currency id="UAH" rate="1"/></currencies>
    <categories><category id="10">Іграшки</category></categories>
    <offers>
      <offer id="1" available="true">
        <vendorCode>RT-STOCK-1</vendorCode>
        <name>Sample</name>
        <vendor>BrandX</vendor>
        <categoryId>10</categoryId>
        <price>800</price>
        <currencyId>UAH</currencyId>
        <stock_quantity>5</stock_quantity>
        <description>Sample product description</description>
        <param name="Вік">3+</param>
      </offer>
      <offer id="2" available="true">
        <vendorCode>RT-STOCK-0</vendorCode>
        <name>Out</name>
        <vendor>BrandX</vendor>
        <categoryId>10</categoryId>
        <price>100</price>
        <currencyId>UAH</currencyId>
        <stock_quantity>0</stock_quantity>
      </offer>
    </offers>
  </shop>
</yml_catalog>
"""


def _load_migration():
    for parent in Path(__file__).resolve().parents:
        candidate = parent.joinpath(*_MIGRATION_RELATIVE)
        if candidate.is_file():
            spec = importlib.util.spec_from_file_location("royaltoys_seed_073", candidate)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    pytest.skip("073_royaltoys_supplier migration file not found")


def _make_resolver():
    from app.imports.mapping_resolver import MappingResolver

    r = object.__new__(MappingResolver)
    r.supplier_code = "royaltoys"
    r.cats = {"Іграшки": {"active": True, "internal_name": "Іграшки"}}
    r.cats_by_ext = {"10": {"active": True, "internal_name": "Іграшки"}}
    r.attrs = {}
    r.values = {}
    r.attrs_by_ext = {}
    r.values_by_ext = {}
    return r


# ── registry / identity ─────────────────────────────────────────────────────


def test_royaltoys_registered_in_supplier_registry():
    assert "royaltoys" in SUPPLIERS
    assert SUPPLIERS["royaltoys"]["name"] == "Royal Toys"
    assert SUPPLIERS["royaltoys"]["importer"] is RoyalToysImporter


def test_royaltoys_identity_constants():
    assert RoyalToysImporter.SUPPLIER_CODE == "royaltoys"
    assert RoyalToysImporter.SUPPLIER_ID == 6
    assert RoyalToysImporter.SKU_PREFIX == "RTOY-"


# ── credentials ─────────────────────────────────────────────────────────────


def test_validate_credentials_missing():
    with pytest.raises(ConfigurationError):
        _validate_credentials("", "secret")


def test_validate_credentials_placeholder_login():
    with pytest.raises(ConfigurationError):
        _validate_credentials("your_login", "real-password-here")


def test_validate_credentials_placeholder_password_chars():
    with pytest.raises(ConfigurationError):
        _validate_credentials("user@example.com", "pass<word")


# ── export link discovery (DOM doubles) ─────────────────────────────────────


def _anchor(href: str, text: str = ""):
    node = MagicMock()
    node.get_attribute.return_value = href
    node.text_content.return_value = text
    return node


def test_find_latest_export_link_prefers_download_href():
    page = MagicMock()
    page.url = "https://royaltoys.com.ua/my/export/v2/"
    loc = MagicMock()
    loc.count.return_value = 2
    loc.nth.side_effect = lambda i: _anchor(
        "/my/export/download/abc.xml" if i == 0 else "#section",
        "скачать" if i == 0 else "",
    )
    page.locator.return_value = loc
    assert _find_latest_export_link(page) == "/my/export/download/abc.xml"


def test_normalize_href_makes_absolute():
    page = MagicMock()
    page.url = "https://royaltoys.com.ua/my/export/v2/"
    assert _normalize_href(page, "/files/pricelist.xml").startswith(
        "https://royaltoys.com.ua"
    )


def test_wait_for_generation_times_out(monkeypatch):
    page = MagicMock()
    page.url = "https://royaltoys.com.ua/my/export/v2/"
    monkeypatch.setattr(
        "app.suppliers.royaltoys.client._find_latest_export_link",
        lambda _page: None,
    )
    clock = {"t": 0.0}

    def _time():
        clock["t"] += 400.0
        return clock["t"]

    monkeypatch.setattr("app.suppliers.royaltoys.client.time.time", _time)
    monkeypatch.setattr("app.suppliers.royaltoys.client.time.sleep", lambda _s: None)
    with pytest.raises(GenerationTimeout):
        _wait_for_generation(page)


def test_wait_for_generation_detects_auth_redirect(monkeypatch):
    page = MagicMock()
    page.url = "https://royaltoys.com.ua/auth/email/"
    monkeypatch.setattr(
        "app.suppliers.royaltoys.client._find_latest_export_link",
        lambda _page: None,
    )
    monkeypatch.setattr("app.suppliers.royaltoys.client.time.time", lambda: 1.0)
    monkeypatch.setattr("app.suppliers.royaltoys.client.time.sleep", lambda _s: None)
    with pytest.raises(AuthenticationError):
        _wait_for_generation(page)


# ── HTTP download ───────────────────────────────────────────────────────────


class _StreamResponse:
    def __init__(self, status_code: int, body: bytes, headers=None):
        self.status_code = status_code
        self.headers = headers or {}
        self._body = body

    def iter_content(self, chunk_size=8192):
        yield self._body

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def test_download_price_list_success(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "app.suppliers.royaltoys.download._validate_credentials",
        lambda *_a, **_k: None,
    )
    xml_bytes = _MINIMAL_YML.encode("utf-8")
    session = MagicMock()
    session.get.return_value = _StreamResponse(
        200, xml_bytes, headers={"Content-Type": "application/xml"}
    )

    monkeypatch.setattr(
        "app.suppliers.royaltoys.download.requests.Session",
        lambda: session,
    )
    target = tmp_path / "royaltoys_1.xml"
    path = download_price_list("https://example.com/export.xml", target)
    assert path == target
    assert target.read_bytes().startswith(b"<?xml")


def test_download_price_list_rejects_html(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "app.suppliers.royaltoys.download._validate_credentials",
        lambda *_a, **_k: None,
    )
    session = MagicMock()
    session.get.return_value = _StreamResponse(
        200, b"<html>login</html>", headers={"Content-Type": "text/html"}
    )
    monkeypatch.setattr(
        "app.suppliers.royaltoys.download.requests.Session",
        lambda: session,
    )
    with pytest.raises(DownloadError, match="HTML"):
        download_price_list("https://example.com/x", tmp_path / "f.xml")


def test_download_price_list_http_error(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "app.suppliers.royaltoys.download._validate_credentials",
        lambda *_a, **_k: None,
    )
    session = MagicMock()
    session.get.return_value = _StreamResponse(503, b"err")
    monkeypatch.setattr(
        "app.suppliers.royaltoys.download.requests.Session",
        lambda: session,
    )
    with pytest.raises(DownloadError, match="503"):
        download_price_list("https://example.com/x", tmp_path / "f.xml")


def test_download_price_list_invalid_xml_header(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "app.suppliers.royaltoys.download._validate_credentials",
        lambda *_a, **_k: None,
    )
    session = MagicMock()
    session.get.return_value = _StreamResponse(
        200, b"not-xml", headers={"Content-Type": "application/octet-stream"}
    )
    monkeypatch.setattr(
        "app.suppliers.royaltoys.download.requests.Session",
        lambda: session,
    )
    with pytest.raises(DownloadError, match="XML/YML price list"):
        download_price_list("https://example.com/x", tmp_path / "f.xml")


# ── importer pipeline ───────────────────────────────────────────────────────


def test_download_feed_requires_job_feed_path():
    importer = RoyalToysImporter()
    with pytest.raises(RuntimeError, match="assign_job_feed_path"):
        importer.download_feed()


def test_assign_job_feed_path_does_not_preset_feed_path(tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "SUPPLIER_FEEDS_DIR", str(tmp_path))
    importer = RoyalToysImporter()
    importer.assign_job_feed_path(3)
    assert importer.feed_path is None
    assert importer._target_feed_path is not None


def test_download_feed_happy_path(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPPLIER_FEEDS_DIR", str(tmp_path))
    from app.core import config as core_config

    monkeypatch.setattr(core_config.settings, "SUPPLIER_FEEDS_DIR", str(tmp_path))

    feed_file = tmp_path / "royaltoys" / "royaltoys_99.xml"
    def _fake_download(_url, path):
        path.write_bytes(_MINIMAL_YML.encode("utf-8"))
        return path

    importer = RoyalToysImporter(
        generate_export_callable=lambda: "https://example.com/pricelist.xml",
        download_callable=_fake_download,
    )
    importer.assign_job_feed_path(99)
    path = importer.download_feed()
    assert path == str(feed_file)
    assert feed_file.is_file()


def test_download_feed_auth_failure(tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "SUPPLIER_FEEDS_DIR", str(tmp_path))

    def _fail():
        raise AuthenticationError("bad login")

    importer = RoyalToysImporter(generate_export_callable=_fail)
    importer.assign_job_feed_path(1)
    with pytest.raises(RuntimeError, match="аутентифікації"):
        importer.download_feed()


def test_run_parses_royaltoys_style_description_and_stock(tmp_path):
    feed = tmp_path / "feed.xml"
    feed.write_text(_ROYAL_TOYS_STYLE_YML, encoding="utf-8")
    importer = RoyalToysImporter(feed_path=str(feed))
    importer.resolver = _make_resolver()
    products = list(importer.run("full").products)
    by_sku = {p.supplier_sku: p for p in products}
    assert by_sku["RT-STOCK-1"].description == "Sample product description"
    assert by_sku["RT-STOCK-1"].stock_qty == 5
    assert by_sku["RT-STOCK-1"].in_stock is True
    assert by_sku["RT-STOCK-0"].stock_qty == 0
    assert by_sku["RT-STOCK-0"].in_stock is False
    assert by_sku["RT-STOCK-1"].price == calculate_price(
        price_uah=800.0, supplier_code="royaltoys"
    )


def test_run_parses_yml_fixture(tmp_path, monkeypatch):
    feed = tmp_path / "feed.xml"
    feed.write_text(_MINIMAL_YML, encoding="utf-8")
    importer = RoyalToysImporter(feed_path=str(feed))
    importer.resolver = _make_resolver()
    stats = importer.run("full")
    products = list(stats.products)
    assert len(products) == 1
    assert products[0].sku == "RTOY-RT-001"
    assert products[0].supplier_sku == "RT-001"
    assert products[0].category_path == "Іграшки"


def test_sync_dictionaries_caches_feed(tmp_path, monkeypatch):
    feed = tmp_path / "feed.xml"
    feed.write_text(_MINIMAL_YML, encoding="utf-8")
    importer = RoyalToysImporter(feed_path=str(feed))
    stats = importer.sync_dictionaries("full")
    assert stats["categories_synced"] >= 0
    assert importer._cached_xml_path == str(feed)


def test_importer_service_prepares_feed_path(tmp_path, monkeypatch):
    from app.core.config import settings
    from app.imports import importer_service as svc

    monkeypatch.setattr(settings, "SUPPLIER_FEEDS_DIR", str(tmp_path))
    importer = RoyalToysImporter()
    svc._prepare_importer(importer, "royaltoys", job_id=42)
    assert str(importer._target_feed_path).endswith("royaltoys_42.xml")
    assert importer.feed_path is None


def test_cleanup_removes_job_feed(tmp_path, monkeypatch):
    from app.core.config import settings
    from app.imports import importer_service as svc

    monkeypatch.setattr(settings, "SUPPLIER_FEEDS_DIR", str(tmp_path))
    feed_dir = tmp_path / "royaltoys"
    feed_dir.mkdir(parents=True)
    feed = feed_dir / "royaltoys_7.xml"
    feed.write_text(_MINIMAL_YML, encoding="utf-8")
    svc._cleanup_supplier_temp_files("royaltoys", job_id=7)
    assert not feed.exists()


def test_import_lock_blocks_second_holder(tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "SUPPLIER_FEEDS_DIR", str(tmp_path))
    with royal_toys_import_lock():
        with pytest.raises(RoyalToysImportBusyError):
            with royal_toys_import_lock():
                pass


def test_generation_timeout_constant_is_300_seconds():
    assert GENERATION_POLL_TIMEOUT_SECONDS == 300


def test_xml_header_accepts_bom_and_yml_root():
    bom_xml = b"\xef\xbb\xbf<?xml version=\"1.0\"?><yml_catalog/>"
    assert _looks_like_xml_price(bom_xml) is True
    assert _looks_like_xml_price(b"<yml_catalog><shop/></yml_catalog>") is True


def test_xml_header_rejects_html():
    assert _looks_like_xml_price(b"<!DOCTYPE html><html><body>Login</body></html>") is False


def test_royaltoys_markup_uses_global_rules_when_no_supplier_rules():
    rules = [
        {
            "supplier_code": "*",
            "category_id": None,
            "price_threshold": 999999999,
            "multiplier": 1.25,
            "is_active": True,
        },
    ]
    assert find_markup_multiplier(500, supplier_code="royaltoys", rules=rules) == 1.25


def test_royaltoys_markup_prefers_supplier_specific_rules():
    rules = [
        {
            "supplier_code": "royaltoys",
            "category_id": None,
            "price_threshold": 999999999,
            "multiplier": 1.42,
            "is_active": True,
        },
        {
            "supplier_code": "*",
            "category_id": None,
            "price_threshold": 999999999,
            "multiplier": 1.25,
            "is_active": True,
        },
    ]
    assert find_markup_multiplier(500, supplier_code="royaltoys", rules=rules) == 1.42


def test_royaltoys_empty_rules_fallback_multiplier():
    assert find_markup_multiplier(100, supplier_code="royaltoys", rules=[]) == 1.30


def test_royaltoys_parse_uses_supplier_code_for_markup(monkeypatch, tmp_path):
    """parse_offers must pass supplier_code=royaltoys, not itlink."""
    feed = tmp_path / "feed.xml"
    feed.write_text(_MINIMAL_YML, encoding="utf-8")
    seen: list[str] = []

    import app.imports.itlink as itlink_module

    def _capture_price(**kwargs):
        seen.append(kwargs.get("supplier_code"))
        return 10000

    monkeypatch.setattr(itlink_module, "calculate_price", _capture_price)
    monkeypatch.setattr(itlink_module, "calculate_old_price", lambda **kw: None)
    monkeypatch.setattr(itlink_module, "find_markup_multiplier", lambda *a, **k: 1.0)

    importer = RoyalToysImporter(feed_path=str(feed))
    importer.resolver = _make_resolver()
    list(importer.run("full").products)
    assert seen == ["royaltoys"]


def test_single_download_per_job_via_cached_xml(tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "SUPPLIER_FEEDS_DIR", str(tmp_path))
    feed = tmp_path / "royaltoys" / "royaltoys_1.xml"
    feed.parent.mkdir(parents=True)
    feed.write_text(_MINIMAL_YML, encoding="utf-8")
    counts = {"dl": 0}

    def fake_download(self):
        counts["dl"] += 1
        return str(feed)

    monkeypatch.setattr(RoyalToysImporter, "download_feed", fake_download)
    importer = RoyalToysImporter()
    importer.assign_job_feed_path(1)
    importer.sync_dictionaries("full")
    assert counts["dl"] == 1
    assert importer._cached_xml_path == str(feed)
    importer.run("full")
    assert counts["dl"] == 1


def test_download_feed_failure_removes_partial_files(tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "SUPPLIER_FEEDS_DIR", str(tmp_path))

    def _boom(_url, path):
        path.write_bytes(b"partial")
        raise DownloadError("HTTP 503")

    importer = RoyalToysImporter(
        generate_export_callable=lambda: "https://example.com/x",
        download_callable=_boom,
    )
    importer.assign_job_feed_path(5)
    with pytest.raises(RuntimeError):
        importer.download_feed()
    feed = tmp_path / "royaltoys" / "royaltoys_5.xml"
    assert not feed.exists()


@pytest.mark.integration
def test_royaltoys_seed_migration_creates_supplier_id_6(db_cursor):
    migration = _load_migration()
    cur = db_cursor
    cur.execute("DELETE FROM supplier_categories WHERE supplier_id = 6")
    cur.execute("DELETE FROM supplier_attributes WHERE supplier_id = 6")
    cur.execute("DELETE FROM suppliers WHERE code = 'royaltoys' OR id = 6")
    cur.execute(migration.UPGRADE_SQL)
    cur.execute(
        "SELECT id, code, name, enabled FROM suppliers WHERE code = 'royaltoys'"
    )
    rows = [tuple(r.values()) for r in cur.fetchall()]
    assert rows == [(6, "royaltoys", "Royal Toys", False)]
    cur.execute(migration.UPGRADE_SQL)
    cur.execute("SELECT COUNT(*) AS c FROM suppliers WHERE code = 'royaltoys'")
    assert cur.fetchone()["c"] == 1
    cur.execute("DELETE FROM supplier_categories WHERE supplier_id = 6")
    cur.execute("DELETE FROM supplier_attributes WHERE supplier_id = 6")
    cur.execute("DELETE FROM suppliers WHERE code = 'royaltoys'")
