"""Royal Toys price-list HTTP downloader (stream + validate)."""

from __future__ import annotations

import logging
from pathlib import Path

import requests

from app.core.config import settings as core_settings
from app.suppliers.royaltoys.client import generate_export, _validate_credentials
from app.suppliers.royaltoys.exceptions import DownloadError

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT = 30
READ_TIMEOUT = 600

_HTML_MARKERS = (b"<!doctype html", b"<html", b"<head", b"<body")


def _strip_bom(header: bytes) -> bytes:
    if header.startswith(b"\xef\xbb\xbf"):
        return header[3:]
    return header


def _looks_like_xml_price(header: bytes) -> bool:
    """True for a YML/XML feed start; false for typical HTML error pages."""
    body = _strip_bom(header).lstrip()
    if not body:
        return False
    lowered = body[:512].lower()
    if any(marker in lowered for marker in _HTML_MARKERS):
        return False
    return body.startswith(b"<?xml") or body.startswith(b"<")


def download_price_list(download_url: str, feed_path: Path) -> Path:
    """Stream-download the Royal Toys XML export to a unique temp file."""
    _validate_credentials(
        core_settings.ROYALTOYS_LOGIN,
        core_settings.ROYALTOYS_PASSWORD,
    )
    logger.info("Downloading Royal Toys XML export...")

    feed_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = feed_path.with_name(feed_path.name + ".tmp")

    session = requests.Session()
    session.headers.update(
        {
            "Accept": "application/xml, application/json, */*",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ),
        }
    )

    try:
        try:
            response = session.get(
                download_url,
                timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
                stream=True,
            )
        except requests.exceptions.Timeout as exc:
            raise DownloadError(
                f"Request timed out while downloading the export: {exc}"
            ) from exc
        except requests.exceptions.ConnectionError as exc:
            raise DownloadError(
                f"Connection error while downloading the export: {exc}"
            ) from exc
        except requests.exceptions.RequestException as exc:
            raise DownloadError(
                f"Request failed while downloading the export: {exc}"
            ) from exc

        with response:
            if response.status_code == 401:
                raise DownloadError(
                    "HTTP 401 Unauthorized while downloading the export. "
                    "The Royal Toys session may have expired.",
                    status_code=401,
                )
            if response.status_code == 403:
                raise DownloadError(
                    "HTTP 403 Forbidden while downloading the export.",
                    status_code=403,
                )
            if response.status_code != 200:
                raise DownloadError(
                    f"HTTP {response.status_code} while downloading the export. "
                    "Expected 200.",
                    status_code=response.status_code,
                )

            content_type = response.headers.get("Content-Type", "")
            lowered_ct = content_type.lower()
            if "text/html" in lowered_ct:
                raise DownloadError(
                    "Downloaded content is HTML (likely an authentication or error "
                    "page). The export generated an unexpected page instead of XML."
                )
            if "application/json" in lowered_ct:
                raise DownloadError(
                    "Downloaded content is JSON (likely an API error). The export "
                    "should produce an XML price list."
                )
            if "text/plain" in lowered_ct:
                raise DownloadError(
                    "Downloaded content is plain text (likely an error message)."
                )

            with open(tmp_path, "wb") as f:
                for chunk in response.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)

        size = tmp_path.stat().st_size
        if size == 0:
            tmp_path.unlink(missing_ok=True)
            raise DownloadError("Downloaded file is empty (0 bytes).")

        try:
            with open(tmp_path, "rb") as f:
                header = f.read(2048)
            if not _looks_like_xml_price(header):
                tmp_path.unlink(missing_ok=True)
                raise DownloadError(
                    "Downloaded file does not look like an XML/YML price list "
                    "(expected <?xml or a root element, not HTML)."
                )
        except OSError as exc:
            tmp_path.unlink(missing_ok=True)
            raise DownloadError(f"Failed to verify downloaded file: {exc}") from exc

        tmp_path.replace(feed_path)
        logger.info("Download completed: %s (%d bytes)", feed_path, size)
        return feed_path

    except DownloadError:
        raise
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        raise DownloadError(f"Download failed: {exc}") from exc
    finally:
        session.close()
        if tmp_path.exists() and tmp_path != feed_path:
            tmp_path.unlink(missing_ok=True)


__all__ = ["download_price_list", "generate_export"]
