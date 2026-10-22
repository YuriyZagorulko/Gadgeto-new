"""Media Library API - WordPress-style central media management.

Storage layout (manual uploads): MEDIA_DIR/custom-uploads/products/<uuid>.<ext>
Public URL:     /media/custom-uploads/products/<uuid>.<ext>  (FastAPI StaticFiles)

Supplier downloads live separately under MEDIA_DIR/supplier-images/<supplier_code>/
(see app.services.product_image_storage) so the two categories can be backed up
and cleaned independently. Both trees are served under the same /media/ prefix.

Shared registry: every uploaded file is stored once in media_files and is
referenced *by URL* from all consumers (product galleries via product_images,
homepage slider via homepage_slides, category artwork via categories.image).
Usage checks therefore cover ALL registries (see USAGE_EXPR) so a file that
is still in use is never reported as unused and never deleted.

Deletion safety: a media file is only deleted when no product_images,
homepage_slides or categories row references its URL. Removing an image from
a product, a slide or a category never deletes a file that is still used
elsewhere.
"""
import asyncio
import os
import uuid

from fastapi import APIRouter, HTTPException, Depends, UploadFile, File, Query
from typing import Optional, List
from pydantic import BaseModel

from app.api.admin.deps import require_admin
from app.core.config import settings
from app.core.db_connect import admin_cursor

router = APIRouter()

ALLOWED_MIME = {"image/jpeg", "image/png", "image/webp", "image/gif"}
EXT_BY_MIME = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
MAGIC = {
    b"\xff\xd8\xff": "image/jpeg",
    b"\x89PNG\r\n\x1a\n": "image/png",
    b"GIF87a": "image/gif",
    b"GIF89a": "image/gif",
}
MAX_SIZE = 10 * 1024 * 1024  # 10 MB

# SQL expression counting every reference to a media URL (`m` = media_files).
# Extend this whenever a new table starts referencing media URLs, otherwise the
# "unused" filter and the cleanup routines would treat in-use files as garbage.
USAGE_EXPR = (
    "(SELECT COUNT(*) FROM product_images pi WHERE pi.url = m.url) "
    "+ (SELECT COUNT(*) FROM homepage_slides hs WHERE hs.image = m.url) "
    "+ (SELECT COUNT(*) FROM categories c WHERE c.image = m.url)"
)

PRODUCT_USAGE_EXPR = (
    "(SELECT COUNT(*) FROM product_images pi WHERE pi.url = m.url)"
)

SLIDE_USAGE_EXPR = (
    "(SELECT COUNT(*) FROM homepage_slides hs WHERE hs.image = m.url)"
)

CATEGORY_USAGE_EXPR = (
    "(SELECT COUNT(*) FROM categories c WHERE c.image = m.url)"
)


def _category_sql(category: str) -> str:
    if category == "products":
        return (
            "EXISTS (SELECT 1 FROM product_images pi WHERE pi.url = m.url)"
        )
    if category == "other":
        return (
            "NOT EXISTS (SELECT 1 FROM product_images pi WHERE pi.url = m.url)"
        )
    return "1=1"


def db():
    return admin_cursor()


def detect_mime(body: bytes) -> Optional[str]:
    """Detect MIME from magic bytes (never trust the client extension)."""
    for magic, mime in MAGIC.items():
        if body.startswith(magic):
            return mime
    # WEBP: RIFF....WEBP
    if len(body) >= 12 and body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        return "image/webp"
    return None


