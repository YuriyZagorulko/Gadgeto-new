"""Unit tests for the supplier image URL normalization applied on import.

ERC publishes its catalogue images on the legacy ``http://www.erc.ua`` origin.
That host answers 301 and, on the HTTPS storefront, those URLs are blocked as
mixed content.  ``https://service-fw.erc.ua`` serves byte-identical files under
the same paths, so only the origin is rewritten.

These tests pin the rewrite down to that one exact origin: the path, the query
string and every other host must survive untouched, and a lookalike host must
never be rewritten.
"""

from app.imports.import_runner import _normalize_supplier_image_url


def test_erc_url_is_moved_to_the_https_origin():
    """The documented case: legacy origin -> current HTTPS origin."""
    assert _normalize_supplier_image_url(
        "http://www.erc.ua/i/goods/24HPOW.jpg"
    ) == "https://service-fw.erc.ua/i/goods/24HPOW.jpg"


def test_other_supplier_hosts_are_untouched():
    """Every other supplier host passes through unchanged."""
    for url in (
        "https://source.dclink.com.ua/images/1715353-519334-06.jpg",
        "https://b2b.yugcontract.ua/fileslibrary/products/1788059/2964206.jpg",
        "https://cdn.it-link.ua/assets/files/images/prods/00145582.jpg",
        "http://example.com/i/goods/24HPOW.jpg",
    ):
        assert _normalize_supplier_image_url(url) == url


def test_https_erc_url_is_not_rewritten():
    """Only the exact legacy origin is mapped; an already-HTTPS URL is stable."""
    assert _normalize_supplier_image_url(
        "https://www.erc.ua/i/goods/24HPOW.jpg"
    ) == "https://www.erc.ua/i/goods/24HPOW.jpg"


def test_lookalike_host_is_not_rewritten():
    """A host that merely starts with the mapped string must not be rewritten."""
    for url in (
        "http://www.erc.ua.evil.example/i/goods/x.jpg",
        "http://www.erc.uatop.com/i/goods/x.jpg",
        "http://www.erc.ua:8080/i/goods/x.jpg",
    ):
        assert _normalize_supplier_image_url(url) == url


def test_path_and_query_are_preserved_byte_for_byte():
    """Everything after the origin — path, encoding, query — survives verbatim."""
    cases = [
        "http://www.erc.ua/i/goods/01A426.jpg",
        "http://www.erc.ua/i/goods/XV1681%5e01.jpg",
        "http://www.erc.ua/i/goods/A-CC-BR.jpg",
        "http://www.erc.ua/i/goods/5133005001.jpg?w=200&h=200",
        "http://www.erc.ua/i/goods/sp%20ace/na%2Bme.jpg#frag",
    ]
    for url in cases:
        legacy_path = url[len("http://www.erc.ua"):]
        assert _normalize_supplier_image_url(url) == (
            "https://service-fw.erc.ua" + legacy_path
        )
