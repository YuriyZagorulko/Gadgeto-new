"""Resolve effective product-image storage mode from per-supplier admin config."""

from __future__ import annotations

_VALID = frozenset({"local", "supplier_url"})


def effective_image_storage_mode(supplier_mode: str | None) -> str:
    """Return ``local`` or ``supplier_url`` for an import pass.

    The per-supplier ``config_json.image_storage_mode`` value saved in the
    admin cabinet is the single source of truth (default ``supplier_url``).
    The ``PRODUCT_IMAGES_STORAGE_MODE`` environment variable no longer
    overrides the per-supplier setting.
    """
    sup = (supplier_mode or "supplier_url").strip().lower()
    return sup if sup in _VALID else "supplier_url"
