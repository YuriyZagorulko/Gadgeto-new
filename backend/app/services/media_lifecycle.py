"""Shared media reference counting and safe file deletion."""

from __future__ import annotations

import logging
import os
from typing import Any

from app.core.config import settings

logger = logging.getLogger(__name__)


def media_ref_counts(cur, url: str) -> dict[str, int]:
    """References to a media URL from products, slides and category artwork."""
    cur.execute("SELECT COUNT(*) AS c FROM product_images WHERE url=%s", (url,))
    products = int(cur.fetchone()["c"])
    cur.execute("SELECT COUNT(*) AS c FROM homepage_slides WHERE image=%s", (url,))
    slides = int(cur.fetchone()["c"])
    cur.execute("SELECT COUNT(*) AS c FROM categories WHERE image=%s", (url,))
    categories = int(cur.fetchone()["c"])
    return {"products": products, "slides": slides, "categories": categories}


def media_url_is_shared(cur, url: str) -> bool:
    counts = media_ref_counts(cur, url)
    return (
        counts["products"] > 0
        or counts["slides"] > 0
        or counts.get("categories", 0) > 0
    )


def delete_local_media_file(cur, media_id: int, storage_path: str, url: str) -> bool:
    """Remove physical file and ``media_files`` row. Returns True if DB row deleted."""
    abs_path = os.path.join(settings.resolved_media_dir(), storage_path)
    if os.path.exists(abs_path):
        try:
            os.remove(abs_path)
        except OSError as exc:
            logger.warning(
                "Failed to delete media file %s (media_id=%s): %s",
                storage_path,
                media_id,
                exc,
            )
            return False
    cur.execute("DELETE FROM media_files WHERE id=%s", (media_id,))
    return True


def release_product_media_urls(cur, urls: list[str]) -> dict[str, Any]:
    """After ``product_images`` rows for a product are gone, drop unreferenced files.

    Uses URL-based reference counting (products, homepage slides, categories),
    not ``media_id`` alone, so a slider or category image is never deleted
    while another consumer still points at it.
    """
    released = 0
    kept = 0
    errors: list[str] = []

    for url in urls:
        if not url or not str(url).strip().startswith("/media/"):
            continue
        if media_url_is_shared(cur, url):
            kept += 1
            continue
        cur.execute(
            "SELECT id, storage_path FROM media_files WHERE url=%s",
            (url,),
        )
        row = cur.fetchone()
        if not row:
            continue
        if delete_local_media_file(cur, row["id"], row["storage_path"], url):
            released += 1
        else:
            errors.append(url)

    return {"released": released, "kept_shared": kept, "errors": errors}


def find_orphan_media_candidates(cur) -> list[dict]:
    """``media_files`` rows with no product, slide or category reference."""
    cur.execute(
        """SELECT mf.id, mf.storage_path, mf.url, mf.filename, mf.size_bytes
           FROM media_files mf
           WHERE NOT EXISTS (
                 SELECT 1 FROM product_images pi WHERE pi.url = mf.url
           )
             AND NOT EXISTS (
                 SELECT 1 FROM homepage_slides hs WHERE hs.image = mf.url
           )
             AND NOT EXISTS (
                 SELECT 1 FROM categories c WHERE c.image = mf.url
           )
           ORDER BY mf.id"""
    )
    return [dict(r) for r in cur.fetchall()]


def is_temp_storage_path(storage_path: str) -> bool:
    """Partial uploads and lock files must never be deleted as orphans."""
    if not storage_path:
        return True
    base = os.path.basename(storage_path)
    if base.endswith(".part") or base.startswith("."):
        return True
    return "/.locks/" in storage_path.replace("\\", "/")


def preview_orphan_cleanup(cur) -> dict[str, int]:
    """Count and size of media rows with no product or slide reference."""
    rows = find_orphan_media_candidates(cur)
    eligible = [r for r in rows if not is_temp_storage_path(r.get("storage_path") or "")]
    return {
        "count": len(eligible),
        "total_size": orphan_disk_bytes(eligible),
    }


def execute_orphan_cleanup(cur, *, batch_size: int = 100) -> dict[str, Any]:
    """Delete unreferenced media in batches with per-row re-check."""
    deleted = 0
    deleted_size = 0
    skipped = 0
    errors: list[str] = []

    while True:
        cur.execute(
            """SELECT mf.id, mf.storage_path, mf.url, mf.filename, mf.size_bytes
               FROM media_files mf
               WHERE NOT EXISTS (
                     SELECT 1 FROM product_images pi WHERE pi.url = mf.url
               )
                 AND NOT EXISTS (
                     SELECT 1 FROM homepage_slides hs WHERE hs.image = mf.url
               )
                 AND NOT EXISTS (
                     SELECT 1 FROM categories c WHERE c.image = mf.url
               )
               ORDER BY mf.id
               LIMIT %s""",
            (batch_size,),
        )
        batch = cur.fetchall()
        if not batch:
            break
        batch_deleted = 0
        for row in batch:
            storage_path = row.get("storage_path") or ""
            if is_temp_storage_path(storage_path):
                skipped += 1
                continue
            url = row["url"]
            if media_url_is_shared(cur, url):
                skipped += 1
                continue
            abs_path = os.path.join(settings.resolved_media_dir(), storage_path)
            size_before = 0
            if os.path.isfile(abs_path):
                try:
                    size_before = os.path.getsize(abs_path)
                except OSError:
                    pass
            if not delete_local_media_file(cur, row["id"], storage_path, url):
                errors.append(url)
                continue
            deleted += 1
            deleted_size += size_before
            batch_deleted += 1

        # Rows that fail unlink stay in DB; stop rather than re-select forever.
        if batch_deleted == 0:
            break

    return {
        "deleted": deleted,
        "deleted_size": deleted_size,
        "skipped": skipped,
        "errors": errors,
    }


def orphan_disk_bytes(rows: list[dict]) -> int:
    total = 0
    root = settings.resolved_media_dir()
    products_dir = os.path.join(root, "products")
    for row in rows:
        path = row.get("storage_path") or ""
        if not path or path.endswith(".part") or "/.locks/" in path:
            continue
        abs_path = os.path.join(root, path)
        if os.path.isfile(abs_path):
            total += os.path.getsize(abs_path)
    # Skip stray partial uploads in products/
    if os.path.isdir(products_dir):
        for name in os.listdir(products_dir):
            if name.startswith(".") and name.endswith(".part"):
                continue
    return total
