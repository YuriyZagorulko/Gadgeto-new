"""Google Product Taxonomy as a static external taxonomy.

Google's taxonomy is a STATIC file (Merchant Center ships it under
Settings -> Products -> Taxonomy, and publishes a plain-text download).  It is
therefore loaded from a local file once and stored in the project's EXISTING
``channel_external_categories`` table - the same storage the Rozetka and
Prom.ua taxonomies use, scoped by ``channel_id``.  No second mapping system,
and no HTTP call to Google per category or per product.

File format
-----------
The text export Google provides is one category per line::

    2271<TAB>Electronics > Computers
    2781<TAB>Electronics > Computers > Computer Monitors

i.e. ``<numeric id><TAB><path segments joined by " > ">``.  A ``>``-separated
form without the tab is also accepted.  Lines that do not match are counted and
skipped rather than guessed at, and a UTF-8 BOM or ``#`` header is tolerated.

Mapping
-------
Once loaded, an admin maps internal Gadgeto categories onto the taxonomy through
the standard ``channel_category_mappings`` table (``status = 'accepted'``).  The
exporter then reads that table like any other channel.  A category with no
accepted mapping simply has no ``google_product_category`` in the feed - a
warning, never an error, so an unmapped catalogue still exports.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Iterable, Optional

from app.core.db_connect import DB

logger = logging.getLogger("channels.google.taxonomy")

CHANNEL_CODE = "google"

#: Where the taxonomy file is expected by default.  Overridable via
#: ``GOOGLE_TAXONOMY_FILE``; the operator downloads the file from Merchant
#: Center and mounts it here.
DEFAULT_TAXONOMY_FILE = "/data/feeds/google_product_taxonomy.txt"

_BOM = "﻿"


def taxonomy_file_path() -> str:
    return (os.environ.get("GOOGLE_TAXONOMY_FILE") or DEFAULT_TAXONOMY_FILE).strip()


def parse_taxonomy_lines(lines: Iterable) -> tuple:
    """Parse the Google taxonomy text export.

    :returns: ``(rows, skipped)`` where each row is ``(external_id, name, path)``
        - ``name`` is the leaf segment and ``path`` the full ``" > "`` chain,
        which is what ``<g:google_product_category>`` receives.
    """
    rows = []
    skipped = 0
    for raw in lines:
        line = raw.replace(_BOM, "").strip()
        if not line or line.startswith("#"):
            continue
        if "\t" in line:
            external_id, _, path = line.partition("\t")
        else:
            parts = line.split(">", 1)
            external_id = parts[0]
            path = parts[1] if len(parts) > 1 else ""
        external_id = external_id.strip()
        path = " > ".join(
            segment.strip() for segment in path.split(">") if segment.strip()
        )
        if not external_id or not path or not external_id.isdigit():
            skipped += 1
            continue
        rows.append((external_id, path.split(" > ")[-1], path))
    return rows, skipped


def read_taxonomy_file(path: str) -> tuple:
    """Read + parse the taxonomy file.  Raises a clear error when absent."""
    if not path or not os.path.exists(path):
        raise FileNotFoundError(
            "Google Product Taxonomy file not found: " + repr(path) + ". "
            "Download it from Merchant Center (Settings -> Products -> Taxonomy) "
            "and mount it, or set GOOGLE_TAXONOMY_FILE."
        )
    with open(path, "r", encoding="utf-8") as handle:
        return parse_taxonomy_lines(handle)


def upsert_taxonomy(cur, channel_id: int, rows: Iterable) -> dict:
    """Insert/replace the taxonomy into ``channel_external_categories``.

    ``parent_external_id`` is derived from the path so the admin taxonomy tree
    has the same shape as the Rozetka/Prom ones.
    """
    created = 0
    updated = 0
    seen = set()
    for external_id, name, path in rows:
        if external_id in seen:
            continue
        seen.add(external_id)
        parent = " > ".join(path.split(" > ")[:-1]) or None
        cur.execute(
            """INSERT INTO channel_external_categories
                   (channel_id, external_id, parent_external_id, name, path,
                    fetched_at, created_at, updated_at)
               VALUES (%s, %s, %s, %s, %s, NOW(), NOW(), NOW())
               ON CONFLICT (channel_id, external_id) DO UPDATE
                  SET parent_external_id = EXCLUDED.parent_external_id,
                      name = EXCLUDED.name,
                      path = EXCLUDED.path,
                      fetched_at = NOW(),
                      updated_at = NOW()
               RETURNING (xmax = 0) AS inserted""",
            (channel_id, external_id, parent, name, path),
        )
        row = cur.fetchone()
        if row and row.get("inserted"):
            created += 1
        else:
            updated += 1
    return {"created": created, "updated": updated, "total": len(seen)}


def import_taxonomy_file(channel_id: int, path: str = "") -> dict:
    """Load the taxonomy file into the database for the Google channel."""
    import psycopg2
    import psycopg2.extras

    target = path or taxonomy_file_path()
    rows, skipped = read_taxonomy_file(target)
    if not rows:
        raise ValueError("No usable taxonomy rows parsed from " + repr(target))

    conn = psycopg2.connect(DB)
    conn.autocommit = True
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        try:
            result = upsert_taxonomy(cur, channel_id, rows)
        finally:
            cur.close()
    finally:
        conn.close()

    result["file"] = target
    result["skipped_lines"] = skipped
    logger.info(
        "Google taxonomy imported: %s created, %s updated, %s skipped lines",
        result["created"], result["updated"], skipped,
    )
    return result


def taxonomy_stats(cur, channel_id: int) -> dict:
    """Counts for the admin overview page."""
    cur.execute(
        "SELECT count(*) AS categories FROM channel_external_categories"
        " WHERE channel_id = %s",
        (channel_id,),
    )
    categories = int(cur.fetchone()["categories"])
    cur.execute(
        "SELECT count(*) AS mapped FROM channel_category_mappings"
        " WHERE channel_id = %s AND status = 'accepted'",
        (channel_id,),
    )
    mapped = int(cur.fetchone()["mapped"])
    return {"categories": categories, "mapped_categories": mapped}


# -- run bookkeeping (mirrors the Rozetka/Prom taxonomy refresh shape) -------

def start_taxonomy_refresh(channel_id: int, user_id: Optional[int] = None) -> int:
    """Create a RUNNING TAXONOMY sync_run and return its id."""
    import psycopg2
    import psycopg2.extras

    conn = psycopg2.connect(DB)
    try:
        conn.autocommit = True
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(
            """INSERT INTO sync_runs
                   (channel_id, run_type, status, current_stage,
                    triggered_by_user_id, created_at, updated_at)
               VALUES (%s, 'TAXONOMY', 'RUNNING', 'google taxonomy import',
                       %s, NOW(), NOW())
               RETURNING id""",
            (channel_id, user_id),
        )
        return int(cur.fetchone()["id"])
    finally:
        conn.close()


def _finish_run(conn, run_id: int, status: str, progress: dict) -> None:
    import psycopg2
    import psycopg2.extras

    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        cur.execute(
            """UPDATE sync_runs
                  SET status = %s, progress_json = %s, total_count = %s,
                      processed_count = %s, created_count = %s,
                      updated_count = %s, finished_at = NOW(), heartbeat_at = NOW(),
                      updated_at = NOW()
                WHERE id = %s""",
            (
                status, json.dumps(progress, ensure_ascii=False),
                progress.get("total", 0), progress.get("total", 0),
                progress.get("created", 0), progress.get("updated", 0),
                run_id,
            ),
        )
    finally:
        cur.close()


def run_google_taxonomy_refresh(channel_id: int, run_id: int) -> dict:
    """Import the static taxonomy file.  Blocking; call from a worker thread."""
    import psycopg2

    try:
        result = import_taxonomy_file(channel_id)
        progress = dict(result, current_operation="completed")
        conn = psycopg2.connect(DB)
        try:
            _finish_run(conn, run_id, "SUCCEEDED", progress)
        finally:
            conn.close()
        return dict({"status": "SUCCEEDED", "run_id": run_id}, **result)
    except Exception as exc:
        logger.exception("Google taxonomy refresh failed")
        progress = {"error": str(exc), "current_operation": "failed"}
        try:
            conn = psycopg2.connect(DB)
            try:
                _finish_run(conn, run_id, "FAILED", progress)
            finally:
                conn.close()
        except Exception:
            logger.warning("Could not record taxonomy run failure", exc_info=True)
        return {"status": "FAILED", "run_id": run_id, "error": str(exc)}


__all__ = [
    "CHANNEL_CODE",
    "DEFAULT_TAXONOMY_FILE",
    "import_taxonomy_file",
    "parse_taxonomy_lines",
    "read_taxonomy_file",
    "run_google_taxonomy_refresh",
    "start_taxonomy_refresh",
    "taxonomy_file_path",
    "taxonomy_stats",
    "upsert_taxonomy",
]
