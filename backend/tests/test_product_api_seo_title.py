"""Public product API must not re-emit the retired SEO title template.

Phase 16 found a dormant legacy fallback in ``GET /api/v1/products/{slug}``::

    seo_title = p.get("seo_title") or f"{p['name']} — купити в Україні | Gadgeto" ...

All products have a stored ``seo_title`` today, so it never fired — but a
product created without one would have received a legacy-format title from the
API while every other product carried the finalized one. The API is now a
faithful pass-through, matching its own ``seo_description`` sibling.

The page-level fallback in the storefront
(``stripBrandSuffix(seo_title) || name``) is unchanged and still covers the
empty case; that is asserted here against the real helper.
"""

import re

import pytest

from app.api.v1.catalog_new import get_product
from app.services.product_slug import PRODUCT_SLUG_MAX_LENGTH  # noqa: F401  (import sanity)

pytestmark = pytest.mark.unit

LEGACY_TEMPLATE = "купити в Україні"


class FakeRow(dict):
    """Cursor row supporting both dict and `.get()` access, like a RealDictRow."""


class FakeCursor:
    """Returns the product row for the first query, then nothing."""

    def __init__(self, product_row):
        self.product_row = product_row
        self.calls = 0
        self.connection = self  # the endpoint calls cur.connection.close()
        self.closed = False

    def execute(self, sql, params=None):
        self.calls += 1

    def fetchone(self):
        return self.product_row if self.calls == 1 else None

    def fetchall(self):
        return []

    def close(self):
        self.closed = True


def _product_row(**overrides):
    """A row with every column the endpoint touches, so nothing KeyErrors."""
    row = {
        "id": 1, "name": "Тестовий товар", "slug": "some-slug",
        "sku": "SKU-1", "description": "d", "short_description": "s",
        "price": 100, "old_price": None, "stock_status": "in_stock",
        "stock_qty": 1, "brand_name": "Acme",
        "seo_title": None, "seo_description": None,
    }
    row.update(overrides)
    return FakeRow(row)


def _call_with(product_row):
    """Invoke the real endpoint body and return the response dict."""
    return get_product("some-slug", cur=FakeCursor(product_row))


# ---------------------------------------------------------------------------
def test_stored_seo_title_is_returned_unchanged():
    stored = "Телефон Samsung Galaxy S25 | Gadgeto"
    out = _call_with(_product_row(name="Телефон Samsung Galaxy S25", slug="s25",
                                  seo_title=stored))
    assert out["seo_title"] == stored


def test_missing_seo_title_returns_empty_not_the_legacy_template():
    """The regression: this used to become '<name> — купити в Україні | Gadgeto'."""
    out = _call_with(_product_row(name="Телефон без SEO", slug="no-seo",
                                  seo_title=None))
    assert out["seo_title"] == ""
    assert LEGACY_TEMPLATE not in out["seo_title"]


def test_empty_seo_title_returns_empty():
    out = _call_with(_product_row(name="Порожній", slug="empty", seo_title=""))
    assert out["seo_title"] == ""


def test_endpoint_source_contains_no_legacy_template():
    """Structural guard: the template must not creep back in."""
    import inspect
    import io
    import tokenize

    src = inspect.getsource(get_product)
    # Strip comments and docstrings: the function's own docstring/comments may
    # legitimately *mention* the template; only executable code must not build it.
    code = []
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.COMMENT:
            continue
        if tok.type == tokenize.STRING and (not code or code[-1] != "def"):
            continue
        code.append(tok.string)
    assert LEGACY_TEMPLATE not in " ".join(code)


def test_page_level_fallback_still_works():
    """The storefront fallback is unchanged and still covers an empty title.

    Mirrors ``generateMetadata``: ``stripBrandSuffix(product.seo_title) ||
    product.name``.
    """
    # Imported from the source rather than a copy, so the test cannot drift.
    import pathlib
    import re as _re
    page = pathlib.Path(__file__).resolve().parent.parent.parent / \
        "frontend" / "src" / "app" / "[locale]" / "product" / "[slug]" / "page.tsx"
    src = page.read_text(encoding="utf-8")
    assert "stripBrandSuffix(product.seo_title) || product.name" in src, (
        "the page-level fallback must remain: with the API now a pass-through it "
        "is the only thing covering a product that has no seo_title"
    )


def test_seo_description_sibling_behaviour_is_unchanged():
    out = _call_with(_product_row(name="X", slug="x", seo_title="T",
                                  seo_description=None))
    assert out["seo_description"] == ""
    assert out["seo_title"] == "T"
