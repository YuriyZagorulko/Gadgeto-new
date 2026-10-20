"""Shared product-image eligibility: unit tests (no database, no HTTP)."""

import os

import pytest

from app.channels.image_eligibility import (
    first_usable_image,
    has_usable_image,
    is_image_row_usable,
    is_local_media_url,
    is_usable_supplier_image_url,
    local_media_abs_path,
    usable_image_urls,
)


@pytest.fixture()
def media_root(tmp_path):
    root = tmp_path / "media"
    (root / "supplier-images" / "dc-link").mkdir(parents=True)
    real = root / "supplier-images" / "dc-link" / "abc123.jpg"
    real.write_bytes(b"\xff\xd8\xff fake-jpeg")
    return str(root), "supplier-images/dc-link/abc123.jpg"


def _local(url):
    return {"url": url, "is_suppressed": False}

def test_existing_local_image_included(media_root):
    root, rel = media_root
    assert is_image_row_usable(_local("/media/" + rel), root) is True
    assert has_usable_image([_local("/media/" + rel)], root) is True


def test_missing_local_file_excluded(media_root):
    root, _rel = media_root
    row = _local("/media/supplier-images/dc-link/gone.jpg")
    assert is_image_row_usable(row, root) is False
    assert has_usable_image([row], root) is False
    assert usable_image_urls([row], root) == []


def test_supplier_cdn_url_included_without_local_file(media_root):
    root, _rel = media_root
    row = {"url": "https://cdn.supplier.example/p/1.jpg",
           "is_suppressed": False}
    assert is_image_row_usable(row, root) is True
    assert usable_image_urls([row], root) == [row["url"]]


def test_blank_image_url_excluded(media_root):
    root, _rel = media_root
    for blank in ("", "   ", None):
        assert is_image_row_usable(
            {"url": blank, "is_suppressed": False}, root) is False
    assert has_usable_image(
        [{"url": "", "is_suppressed": False}], root) is False


def test_primary_missing_but_secondary_exists(media_root):
    root, rel = media_root
    rows = [
        {"url": "/media/supplier-images/dc-link/missing.jpg",
         "is_suppressed": False},
        _local("/media/" + rel),
    ]
    first = first_usable_image(rows, root)
    assert first is not None and first["url"] == "/media/" + rel
    assert usable_image_urls(rows, root) == ["/media/" + rel]


def test_suppressed_images_never_qualify(media_root):
    root, rel = media_root
    assert is_image_row_usable(
        {"url": "/media/" + rel, "is_suppressed": True}, root) is False
    assert is_image_row_usable(
        {"url": "https://cdn.example.com/x.jpg",
         "is_suppressed": True}, root) is False


def test_no_http_requests_for_supplier_urls(media_root, monkeypatch):
    import app.channels.image_eligibility as mod

    root, _rel = media_root
    monkeypatch.setattr(mod.os.path, "isfile",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("isfile must not be called")))
    row = {"url": "https://cdn.example.com/remote.jpg",
           "is_suppressed": False}
    assert is_image_row_usable(row, root) is True


def test_path_traversal_cannot_escape_media_root(media_root):
    root, _rel = media_root
    assert local_media_abs_path("/media/../../etc/passwd", root) is None
    assert local_media_abs_path("/etc/passwd", root) is None
    assert local_media_abs_path("/media/%2e%2e/%2e%2e/x", root) is None
    assert is_local_media_url("photo.jpg") is False
    assert is_local_media_url("//cdn.example.com/x.jpg") is False
    assert is_local_media_url("https://cdn.example.com/x.jpg") is False
    assert is_local_media_url("/media/a.jpg") is True


def test_supplier_url_syntax_rules():
    assert is_usable_supplier_image_url("https://cdn.example.com/x.jpg")
    assert is_usable_supplier_image_url("http://cdn.example.com/x.jpg")
    assert not is_usable_supplier_image_url("/media/a.jpg")
    assert not is_usable_supplier_image_url("photo.jpg")
    assert not is_usable_supplier_image_url("//cdn.example.com/x.jpg")
    assert not is_usable_supplier_image_url("data:image/png;base64,x")
    assert not is_usable_supplier_image_url("http://")


def test_mixed_dataset_counts(media_root):
    root, rel = media_root
    rows = [
        _local("/media/" + rel),
        {"url": "https://cdn.example.com/s.jpg", "is_suppressed": False},
        _local("/media/supplier-images/dc-link/missing.jpg"),
        {"url": "  ", "is_suppressed": False},
        {"url": "https://cdn.example.com/h.jpg", "is_suppressed": True},
    ]
    assert usable_image_urls(rows, root) == [
        "/media/" + rel, "https://cdn.example.com/s.jpg"]
    assert has_usable_image(rows, root) is True
    assert has_usable_image(rows[2:], root) is False


def test_no_stock_logic_in_this_module():
    import inspect

    import app.channels.image_eligibility as mod

    src = inspect.getsource(mod)
    for token in ("stock_status", "in_stock", "is_active", "PUBLISHED"):
        assert token not in src
