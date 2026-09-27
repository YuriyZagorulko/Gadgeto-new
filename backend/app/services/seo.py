"""Compatibility facade for product SEO metadata.

The algorithm lives in :mod:`app.services.product_seo`. This module used to
contain it: a WooCommerce-era replica that pasted the entire product name into
a fixed template::

    seo_title        = f"{name} — купити в Україні | Gadgeto"
    meta_description = f"Купуйте {name} в Gadgeto. Висока якість, …"

A read-only audit of all 23,110 products showed the consequences — 18,939
effective titles over 70 characters (longest 203) and 19,718 descriptions over
160, with every description being the same sentence and only the name
substituted. The replacement lives in ``product_seo.py`` and is built from the
product's real identity, category and attributes.

**There is exactly one implementation.** The old template and its brand list
were removed rather than left behind, so no caller can drift back onto them.

Why the facade still exists
---------------------------
Five supplier importers (``erc``, ``dclink``, ``brain``, ``yugcontract``,
``itlink``) call :func:`generate_product_seo` and pass a plain dict. Keeping the
entry point means the cutover required no change at any of those call sites and
no change to the persistence layer that consumes its return value.

Inputs
------
The legacy signature is ``{"Name", "Regular price", "Brand"}``. Three optional
keys were added so a caller that knows more can pass it through:

``Category``   slash-joined category path
``Attributes`` iterable of ``(name, value)`` pairs
``InStock``    bool, controls the "В наявності" clause

``Regular price`` is accepted and ignored. It was never used by the old
algorithm and a price must not appear in metadata.
"""

from __future__ import annotations

from typing import Dict, Iterable, Optional, Tuple

from app.services.product_seo import generate_product_metadata

__all__ = ["generate_product_seo"]


def generate_product_seo(product: dict) -> Dict[str, str]:
    """Generate SEO metadata for a product.

    :param product: dict with ``Name`` and, optionally, ``Brand``,
        ``Category``, ``Attributes`` and ``InStock``.
    :returns: ``{"seo_title", "meta_description", "focus_keyphrase"}`` — the
        same keys the importers already consume.
    """
    product = product or {}
    name = product.get("Name") or ""
    brand = product.get("Brand") or ""
    category = product.get("Category") or ""
    attributes = product.get("Attributes") or ()
    in_stock = bool(product.get("InStock"))

    return generate_product_metadata(
        name=name,
        brand=brand,
        category_path=category,
        attributes=tuple(attributes),
        in_stock=in_stock,
    )
