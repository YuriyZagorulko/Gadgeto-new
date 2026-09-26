"""Single source of truth for category indexability (Phase 6).

Why this module exists
----------------------
Indexability used to be implied by three unrelated things: the category's
``is_active`` flag, whatever the page happened to render, and the sitemap. They
happened to agree, but nothing *made* them agree, so a category could easily
end up indexable-but-unsitemapped or noindex-but-listed.

The policy now lives here, server-side, and both the page metadata and the
sitemap consume the value the API returns. They cannot drift.

The policy
----------
A category is indexable when it is **active** and not explicitly excluded by an
evidence-backed entry in :data:`NOINDEX_EXCLUSIONS`.

What is deliberately NOT an input
---------------------------------
**Product inventory is not consulted — not the count, not the visible count, not
a threshold, not a ratio, not "has a description".**

This store is supplier-driven: 16,206 of 23,110 products are currently
unavailable, and that number moves with every supplier feed. 77 *active*
categories have no product assignment at all yet are plainly intended taxonomy
("Портативні рації", "Плоттер", "Файєрволи"), each sitting under a real parent.
Deindexing them because a supplier happens to be out of stock would be a
temporary condition driving a permanent SEO decision.

Consequences, which the tests enforce:

* A category with 0 products and a category with 2,599 products both return the
  same indexability answer.
* Adding or removing stock never changes this function's output.

Exclusions require a *persistent structural* reason — an accidental or
system-generated node, a duplicate whose canonical target is certain, or a
category retired from the catalogue. Temporary stock, thin inventory, a missing
description or a missing image are **not** valid reasons. When a category is
ambiguous the answer is ``True`` (leave it indexed) and the question goes to
business review; see ``audit_reports/category_indexability_audit.csv``.

Inactive categories are handled one level up: ``GET /api/v1/categories/{slug}``
answers 404 for them, so they never reach a page at all. The rule is restated
here anyway so that every consumer — page, sitemap, navigation — reads the same
answer for the same category.
"""

from typing import Dict, Optional, Tuple

# Evidence-backed indexability exclusions, keyed by category id.
#
# EMPTY, and that is a deliberate, evidence-based result rather than an
# oversight. The Phase 6 audit looked at every candidate and found that none
# carried a certain structural reason:
#
#   * ``monitory-2`` (id 226) and ``uncategorized`` (id 1) are inactive -> 404,
#     not noindex; nothing to exclude.
#   * ``ventylyatory-2`` (id 931) is an active duplicate: a Phase 2 slug-collision
#     artifact parented to a different branch ("Техніка для дому") than its twin
#     ("Комплектуючі"), with no products and no content. It is the strongest
#     noindex candidate found — but the business must first confirm which branch
#     is canonical, so it stays indexed and is reported for review.
#   * The 77 active categories with no products anywhere in their subtree are
#     ordinary catalogue nodes under real parents with no duplicate names, not
#     dead ends. Indexing them is correct.
#
# Format: {category_id: (reason_code, human_readable_reason)}
NOINDEX_EXCLUSIONS: Dict[int, Tuple[str, str]] = {}

# Reason codes. Stable strings: the API exposes them and the frontend tests
# assert on them, so they are part of the contract.
REASON_DEFAULT = "default"
REASON_INACTIVE = "inactive"
REASON_EXCLUDED = "evidence_backed_exclusion"


def is_category_indexable(
    category_id: int,
    is_active: bool,
    slug: Optional[str] = None,
) -> Tuple[bool, str]:
    """Return ``(indexable, reason_code)`` for one category.

    ``is_active`` and the exclusion registry are the *only* inputs. No product
    count, visible or otherwise, reaches this function — see the module
    docstring for why that matters in a supplier-driven store.
    """
    if not is_active:
        return False, REASON_INACTIVE
    if category_id in NOINDEX_EXCLUSIONS:
        return False, REASON_EXCLUDED
    return True, REASON_DEFAULT


def indexability_fields(
    category_id: int,
    is_active: bool,
    slug: Optional[str] = None,
) -> Dict[str, object]:
    """The API representation, so page, sitemap and navigation share one value."""
    indexable, reason = is_category_indexable(category_id, is_active, slug)
    return {"is_indexable": indexable, "indexability_reason": reason}
