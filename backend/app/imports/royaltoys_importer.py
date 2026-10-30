"""
Royal Toys supplier importer.

Wire Royal Toys into the existing Gadgeto import pipeline.

The importer is intentionally thin: it drives the browser export flow,
downloads the resulting XML, validates it, and hands a stream of
``NormalizedProduct`` records to the existing persistence layer via
``ITLinkImporter.parse_offers`` / ``run``.  No new product logic or import
rules are invented here.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

from app.imports.itlink import ITLinkImporter
from app.core.config import settings as core_settings
from app.suppliers.royaltoys.download import download_price_list
from app.suppliers.royaltoys.client import generate_export
from app.suppliers.royaltoys.exceptions import (
    AuthenticationError,
    ConfigurationError,
    DownloadError,
    GenerationFailed,
    GenerationTimeout,
    NetworkError,
)
from app.suppliers.royaltoys.lock import royal_toys_import_lock, RoyalToysImportBusyError

logger = logging.getLogger(__name__)


class RoyalToysImporter(ITLinkImporter):
    """Royal Toys importer: browser-driven export -> IT-Link-style YML parser."""

    SUPPLIER_CODE = "royaltoys"
    SUPPLIER_NAME = "Royal Toys"
    SUPPLIER_ID = 6
    supplier_code = SUPPLIER_CODE
    SKU_PREFIX = "RTOY-"

    def __init__(
        self,
        feed_path: Optional[str] = None,
        resolver=None,
        generate_export_callable=generate_export,
        download_callable=download_price_list,
    ) -> None:
        super().__init__(feed_path=feed_path, resolver=resolver)
        self._generate = generate_export_callable
        self._download = download_callable
        # Destination path for this job's download. Kept separate from
        # ``feed_path`` so IT-Link's ``feed_path or download_feed()`` contract
        # still triggers a download in ``sync_dictionaries()``.
        self._target_feed_path: Optional[Path] = None

    def assign_job_feed_path(self, job_id: int) -> Path:
        """Unique on-disk target for this import job (orchestrator must call)."""
        feeds_dir = core_settings.SUPPLIER_FEEDS_DIR or "/data/feeds"
        path = Path(feeds_dir) / "royaltoys" / f"royaltoys_{job_id}.xml"
        path.parent.mkdir(parents=True, exist_ok=True)
        self._target_feed_path = path
        return path

    def download_feed(self) -> str:
        """Generate the XML via the browser UI and return its local path."""
        dest = self._target_feed_path
        if dest is None and self.feed_path:
            dest = Path(self.feed_path)
        if dest is None:
            raise RuntimeError(
                "Royal Toys import requires assign_job_feed_path(job_id) before "
                "download; see importer_service.run_full_import"
            )
        feed_path = dest
        feed_path.parent.mkdir(parents=True, exist_ok=True)

        try:
            with royal_toys_import_lock():
                download_url = self._generate()
                path = self._download(download_url, feed_path)
        except RoyalToysImportBusyError as exc:
            raise RuntimeError(str(exc)) from exc
        except AuthenticationError as exc:
            raise RuntimeError(
                f"Помилка аутентифікації Royal Toys: {exc.message}"
            ) from exc
        except NetworkError as exc:
            raise RuntimeError(
                f"Помилка мережі Royal Toys: {exc.message}"
            ) from exc
        except ConfigurationError as exc:
            raise RuntimeError(
                f"Помилка конфігурації Royal Toys: {exc.message}"
            ) from exc
        except GenerationTimeout as exc:
            raise RuntimeError(
                f"Тайм-аут генерації прайсу Royal Toys: {exc.message}"
            ) from exc
        except GenerationFailed as exc:
            raise RuntimeError(
                f"Помилка генерації прайсу Royal Toys: {exc.message}"
            ) from exc
        except DownloadError as exc:
            self._remove_partial_feed(feed_path)
            raise RuntimeError(
                f"Помилка завантаження каталогу Royal Toys: {exc.message}"
            ) from exc
        except Exception as exc:
            self._remove_partial_feed(feed_path)
            raise RuntimeError(
                f"Помилка завантаження каталогу Royal Toys: {exc}"
            ) from exc

        return str(path)

    @staticmethod
    def _remove_partial_feed(feed_path: Path) -> None:
        for candidate in (feed_path, feed_path.with_name(feed_path.name + ".tmp")):
            try:
                if candidate.is_file():
                    candidate.unlink()
            except OSError:
                pass


# Backward-compatible alias used by tests/other modules.
ROYAL_TOYS_IMPORTER = RoyalToysImporter
