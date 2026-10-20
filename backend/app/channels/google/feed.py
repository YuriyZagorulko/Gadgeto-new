"""Google Merchant XML feed writer (RSS 2.0 + ``g:`` namespace).

Emits the document Google's scheduled fetch consumes::

    <?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:g="http://base.google.com/ns/1.0"
         xmlns:c="http://base.google.com/cns/1.0">
      <channel>
        <title>...</title><link>...</link><description>...</description>
        <item><g:id>...</g:id><title>...</title>...</item>
      </channel>
    </rss>

Kept entirely separate from ``app.channels.prom.feed``: the two formats share
no attributes, no namespace and no price shape, and merging them would only
produce an abstraction that is wrong for both.

Storage reuses the project's existing static-export mechanism
(``backend/static/exports/``, mounted at ``/static`` in ``app.main``), so the
feed is served at a stable, publicly reachable URL with no new mount.

The write is ATOMIC: the document is rendered fully in memory, written to a
temporary file in the destination directory and then ``os.replace``-d into
place, so Google can never fetch a half-written feed.
"""

from __future__ import annotations

import logging
import os
import os as std_os
import tempfile
from datetime import datetime, timezone
from xml.etree.ElementTree import Element, SubElement, tostring

from app.channels.google.export import (
    export_items,
    is_local_origin,
    public_site_url,
)
from app.channels.google.model import GOOGLE_CONTENT_NS, GOOGLE_NS
from app.core.db_connect import DB

logger = logging.getLogger("channels.google.feed")

FEED_DIR = "static/exports"
FEED_FILENAME = "google-merchant.xml"
FEED_PATH = FEED_DIR + "/" + FEED_FILENAME

#: Public path the feed is served from (the ``/static`` mount in ``app.main``).
FEED_URL_PATH = "/static/exports/" + FEED_FILENAME

CHANNEL_CODE = "google"

#: Field order inside ``<item>``.  Google does not require an order, but a
#: stable one keeps diffs of consecutive feeds reviewable.
_ITEM_FIELDS = (
    ("g:id", "id"),
    ("title", "title"),
    ("description", "description"),
    ("link", "link"),
    ("g:image_link", "image_link"),
    ("g:availability", "availability"),
    ("g:price", "price"),
    ("g:condition", "condition"),
    ("g:brand", "brand"),
    ("g:gtin", "gtin"),
    ("g:mpn", "mpn"),
    ("g:identifier_exists", "identifier_exists"),
    ("g:product_type", "product_type"),
    ("g:google_product_category", "google_product_category"),
)

#: ``g:additional_image_link`` repeats once per extra image.
_ADDITIONAL_IMAGE_FIELD = "g:additional_image_link"


def _build_item_element(item: dict) -> Element:
    """Render one ``<item>``.

    ``ElementTree`` escapes ``&``, ``<`` and ``>`` in every text node, so no
    manual escaping happens here - double-escaping would corrupt the value.
    Illegal XML 1.0 control characters were already removed upstream in
    ``app.channels.google.text.clean_xml_text``.
    """
    node = Element("item")
    for tag, key in _ITEM_FIELDS:
        value = item.get(key)
        if value is None or str(value).strip() == "":
            continue
        SubElement(node, tag).text = str(value)
    for extra in item.get("additional_image_links") or ():
        if extra and str(extra).strip():
            SubElement(node, _ADDITIONAL_IMAGE_FIELD).text = str(extra)
    return node


def _build_xml(items, site_url: str, feed_title: str = "Gadgeto",
               feed_description: str = "") -> bytes:
    """Build the complete RSS 2.0 document."""
    rss = Element("rss")
    rss.set("version", "2.0")
    # Declared explicitly rather than relying on ElementTree's generated
    # ns0/ns1 prefixes, because Google matches on the literal g:/c: prefixes.
    rss.set("xmlns:g", GOOGLE_NS)
    rss.set("xmlns:c", GOOGLE_CONTENT_NS)

    channel = SubElement(rss, "channel")
    SubElement(channel, "title").text = feed_title
    SubElement(channel, "link").text = (site_url + "/") if site_url else "/"
    SubElement(channel, "description").text = feed_description or feed_title

    for item in items:
        channel.append(_build_item_element(item))

    body = tostring(rss, encoding="utf-8", xml_declaration=False)
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + body


