"""Shared product-image eligibility for marketplace exports.

Single source of truth for "does this product have a usable image?" used by
Prom.ua, Rozetka and Google Merchant Center.  The rule:

* suppressed rows never qualify;
* blank urls never qualify;
* supplier-hosted urls (http/https, non-local) qualify WITHOUT any
  filesystem or network check — no HTTP requests during export;
* local ``/media/...`` urls qualify only when the referenced file actually
  exists under the configured media root (``settings.resolved_media_dir()``).

Path handling is traversal-safe: the url path is resolved against the media
root and must stay inside it; absolute filesystem paths, ``..`` escapes and
non-``/media/`` relatives are rejected without touching the disk outside
the root.  Nothing here deletes files or rows and nothing performs I/O
beyond ``os.path.isfile`` on the joined path.
"""

from __future__ import annotations

import os
from typing import Iterable, Optional
from urllib.parse import unquote, urlparse


def _media_root(abs_media_root: str = "") -> str:
    """Configured media root, absolute + normalized."""
    if abs_media_root:
        return os.path.abspath(abs_media_root)
    from app.core.config import settings

    return os.path.abspath(settings.resolved_media_dir())


def is_local_media_url(url: str) -> bool:
    """True when ``url`` references locally stored media (``/media/...``)."""
    value = (url or "").strip()
    if not value or value.startswith(("http://", "https://")):
        return False
    path = unquote(urlparse(value).path or "")
    return path == "/media" or path.startswith("/media/")


def local_media_abs_path(url: str, abs_media_root: str = "") -> Optional[str]:
    """Filesystem path for a local media url, or ``None`` when unsafe.

    Returns ``None`` for non-local urls, blank urls, absolute filesystem
    paths, ``..`` escapes and anything resolving outside the media root.
    """
    value = (url or "").strip()
    if not value:
        return None
    parsed = urlparse(value)
    if parsed.scheme or parsed.netloc:
        return None
    rel = unquote(parsed.path or "")
    if rel.startswith("/"):
        base_prefix = "/media/"
        if rel == "/media" or rel == "/media/":
            return None
        if not rel.startswith(base_prefix):
            return None
        rel = rel[len(base_prefix):]
    if not rel or rel.startswith("/") or os.path.isabs(rel):
        return None
    root = _media_root(abs_media_root)
    candidate = os.path.normpath(os.path.join(root, rel))
    if candidate != root and not candidate.startswith(root + os.sep):
        return None
    return candidate


def is_usable_supplier_image_url(url: str) -> bool:
    """True for a syntactically usable supplier-hosted image url.

    http(s) with a real host; no filesystem or HTTP check is performed.
    """
    value = (url or "").strip()
    if not value:
        return False
    lowered = value.lower()
    if not (lowered.startswith("http://") or lowered.startswith("https://")):
        return False
    try:
        host = (urlparse(value).hostname or "").strip().lower()
    except ValueError:
        return False
    return bool(host)


def is_image_row_usable(row: dict, abs_media_root: str = "") -> bool:
    """One ``product_images``-shaped row qualifies for export or not.

    ``is_suppressed`` rows never qualify.  Blank urls never qualify.
    Local ``/media/...`` urls need their file on disk; supplier http(s)
    urls qualify syntactically (no network).
    """
    if (row or {}).get("is_suppressed"):
        return False
    url = ((row or {}).get("url") or "").strip()
    if not url:
        return False
    if is_local_media_url(url):
        abs_path = local_media_abs_path(url, abs_media_root)
        if not abs_path:
            return False
        try:
            return os.path.isfile(abs_path)
        except (OSError, ValueError):
            return False
    return is_usable_supplier_image_url(url)


def first_usable_image(rows: Iterable[dict],
                       abs_media_root: str = "") -> Optional[dict]:
    """First usable image row in channel order, or ``None``."""
    for row in rows or ():
        if is_image_row_usable(row, abs_media_root):
            return row
    return None


def has_usable_image(rows: Iterable[dict], abs_media_root: str = "") -> bool:
    """At least one usable image row exists (suppressed rows excluded)."""
    return first_usable_image(rows, abs_media_root) is not None


def usable_image_urls(rows: Iterable[dict], abs_media_root: str = "") -> list:
    """Usable ``url`` strings in channel order (suppressed/missing excluded)."""
    return [
        str(row.get("url")).strip()
        for row in rows or ()
        if is_image_row_usable(row, abs_media_root)
    ]


__all__ = [
    "first_usable_image",
    "has_usable_image",
    "is_image_row_usable",
    "is_local_media_url",
    "is_usable_supplier_image_url",
    "local_media_abs_path",
    "usable_image_urls",
]
