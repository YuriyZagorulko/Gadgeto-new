"""Google Merchant item validation.

Issue shape is the project's existing one -- ``{code, severity, message,
details}`` -- so results can be persisted into ``channel_validation_issues``
(see ``app.channels.export_listings``) and shown by the existing admin issue
UI.  No parallel error store is introduced.

Severity follows the same convention as ``app.channels.validation``:
``error`` blocks the item from the feed, ``warning`` does not.

Deliberate non-checks
---------------------
* ``google_product_category`` is NOT required.  The base feed ships without it;
  it affects Google's own categorisation, not eligibility.  A missing mapping
  is a *warning*, never an error.
* ``brand`` is NOT required.  Google accepts items without a brand (generic
  listings); inventing a placeholder brand would be worse than omitting it.
"""

from __future__ import annotations

from typing import Iterable

from app.channels.google.model import (
    AVAILABILITIES,
    CONDITION_NEW,
    CURRENCY,
    IDENTIFIER_EXISTS_NO,
)

SEVERITY_ERROR = "error"
SEVERITY_WARNING = "warning"

ISSUE_MISSING_ID = "GOOGLE_MISSING_ID"
ISSUE_MISSING_TITLE = "GOOGLE_MISSING_TITLE"
ISSUE_MISSING_DESCRIPTION = "GOOGLE_MISSING_DESCRIPTION"
ISSUE_MISSING_LINK = "GOOGLE_MISSING_LINK"
ISSUE_LINK_NOT_ABSOLUTE = "GOOGLE_LINK_NOT_ABSOLUTE"
ISSUE_MISSING_IMAGE = "GOOGLE_MISSING_IMAGE"
ISSUE_IMAGE_NOT_ABSOLUTE = "GOOGLE_IMAGE_NOT_ABSOLUTE"
ISSUE_IMAGE_FABRICATED = "GOOGLE_IMAGE_FABRICATED"
ISSUE_INVALID_PRICE = "GOOGLE_INVALID_PRICE"
ISSUE_INVALID_CURRENCY = "GOOGLE_INVALID_CURRENCY"
ISSUE_INVALID_AVAILABILITY = "GOOGLE_INVALID_AVAILABILITY"
ISSUE_INVALID_CONDITION = "GOOGLE_INVALID_CONDITION"
ISSUE_INVALID_IDENTIFIER = "GOOGLE_INVALID_IDENTIFIER"
ISSUE_MISSING_BRAND = "GOOGLE_MISSING_BRAND"
ISSUE_MISSING_PRODUCT_CATEGORY = "GOOGLE_MISSING_PRODUCT_CATEGORY"
ISSUE_MISSING_PRODUCT_TYPE = "GOOGLE_MISSING_PRODUCT_TYPE"

#: A url that looks like a locally invented media path.  Regression guard: the
#: Prom.ua feed once published ``/media/products/{id}.jpg`` for every offer and
#: all of them 404'd; Google must never repeat that.
_FABRICATED_MEDIA_MARKER = "/media/products/"


def _issue(code, message, severity=SEVERITY_ERROR, **details) -> dict:
    return {
        "code": code,
        "severity": severity,
        "message": message,
        "details": details,
    }