def _atomic_write(path: str, payload: bytes) -> None:
    """Write ``payload`` to ``path`` atomically.

    Google fetches this file on a schedule; a partially written feed would be
    rejected wholesale.  The temp file is created in the destination directory
    so ``os.replace`` is a same-filesystem rename.
    """
    directory = std_os.path.dirname(path) or "."
    std_os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=directory, suffix=".tmp")
    try:
        with std_os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if std_os.path.exists(tmp_path):
            std_os.unlink(tmp_path)
        raise


def _assert_publishable_site(site_url: str, environment: str = "") -> None:
    """Refuse to publish a feed whose links point at a machine-local origin.

    Merchant Center fetches the feed from the public internet and Google
    de-indexes the landing page it links to, so a ``localhost`` / ``backend:8000``
    link in a production feed is a silent, permanent SEO loss.  In production
    the export is refused outright rather than written and served.

    Development keeps the local origin so the feed can be exercised on a dev
    box, exactly like the storefront's own ``NEXT_PUBLIC_SITE_URL`` policy.
    """
    if is_local_origin(site_url) and (environment or "").strip().lower() == "production":
        raise ValueError(
            "Google feed refused: the public site URL resolves to a local origin "
            "(" + site_url + "). Set CATALOG_SYNC_PUBLIC_BASE_URL or FRONTEND_URL "
            "to the public origin; a production feed must not contain localhost "
            "or container-host links."
        )


def generate_feed(channel_id: int = 0, public_base_url: str = "",
                  output_path: str = "") -> dict:
    """Build the Google Merchant feed and write it to the static exports dir.

    Entirely synchronous, blocking I/O (psycopg2 + XML build): it runs in a
    Celery worker thread or an admin request thread, never on the event loop.

    :returns: ``{path, url, item_count, stats, generated_at, issues}``
    """
    import psycopg2
    import psycopg2.extras

    site = public_site_url(public_base_url)
    if not site:
        raise ValueError(
            "Google feed requires a public site URL (CATALOG_SYNC_PUBLIC_BASE_URL "
            "or FRONTEND_URL). Refusing to publish localhost links."
        )
    from app.core.config import settings as _settings

    _assert_publishable_site(site, _settings.ENVIRONMENT)

    target = output_path or FEED_PATH
    conn = psycopg2.connect(DB)
    try:
        conn.autocommit = True
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        try:
            result = export_items(cur, channel_id, site_url=site)
        finally:
            cur.close()
    finally:
        conn.close()

    xml_bytes = _build_xml(result["items"], site)
    _atomic_write(target, xml_bytes)

    stats = result["stats"]
    generated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    logger.info(
        "Google Merchant feed written: %s (%d items, %d bytes, %d skipped)",
        target, stats["exported"], len(xml_bytes), stats["skipped"],
    )
    # Diagnostics honesty (existing PARTIAL convention from
    # app.channels.export_run.final_run_status): a feed that skipped >=1
    # eligible product completed normally but is NOT an unqualified full
    # success.  VALID_STATUSES in app.api.admin.export_history already
    # includes PARTIAL, so no new status is introduced.
    run_status = "SUCCEEDED" if stats.get("skipped", 0) == 0 else "PARTIAL"
    stats = {**stats, "run_status": run_status}
    return {
        "path": target,
        "url": site + FEED_URL_PATH,
        "url_path": FEED_URL_PATH,
        "item_count": stats["exported"],
        "stats": stats,
        "status": run_status,
        "generated_at": generated_at,
        "issues": result["issues"][:200],
    }


__all__ = [
    "CHANNEL_CODE",
    "FEED_DIR",
    "FEED_FILENAME",
    "FEED_PATH",
    "FEED_URL_PATH",
    "generate_feed",
]
