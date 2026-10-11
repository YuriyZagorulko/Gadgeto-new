"""
Image download helper for supplier imports.

Delegates to ``app.services.product_image_storage`` — the single implementation
for local product-image persistence (SSRF guard, streaming, dedup, atomic writes).
"""

from app.services.product_image_storage import download_supplier_image

__all__ = ["download_supplier_image"]