def save_upload(body: bytes, mime: str) -> dict:
    """Persist an uploaded image to storage + DB. Returns the media row.

    Manual uploads (admin media library, product editor, slides, banners, …)
    always land under ``custom-uploads/products/`` — separate from supplier
    downloads (``supplier-images/<supplier_code>/``) so the two can be backed
    up and cleaned up independently. ``storage_path`` records the exact
    on-disk location; the public URL keeps the ``/media/`` prefix unchanged.
    """
    from PIL import Image
    import io

    ext = EXT_BY_MIME[mime]
    filename = uuid.uuid4().hex + ext
    rel_path = f"custom-uploads/products/{filename}"
    abs_path = os.path.join(settings.resolved_media_dir(), rel_path)
    os.makedirs(os.path.dirname(abs_path), exist_ok=True)
    with open(abs_path, "wb") as f:
        f.write(body)

    width = height = None
    try:
        with Image.open(io.BytesIO(body)) as im:
            width, height = im.size
    except Exception:
        pass  # dimensions are informational only

    base_url = (settings.MEDIA_BASE_URL or "/media").rstrip("/")
    url = f"{base_url}/{rel_path}"

    conn, cur = admin_cursor()
    try:
        cur.execute(
            """INSERT INTO media_files (filename, storage_path, url, mime_type,
                                        size_bytes, width, height)
               VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (filename, rel_path, url, mime, len(body), width, height),
        )
        mid = cur.fetchone()["id"]
        cur.execute("SELECT * FROM media_files WHERE id=%s", (mid,))
        return dict(cur.fetchone())
    finally:
        conn.close()


def _iter_media_tree(root: str):
    """Yield ``(rel_path, abs_path)`` for every file under the media root.

    Walks all storage trees — ``custom-uploads/`` (manual uploads),
    ``supplier-images/<code>/`` (supplier downloads) and the legacy
    ``products/`` folder — so orphan detection covers every location a media
    file can live. Partial uploads (``*.part``) and ``.locks/`` are skipped.
    """
    from app.services.media_lifecycle import is_temp_storage_path

    for dirpath, _dirs, files in os.walk(root):
        for fn in files:
            abs_path = os.path.join(dirpath, fn)
            rel = os.path.relpath(abs_path, root).replace(os.sep, "/")
            if is_temp_storage_path(rel):
                continue
            yield rel, abs_path


# ── Reference tracking (shared registries) ──────────────────────────────────

def media_ref_counts(cur, url: str) -> dict:
    """Count every reference to a media URL.

    Mirrors USAGE_EXPR as a Python-side check so non-SELECT endpoints can decide
    whether a file may be removed.
    """
    from app.services.media_lifecycle import media_ref_counts as _lifecycle_counts

    return _lifecycle_counts(cur, url)


def _refs_in_use(counts: dict) -> bool:
    return (
        counts.get("products", 0) > 0
        or counts.get("slides", 0) > 0
        or counts.get("categories", 0) > 0
    )


def _in_use_where(counts: dict) -> str:
    """Ukrainian phrase describing where a file is still referenced."""
    where = []
    if counts.get("products"):
        where.append(f"{counts['products']} товарах")
    if counts.get("slides"):
        where.append(f"{counts['slides']} слайдах слайдера")
    if counts.get("categories"):
        where.append(f"{counts['categories']} категоріях")
    return " та ".join(where)


def _in_use_message(counts: dict) -> str:
    return "Файл використовується у " + _in_use_where(counts) + ". Спочатку від'єднайте його."


def delete_media_if_unreferenced(cur, url: str) -> bool:
    """Delete a local media file (physical file + media_files row) when nothing
    references it any more.

    Same contract as the product-image cleanup in products.py: the file is only
    removed once neither a product gallery, a homepage slide nor a category
    points at its URL. External URLs (not registered in media_files) are
    ignored — nothing is deleted. Returns True when a file was removed.
    """
    if not url:
        return False
    cur.execute("SELECT id, storage_path FROM media_files WHERE url=%s", (url,))
    row = cur.fetchone()
    if not row:
        return False  # external URL / not a library file → nothing to delete
    if _refs_in_use(media_ref_counts(cur, url)):
        return False  # still used elsewhere → keep the file

    abs_path = os.path.join(settings.resolved_media_dir(), row["storage_path"])
    if os.path.exists(abs_path):
        try:
            os.remove(abs_path)
        except OSError:
            pass  # file may already be gone; still drop the DB record
    cur.execute("DELETE FROM media_files WHERE id=%s", (row["id"],))
    return True


@router.post("/media/upload")
async def upload_media(file: UploadFile = File(...), user: dict = Depends(require_admin)):
    body = await file.read()
    if len(body) > MAX_SIZE:
        raise HTTPException(400, "Файл завеликий (макс. 10 MB)")
    mime = detect_mime(body)
    if not mime or mime not in ALLOWED_MIME:
        raise HTTPException(400, "Дозволено лише JPG, PNG, WEBP або GIF зображення")
    # save_upload() is fully synchronous (disk write + Pillow + psycopg2), so it
    # is offloaded to a worker thread to keep the event loop free.
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, save_upload, body, mime)

@router.get("/media")
def list_media(
    page: int = Query(1, ge=1),
    per_page: int = Query(24, ge=1, le=100),
    search: Optional[str] = None,
    mime_type: Optional[str] = None,
    category: str = Query("all", pattern="^(all|products|other)$"),
    usage: str = Query("all", pattern="^(all|used|unused|missing)$"),
    sort: str = Query("created_at", pattern="^(created_at|filename|size_bytes|mime_type|width|height|usage_count)$"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
    user: dict = Depends(require_admin),
):
    conn, cur = admin_cursor()
    try:
        # Usage spans every registry storing a media URL (product galleries +
        # homepage slider), so a slide image is never listed as "unused".
        conds, params = [_category_sql(category)], []
        if search:
            conds.append("m.filename ILIKE %s")
            params.append(f"%{search}%")
        if mime_type:
            conds.append("m.mime_type = %s")
            params.append(mime_type)
        if usage == "used":
            conds.append(f"{USAGE_EXPR} > 0")
        elif usage == "unused":
            conds.append(f"{USAGE_EXPR} = 0")

        where = " AND ".join(conds)
        direction = "ASC" if order == "asc" else "DESC"
        offset = (page - 1) * per_page

        base_sql = f"FROM media_files m WHERE {where}"
        cur.execute(f"SELECT COUNT(*) AS c {base_sql}", params)
        total = cur.fetchone()["c"]

        sort_col = {"created_at": "m.created_at", "filename": "m.filename",
                    "size_bytes": "m.size_bytes", "mime_type": "m.mime_type",
                    "width": "m.width", "height": "m.height",
                    "usage_count": USAGE_EXPR}[sort]
        cur.execute(
            f"""SELECT m.*, {USAGE_EXPR} AS usage_count,
                       {PRODUCT_USAGE_EXPR} AS product_usage_count,
                       {SLIDE_USAGE_EXPR} AS slide_usage_count,
                       {CATEGORY_USAGE_EXPR} AS category_usage_count
                {base_sql}
                ORDER BY {sort_col} {direction}, m.id DESC
                LIMIT %s OFFSET %s""",
            params + [per_page, offset],
        )
        items = [dict(r) for r in cur.fetchall()]
        # Compute status: USED / UNUSED / MISSING_FILE
        for item in items:
            if item["usage_count"] > 0:
                if os.path.exists(os.path.join(settings.resolved_media_dir(), item["storage_path"])):
                    item["status"] = "used"
                else:
                    item["status"] = "missing"
            else:
                if os.path.exists(os.path.join(settings.resolved_media_dir(), item["storage_path"])):
                    item["status"] = "unused"
                else:
                    item["status"] = "missing"
        # If filtering by missing, filter in Python (approximate, small edge case)
        if usage == "missing":
            items = [it for it in items if it["status"] == "missing"]
        return {"items": items, "total": total, "page": page,
                "pages": max(1, -(-total // per_page))}
    finally:
        conn.close()


@router.get("/media/stats")
def media_stats(user: dict = Depends(require_admin)):
    conn, cur = admin_cursor()
    try:
        cur.execute("""SELECT COUNT(*) AS total,
                       COALESCE(SUM(size_bytes),0) AS total_size FROM media_files""")
        row = cur.fetchone()
        cur.execute("""SELECT COUNT(*) AS used FROM media_files m
                       WHERE EXISTS (SELECT 1 FROM product_images pi WHERE pi.url=m.url)
                          OR EXISTS (SELECT 1 FROM homepage_slides hs WHERE hs.image=m.url)
                          OR EXISTS (SELECT 1 FROM categories c WHERE c.image=m.url)""")
        used = cur.fetchone()["used"]

        cur.execute(
            """SELECT COUNT(*) AS c FROM media_files m
               WHERE EXISTS (SELECT 1 FROM product_images pi WHERE pi.url = m.url)"""
        )
        category_products = cur.fetchone()["c"]
        cur.execute(
            """SELECT COUNT(*) AS c FROM media_files m
               WHERE NOT EXISTS (
                     SELECT 1 FROM product_images pi WHERE pi.url = m.url)"""
        )
        category_other = cur.fetchone()["c"]

        from app.services.media_lifecycle import preview_orphan_cleanup

        cleanup_preview = preview_orphan_cleanup(cur)

        orphaned_count, orphaned_size = 0, 0
        cur.execute("SELECT storage_path FROM media_files")
        known = {r["storage_path"] for r in cur.fetchall()}
        for rel, abs_path in _iter_media_tree(settings.resolved_media_dir()):
            if rel not in known:
                orphaned_count += 1
                try:
                    orphaned_size += os.path.getsize(abs_path)
                except OSError:
                    pass

        return {
            "total": row["total"],
            "total_size": int(row["total_size"]),
            "used": used,
            "unused": row["total"] - used,
            "category_products": category_products,
            "category_other": category_other,
            "cleanup_candidates": cleanup_preview["count"],
            "cleanup_candidates_size": cleanup_preview["total_size"],
            "orphaned": orphaned_count,
            "orphaned_size": orphaned_size,
        }
    finally:
        conn.close()


@router.post("/media/scan")
def scan_storage(user: dict = Depends(require_admin)):
    """Storage audit: detect orphaned files and missing files. Nothing is deleted."""
    conn, cur = admin_cursor()
    try:
        cur.execute("SELECT storage_path FROM media_files")
        known = {r["storage_path"] for r in cur.fetchall()}
        missing_on_disk, orphans = [], []
        for path in known:
            if not os.path.exists(os.path.join(settings.resolved_media_dir(), path)):
                missing_on_disk.append(path)
        for rel, abs_path in _iter_media_tree(settings.resolved_media_dir()):
            if rel not in known:
                orphans.append({"path": rel, "size": os.path.getsize(abs_path)})
        return {"db_records": len(known), "orphaned": orphans,
                "orphaned_count": len(orphans),
                "orphaned_size": sum(o["size"] for o in orphans),
                "missing_on_disk": missing_on_disk}
    finally:
        conn.close()


@router.get("/media/{media_id}")
def get_media(media_id: int, user: dict = Depends(require_admin)):
    conn, cur = admin_cursor()
    try:
        cur.execute("SELECT * FROM media_files WHERE id=%s", (media_id,))
        m = cur.fetchone()
        if not m:
            raise HTTPException(404, "Медіа не знайдено")
        cur.execute(
            """SELECT pi.product_id, pi.is_primary, p.name AS product_name
               FROM product_images pi JOIN products p ON p.id = pi.product_id
               WHERE pi.url=%s ORDER BY pi.product_id""", (m["url"],))
        usage = [dict(r) for r in cur.fetchall()]
        # Homepage slider references (same file may also be used as a slide image)
        cur.execute(
            """SELECT id, title, is_active FROM homepage_slides
               WHERE image=%s ORDER BY sort_order, id""", (m["url"],))
        slides = [dict(r) for r in cur.fetchall()]
        cur.execute(
            """SELECT id, name, slug FROM categories
               WHERE image=%s ORDER BY name, id""", (m["url"],))
        categories = [dict(r) for r in cur.fetchall()]
        return {
            "media": dict(m),
            "usage": usage,
            "slides": slides,
            "categories": categories,
        }
    finally:
        conn.close()


@router.delete("/media/{media_id}")
def delete_media(media_id: int, user: dict = Depends(require_admin)):
    conn, cur = admin_cursor()
    try:
        cur.execute("SELECT * FROM media_files WHERE id=%s", (media_id,))
        m = cur.fetchone()
        if not m:
            raise HTTPException(404, "Медіа не знайдено")

        counts = media_ref_counts(cur, m["url"])
        if _refs_in_use(counts):
            raise HTTPException(409, _in_use_message(counts))

        abs_path = os.path.join(settings.resolved_media_dir(), m["storage_path"])
        if os.path.exists(abs_path):
            try:
                os.remove(abs_path)
            except OSError as e:
                raise HTTPException(500, f"Не вдалося видалити файл: {e}")
        cur.execute("DELETE FROM media_files WHERE id=%s", (media_id,))
        return {"ok": True}
    finally:
        conn.close()


@router.get("/media/cleanup-unused/preview")
def cleanup_unused_media_preview(user: dict = Depends(require_admin)):
    """Preview orphan media eligible for manual cleanup (no deletions)."""
    conn, cur = admin_cursor()
    try:
        from app.services.media_lifecycle import preview_orphan_cleanup

        preview = preview_orphan_cleanup(cur)
        return {"ok": True, **preview}
    finally:
        conn.close()


@router.post("/media/cleanup-unused")
def cleanup_unused_media(user: dict = Depends(require_admin)):
    """Delete media with no product, slide or category references.

    Re-checks each row before delete; runs in batches. Skips temp/partial files.
    """
    conn, cur = admin_cursor()
    try:
        from app.services.media_lifecycle import (
            execute_orphan_cleanup,
            preview_orphan_cleanup,
        )

        preview = preview_orphan_cleanup(cur)
        if preview["count"] == 0:
            return {
                "ok": True,
                "deleted": 0,
                "deleted_size": 0,
                "skipped": 0,
                "errors": [],
                "message": "Немає медіа без привʼязки для видалення",
            }
        result = execute_orphan_cleanup(cur, batch_size=100)
        return {"ok": True, **result}
    finally:
        conn.close()


class MediaBulkDelete(BaseModel):
    ids: List[int]


@router.post("/media/bulk-delete")
def bulk_delete_media(body: MediaBulkDelete, user: dict = Depends(require_admin)):
    """Delete multiple media files. Refuses to delete any that are still referenced."""
    if not body.ids:
        raise HTTPException(status_code=400, detail="Список ID порожній")
    conn, cur = admin_cursor()
    try:
        deleted = 0
        skipped = 0
        errors = []
        for mid in body.ids:
            cur.execute("SELECT * FROM media_files WHERE id=%s", (mid,))
            m = cur.fetchone()
            if not m:
                skipped += 1
                continue
            counts = media_ref_counts(cur, m["url"])
            if _refs_in_use(counts):
                skipped += 1
                errors.append(f"ID {mid}: використовується у {_in_use_where(counts)}")
                continue
            abs_path = os.path.join(settings.resolved_media_dir(), m["storage_path"])
            if os.path.exists(abs_path):
                try:
                    os.remove(abs_path)
                except OSError as e:
                    errors.append(f"{m['storage_path']}: {e}")
                    continue
            cur.execute("DELETE FROM media_files WHERE id=%s", (mid,))
            deleted += 1
        return {"ok": True, "deleted": deleted, "skipped": skipped, "errors": errors}
    finally:
        conn.close()
