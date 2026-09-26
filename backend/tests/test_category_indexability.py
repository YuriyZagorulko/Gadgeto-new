"""Phase 6 — category indexability and sitemap policy.

The policy under test
---------------------
``services.category_indexability.is_category_indexable`` is the single source
of truth. The page metadata, the sitemap and the navigation sidebar all consume
the value the API returns from it, so they cannot drift apart.

The load-bearing principle
--------------------------
**Inventory is not an input to indexability.**

This store is supplier-driven: 16,206 of 23,110 products are currently
unavailable, and that changes with every feed. 77 *active* categories have no
product assignment at all yet are plainly intended taxonomy ("Портативні
рації", "Плоттер", "Файєрволи") sitting under real parents. Deindexing a
category because a supplier is temporarily out of stock would let a temporary
condition make a permanent SEO decision.

These tests therefore assert two things above all:

* a temporarily empty active category is indexable, and
* the same category with a large inventory is indexable *identically* — the
  function cannot even see a count, so a threshold could not sneak back in.
"""

import inspect

import pytest
from fastapi import HTTPException

from app.api.v1.catalog_new import get_category, list_categories
from app.services.category_indexability import (
    NOINDEX_EXCLUSIONS,
    REASON_DEFAULT,
    REASON_EXCLUDED,
    REASON_INACTIVE,
    indexability_fields,
    is_category_indexable,
)

from tests.test_category_counts import FakeCursor


# ===========================================================================
# 1. The core principle: inventory must not influence the verdict
# ===========================================================================


class TestInventoryIsNotAnInput:
    def test_function_signature_cannot_receive_a_product_count(self):
        """A structural guard: no count parameter exists to be used or misused."""
        params = set(inspect.signature(is_category_indexable).parameters)
        assert params == {"category_id", "is_active", "slug"}
        for forbidden in ("product_count", "count", "visible_count", "subtree"):
            assert forbidden not in params

    def test_temporarily_empty_category_stays_indexable(self):
        # The Phase 6 candidate set: real taxonomy, zero stock right now.
        assert is_category_indexable(148, is_active=True, slug="videokomutatory") == (
            True, REASON_DEFAULT,
        )
        assert is_category_indexable(215, is_active=True, slug="fayyervoly") == (
            True, REASON_DEFAULT,
        )

    def test_parent_with_descendant_inventory_stays_indexable(self):
        assert is_category_indexable(5, is_active=True, slug="komplektuyuchi") == (
            True, REASON_DEFAULT,
        )

    def test_inactive_category_is_not_indexable(self):
        """Inactive -> 404 (handled by the endpoint), never a noindexed 200."""
        for cid, slug in ((1, "uncategorized"), (226, "monitory-2")):
            assert is_category_indexable(cid, is_active=False, slug=slug) == (
                False, REASON_INACTIVE,
            )

    def test_verdict_is_identical_for_every_category_shape(self):
        """No category state may change the answer except active/exclusion."""
        for active in (True,):
            answers = {
                is_category_indexable(cid, is_active=active, slug=f"c{cid}")
                for cid in range(1, 500)
                if cid not in NOINDEX_EXCLUSIONS
            }
            assert answers == {(True, REASON_DEFAULT)}


# ===========================================================================
# 2. The exclusion registry
# ===========================================================================


class TestExclusionRegistry:
    def test_registry_is_empty_by_evidence_not_by_oversight(self):
        """Documented outcome: nothing met the "certain structural reason" bar.

        The registry is empty because the Phase 6 audit found no category with a
        *persistent structural* reason to be noindexed:
          * monitory-2 / uncategorized -> inactive, so 404 (not noindex);
          * ventylyatory-2 -> active duplicate awaiting business confirmation of
            which branch is canonical, so it stays indexed;
          * the 77 no-stock active categories -> ordinary taxonomy, correctly
            indexed.
        A future exclusion must be added here with a reason, which is exactly
        what makes this assertion safe to keep.
        """
        assert NOINDEX_EXCLUSIONS == {}

    def test_exclusion_would_flip_the_verdict(self):
        """The mechanism works, so a future business decision is one edit away."""
        NOINDEX_EXCLUSIONS[999999] = ("test", "temporary")
        try:
            assert is_category_indexable(999999, is_active=True) == (
                False, REASON_EXCLUDED,
            )
        finally:
            NOINDEX_EXCLUSIONS.clear()

    def test_inactive_wins_over_exclusion(self):
        """A 404 beats a noindex; the reason must reflect the stronger state."""
        NOINDEX_EXCLUSIONS[999999] = ("test", "temporary")
        try:
            assert is_category_indexable(999999, is_active=False) == (
                False, REASON_INACTIVE,
            )
        finally:
            NOINDEX_EXCLUSIONS.clear()

    def test_indexability_fields_shape(self):
        fields = indexability_fields(5, True, "komplektuyuchi")
        assert fields == {"is_indexable": True, "indexability_reason": REASON_DEFAULT}
        fields = indexability_fields(226, False, "monitory-2")
        assert fields == {"is_indexable": False, "indexability_reason": REASON_INACTIVE}