def validate_item(item: dict) -> list:
    """Validate one built item.  Returns every issue found, blocking or not.

    A result containing at least one ``error`` means the item must not be
    written to the feed.
    """
    issues = []

    # -- id ------------------------------------------------------------------
    if not str(item.get("id") or "").strip():
        issues.append(
            _issue(ISSUE_MISSING_ID, "Порожній g:id - товар не ідентифіковано")
        )

    # -- title ---------------------------------------------------------------
    if not (item.get("title") or "").strip():
        issues.append(_issue(ISSUE_MISSING_TITLE, "Порожній title"))

    # -- description ---------------------------------------------------------
    if not (item.get("description") or "").strip():
        issues.append(_issue(ISSUE_MISSING_DESCRIPTION, "Порожній description"))

    # -- link ----------------------------------------------------------------
    link = (item.get("link") or "").strip()
    if not link:
        issues.append(_issue(ISSUE_MISSING_LINK, "Порожній link"))
    elif not link.startswith(("http://", "https://")):
        issues.append(
            _issue(
                ISSUE_LINK_NOT_ABSOLUTE,
                "link має бути абсолютним URL canonical сторінки товару",
                link=link,
            )
        )

    # -- images --------------------------------------------------------------
    image = (item.get("image_link") or "").strip()
    if not image:
        issues.append(
            _issue(ISSUE_MISSING_IMAGE, "Відсутнє основне зображення g:image_link")
        )
    else:
        if _FABRICATED_MEDIA_MARKER in image:
            issues.append(
                _issue(
                    ISSUE_IMAGE_FABRICATED,
                    "g:image_link виглядає як згенерований шлях - "
                    "використовуйте реальний product_images.url",
                    url=image,
                )
            )
        if not image.startswith(("http://", "https://")):
            issues.append(
                _issue(
                    ISSUE_IMAGE_NOT_ABSOLUTE,
                    "g:image_link має бути абсолютним URL",
                    url=image,
                )
            )

    for extra in item.get("additional_image_links") or ():
        if _FABRICATED_MEDIA_MARKER in (extra or ""):
            # Warning only (Prom parity: a bad extra picture is dropped at
            # render time, it must not discard the whole product — only the
            # main g:image_link is mandatory).
            issues.append(
                _issue(
                    ISSUE_IMAGE_FABRICATED,
                    "g:additional_image_link виглядає як згенерований шлях",
                    severity=SEVERITY_WARNING,
                    url=extra,
                )
            )
        elif extra and not str(extra).strip().startswith(("http://", "https://")):
            # Same: a bad extra picture never blocks the product.
            issues.append(
                _issue(
                    ISSUE_IMAGE_NOT_ABSOLUTE,
                    "g:additional_image_link має бути абсолютним URL",
                    severity=SEVERITY_WARNING,
                    url=extra,
                )
            )

    # -- price / currency ----------------------------------------------------
    price_value = item.get("price_value")
    if not isinstance(price_value, (int, float)) or price_value <= 0:
        issues.append(
            _issue(ISSUE_INVALID_PRICE, "Ціна має бути додатною",
                   price=item.get("price"))
        )
    price = (item.get("price") or "").strip()
    if not price:
        issues.append(_issue(ISSUE_INVALID_PRICE, "Порожня g:price"))
    elif not price.endswith(" " + CURRENCY):
        issues.append(
            _issue(ISSUE_INVALID_CURRENCY, "Валюта має бути " + CURRENCY,
                   price=price)
        )

    # -- availability / condition --------------------------------------------
    availability = (item.get("availability") or "").strip()
    if availability not in AVAILABILITIES:
        issues.append(
            _issue(ISSUE_INVALID_AVAILABILITY, "Невідомий g:availability",
                   availability=availability)
        )
    if (item.get("condition") or "") != CONDITION_NEW:
        issues.append(
            _issue(ISSUE_INVALID_CONDITION,
                   "Умова має бути " + CONDITION_NEW,
                   condition=item.get("condition"))
        )

    # -- identifiers ---------------------------------------------------------
    if "gtin" in item:
        digits = str(item["gtin"])
        if not digits.isdigit() or not (8 <= len(digits) <= 14):
            issues.append(
                _issue(ISSUE_INVALID_IDENTIFIER, "g:gtin має бути цифровий",
                       gtin=item["gtin"])
            )
    elif "mpn" not in item and item.get("identifier_exists") != IDENTIFIER_EXISTS_NO:
        # Exactly one of gtin / mpn / identifier_exists must state the
        # identifier situation.  build_item always sets one of them, so
        # reaching here means the builder was bypassed.
        issues.append(
            _issue(ISSUE_INVALID_IDENTIFIER,
                   "Потрібно gtin, mpn або identifier_exists")
        )

    # -- non-blocking quality signals ----------------------------------------
    if not (item.get("brand") or "").strip():
        issues.append(
            _issue(
                ISSUE_MISSING_BRAND,
                "Товар без бренду - Google прийме його як generic listing",
                severity=SEVERITY_WARNING,
            )
        )
    if not (item.get("google_product_category") or "").strip():
        issues.append(
            _issue(
                ISSUE_MISSING_PRODUCT_CATEGORY,
                "Немає мапінгу на Google Product Category - поле буде "
                "пропущено (не блокує експорт)",
                severity=SEVERITY_WARNING,
            )
        )
    if not (item.get("product_type") or "").strip():
        issues.append(
            _issue(
                ISSUE_MISSING_PRODUCT_TYPE,
                "Порожній product_type - немає внутрішньої категорії",
                severity=SEVERITY_WARNING,
            )
        )

    return issues


def has_blocking_issue(issues: Iterable) -> bool:
    return any(i.get("severity") == SEVERITY_ERROR for i in issues)


def summarize(issues: Iterable) -> dict:
    """Count issues by code - used for the export run diagnostics payload."""
    counts = {}
    for issue in issues:
        code = str(issue.get("code") or "UNKNOWN")
        counts[code] = counts.get(code, 0) + 1
    return counts


__all__ = [
    "SEVERITY_ERROR",
    "SEVERITY_WARNING",
    "has_blocking_issue",
    "summarize",
    "validate_item",
]
