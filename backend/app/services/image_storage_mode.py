"""Resolve effective product-image storage mode (global env + supplier config)."""

from __future__ import annotations

from app.core.config import settings

_VALID = frozenset({"local", "supplier_url"})


def effective_image_storage_mode(supplier_mode: str | None) -> str:
    """Return ``local`` or ``supplier_url`` for an import pass.

    ``PRODUCT_IMAGES_STORAGE_MODE=local`` forces local storage for every
    supplier import.  Otherwise the per-supplier ``config_json.image_storage_mode``
    value is used (default ``supplier_url``).
    """
    global_mode = (settings.PRODUCT_IMAGES_STORAGE_MODE or "supplier_url").strip().lower()
    if global_mode not in _VALID:
        raise ValueError(
            f"Invalid PRODUCT_IMAGES_STORAGE_MODE={global_mode!r} "
            f"(expected one of {sorted(_VALID)})"
        )
    if global_mode == "local":
        return "local"
    sup = (supplier_mode or "supplier_url").strip().lower()
    return sup if sup in _VALID else "supplier_url"