# ===========================================================================
# 3. The API publishes the verdict (so page/sitemap/nav share one value)
# ===========================================================================


ACTIVE_ROW = {
    "id": 5, "name": "Комплектуючі", "slug": "komplektuyuchi", "parent_id": 4,
    "description": "", "is_active": True, "seo_title": "T", "seo_description": "D",
}


class TestApiPublishesVerdict:
    def test_detail_endpoint_returns_the_fields(self):
        cur = FakeCursor([ACTIVE_ROW, [], None, [{"id": 5, "product_count": 1578}]])
        result = get_category("komplektuyuchi", cur)
        assert result["is_indexable"] is True
        assert result["indexability_reason"] == REASON_DEFAULT

    def test_temporarily_empty_category_is_published_as_indexable(self):
        """The headline regression: 0 products, still indexable."""
        empty = dict(ACTIVE_ROW, id=148, slug="videokomutatory", name="Відеокомутатори")
        cur = FakeCursor([empty, [], None, []])
        result = get_category("videokomutatory", cur)
        assert result["product_count"] == 0
        assert result["is_indexable"] is True, "zero stock must NOT noindex"

    def test_inactive_category_404s_and_never_reaches_a_page(self):
        cur = FakeCursor([])
        with pytest.raises(HTTPException) as exc:
            get_category("monitory-2", cur)
        assert exc.value.status_code == 404

    def test_tree_endpoint_stamps_every_node(self):
        cur = FakeCursor([
            [{"id": 1, "name": "R", "slug": "r", "parent_id": None,
              "is_active": True, "seo_title": ""}],
            [{"id": 1, "product_count": 2599}],
        ])
        node = list_categories(cur)["items"][0]
        assert node["is_indexable"] is True
        assert node["indexability_reason"] == REASON_DEFAULT

    def test_tree_endpoint_selects_is_active_for_the_policy(self):
        """The policy needs `is_active`; the query must therefore provide it."""
        cur = FakeCursor([[], []])
        list_categories(cur)
        assert "is_active" in cur.queries[0]

    def test_detail_endpoint_selects_is_active_for_the_policy(self):
        cur = FakeCursor([ACTIVE_ROW, [], None, []])
        get_category("komplektuyuchi", cur)
        assert "is_active" in cur.queries[0]


# ===========================================================================
# 4. Sitemap <-> indexability synchronisation
# ===========================================================================


class TestSitemapSynchronisation:
    def test_policy_is_the_only_source_for_both_consumers(self):
        """Both the page and the sitemap read the API flag — not their own logic.

        The page (robots meta) and the sitemap (URL inclusion) must consume the
        same server-side verdict; neither may re-derive indexability from
        inventory or from the DB row.
        """
        import pathlib

        root = pathlib.Path(__file__).resolve().parents[2]
        page = (root / "frontend/src/app/[locale]/catalog/[slug]/page.tsx").read_text(
            encoding="utf-8"
        )
        sitemap = (root / "frontend/src/app/sitemap/[id]/route.ts").read_text(
            encoding="utf-8"
        )

        # Page: emits noindex,follow only when the API says so.
        assert "category?.is_indexable === false" in page
        assert "index: false, follow: true" in page

        # Sitemap: excludes exactly what the API marks non-indexable.
        assert "is_indexable" in sitemap
        assert "is_indexable !== false" in sitemap

        # Neither consumer may derive indexability from inventory.
        for name, source in (("page", page), ("sitemap", sitemap)):
            for pattern in (
                r"product_count\s*==\s*0",
                r"product_count\s*<",
                r"subtree_visible_count\s*==\s*0",
            ):
                assert not __import__("re").search(pattern, source), (
                    f"{name} must not derive indexability from inventory"
                )

    def test_inactive_categories_never_appear_in_the_tree(self):
        """`/categories` filters `is_active`, so the sitemap can only see actives."""
        cur = FakeCursor([[], []])
        list_categories(cur)
        assert "WHERE is_active = true" in cur.queries[0]
