"""Royal Toys supplier price-list downloader and importer.

Entry points:
- ``app.suppliers.royaltoys.client.generate_export`` -- browser-driven login
  + export generation, returns the absolute download URL read back from the
  page together with the session cookies needed to fetch it.
- ``app.suppliers.royaltoys.download.download_price_list`` -- stream the
  active XML export to a unique temp file, doing HTTP/size/format checks.
- ``app.imports.royaltoys_importer.RoyalToysImporter`` -- the supplier-specific
  importer that wires the above into the existing pipeline.
"""

from app.suppliers.royaltoys.client import generate_export  # noqa: F401
from app.suppliers.royaltoys.download import download_price_list  # noqa: F401

__all__ = ["generate_export", "download_price_list"]