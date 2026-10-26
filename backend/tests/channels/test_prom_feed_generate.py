"""Prom.ua ``generate_feed`` — public base URL and safe publish guards."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from xml.etree.ElementTree import fromstring

from app.channels.prom.feed import (
    _build_xml,
    _require_image_base_for_local_media,
    generate_feed,
    resolve_prom_image_base,
)
from app.channels.rozetka.payload import final_stock_quantity


def _product(**overrides) -> dict:
    base = {
        "id": 42,
        "name": "Тест",
        "sku": "SKU-42",
        "price": 10000,
        "stock_qty": 0,
        "stock_status": "in_stock",
        "product_status": "PUBLISHED",
        "external_category_id": "2001",
        "brand_name": "Brand",
        "image_urls": [],
        "export_price": 100.0,
    }
    base.update(overrides)
    base["export_qty"] = final_stock_quantity(base)
    base["available"] = base["export_qty"] > 0
    return base


@pytest.mark.unit
def test_resolve_prom_image_base_prefers_explicit_override(monkeypatch):
    monkeypatch.setattr(
        "app.tasks.state.export_public_base_url",
        lambda: "https://from-settings.example",
    )
    assert resolve_prom_image_base("https://explicit.example") == (
        "https://explicit.example"
    )


@pytest.mark.unit
def test_resolve_prom_image_base_uses_export_public_base_url(monkeypatch):
    monkeypatch.setattr(
        "app.tasks.state.export_public_base_url",
        lambda: "https://gadgeto.com.ua",
    )
    assert resolve_prom_image_base("") == "https://gadgeto.com.ua"


@pytest.mark.unit
def test_local_media_urls_absolutized_in_xml():
    product = _product(image_urls=[
        "/media/products/example.jpg",
        "https://cdn.example.com/keep.jpg",
    ])
    raw = _build_xml({"2001": "Cat"}, [product],
                     "https://gadgeto.com.ua").decode("utf-8")
    offer = fromstring(raw.split("?>", 1)[-1]).find(".//offer")
    pictures = [(el.text or "") for el in offer.findall("picture")]
    assert pictures == [
        "https://gadgeto.com.ua/media/products/example.jpg",
        "https://cdn.example.com/keep.jpg",
    ]


@pytest.mark.unit
def test_require_image_base_refuses_silent_local_drop():
    products = [_product(image_urls=["/media/products/x.jpg"])]
    with pytest.raises(ValueError, match="локальні зображення"):
        _require_image_base_for_local_media(products, "")


@pytest.mark.unit
def test_generate_feed_writes_local_pictures_with_configured_base(
        monkeypatch, tmp_path):
    out = tmp_path / "prom.xml"
    products = [_product(image_urls=["/media/products/example.jpg"])]
    categories = {"2001": "Cat"}

    monkeypatch.setattr(
        "app.tasks.state.export_public_base_url",
        lambda: "https://gadgeto.com.ua",
    )
    monkeypatch.setattr(
        "app.channels.prom.feed._fetch_feed_data",
        lambda cur, channel_id, resolver: (categories, products),
    )
    monkeypatch.setattr("app.channels.prom.feed.psycopg2.connect", MagicMock())

    result = generate_feed(output_path=str(out))

    assert result["product_count"] == 1
    raw = out.read_text(encoding="utf-8")
    assert "https://gadgeto.com.ua/media/products/example.jpg" in raw


@pytest.mark.unit
def test_generate_feed_empty_base_does_not_overwrite_existing_file(
        monkeypatch, tmp_path):
    out = tmp_path / "prom.xml"
    out.write_bytes(b"<yml_catalog>existing</yml_catalog>")
    products = [_product(image_urls=["/media/products/example.jpg"])]

    monkeypatch.setattr(
        "app.channels.prom.feed.resolve_prom_image_base",
        lambda _url="": "",
    )
    monkeypatch.setattr(
        "app.channels.prom.feed._fetch_feed_data",
        lambda cur, channel_id, resolver: ({"2001": "Cat"}, products),
    )
    monkeypatch.setattr("app.channels.prom.feed.psycopg2.connect", MagicMock())

    with pytest.raises(ValueError, match="локальні зображення"):
        generate_feed(output_path=str(out))

    assert out.read_bytes() == b"<yml_catalog>existing</yml_catalog>"


@pytest.mark.unit
def test_generate_feed_allows_https_only_without_public_base(
        monkeypatch, tmp_path):
    out = tmp_path / "prom.xml"
    products = [_product(image_urls=["https://source.dclink.com.ua/x.jpg"])]

    monkeypatch.setattr(
        "app.channels.prom.feed.resolve_prom_image_base",
        lambda _url="": "",
    )
    monkeypatch.setattr(
        "app.channels.prom.feed._fetch_feed_data",
        lambda cur, channel_id, resolver: ({"2001": "Cat"}, products),
    )
    monkeypatch.setattr("app.channels.prom.feed.psycopg2.connect", MagicMock())

    generate_feed(output_path=str(out))

    assert "https://source.dclink.com.ua/x.jpg" in out.read_text(encoding="utf-8")


@pytest.mark.unit
def test_manual_generate_feed_endpoint_delegates_to_generator(monkeypatch):
    """POST /channels/prom/generate-feed uses the shared generate_feed entry."""
    from app.api.admin import channels_prom

    monkeypatch.setattr(channels_prom, "is_prom_configured", lambda: True)
    monkeypatch.setattr(
        channels_prom,
        "generate_feed",
        lambda **kwargs: {
            "product_count": 1,
            "categories_count": 1,
            "path": "static/exports/prom.xml",
        },
    )

    result = channels_prom.generate_prom_feed(user={"id": 1})

    assert result["ok"] is True
    assert result["product_count"] == 1


@pytest.mark.unit
def test_channel_export_manual_uses_export_public_base_url(monkeypatch):
    """POST /export/channels/prom/export forwards the configured public base."""
    import asyncio
    from unittest.mock import MagicMock

    from app.api.admin.export import ExportRequest, PreviewSelection, start_export

    captured = {}

    def fake_generate(channel_id=0, public_base_url="", output_path=""):
        captured["public_base_url"] = public_base_url
        return {"product_count": 0, "path": "static/exports/prom.xml"}

    conn, cur = MagicMock(), MagicMock()
    cur.fetchone.return_value = {"id": 2, "code": "prom"}

    monkeypatch.setattr(
        "app.api.admin.export.admin_cursor",
        lambda: (conn, cur),
    )
    monkeypatch.setattr(
        "app.channels.registry.get_feed_generator",
        lambda code: fake_generate if code == "prom" else None,
    )
    monkeypatch.setattr(
        "app.channels.registry.is_feed_channel",
        lambda code: code == "prom",
    )
    monkeypatch.setattr(
        "app.channels.feed_run.feed_config_error",
        lambda code: None,
    )
    monkeypatch.setattr(
        "app.channels.feed_run.record_feed_export_run",
        lambda *a, **k: 1,
    )
    monkeypatch.setattr(
        "app.tasks.state.export_public_base_url",
        lambda: "https://gadgeto.com.ua",
    )

    body = ExportRequest(selection=PreviewSelection())
    asyncio.run(start_export("prom", body, user={"id": 1}))
    assert captured["public_base_url"] == "https://gadgeto.com.ua"


@pytest.mark.unit
def test_celery_export_passes_same_base_as_generate_feed(monkeypatch):
    """Catalog automation path must keep passing export_public_base_url()."""
    from app.tasks import channel_export

    captured = {}

    def fake_generate(channel_id=0, public_base_url="", output_path=""):
        captured["public_base_url"] = public_base_url
        return {"product_count": 1, "path": "static/exports/prom.xml"}

    monkeypatch.setattr(
        "app.channels.prom.feed.generate_feed",
        fake_generate,
    )
    monkeypatch.setattr(
        "app.tasks.channel_export.state.export_public_base_url",
        lambda: "https://gadgeto.com.ua",
    )
    monkeypatch.setattr(
        "app.tasks.channel_export.state.get_channel_by_code",
        lambda code: {"id": 2, "code": "prom", "name": "Prom.ua",
                      "is_enabled": True},
    )
    monkeypatch.setattr(
        "app.deploy.pipeline_guard.assert_pipeline_run_active",
        lambda run_id: (True, "ok"),
    )
    monkeypatch.setattr(
        channel_export, "_publish_feed_channel",
        lambda code, feed, run_id=0: {"status": "SUCCEEDED"},
    )
    monkeypatch.setattr(channel_export, "_record_feed_run", lambda *a, **k: 1)
    monkeypatch.setattr(
        channel_export.state, "append_run_log", lambda *a, **k: None,
    )
    monkeypatch.setattr(
        channel_export.state, "touch_catalog_run", lambda *a, **k: None,
    )
    monkeypatch.setattr(
        channel_export.state, "merge_channel_export_progress",
        lambda *a, **k: True,
    )

    channel_export._execute_channel_export("prom", run_id=1)
    assert captured["public_base_url"] == "https://gadgeto.com.ua"
