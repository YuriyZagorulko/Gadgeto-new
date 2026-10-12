"""Batch migration: download supplier URLs into local media storage."""

from __future__ import annotations

import argparse
import logging
import time

from app.core.config import settings
from app.core.db_connect import managed_cursor
from app.services.image_storage_mode import effective_image_storage_mode
from app.services.product_image_storage import download_and_store, StoredImage

logger = logging.getLogger(__name__)


def _select_batch(cur, *, after_id: int, batch_size: int, limit_remaining: int):
    batch = batch_size
    if limit_remaining > 0:
        batch = min(batch, limit_remaining)
    cur.execute(
        """SELECT pi.id, pi.product_id, pi.url, pi.path, s.code AS supplier_code
           FROM product_images pi
           JOIN products p ON p.id = pi.product_id
           LEFT JOIN suppliers s ON s.id = p.supplier_id
           WHERE pi.id > %s
             AND pi.is_supplier_image = TRUE
             AND pi.is_suppressed = FALSE
             AND pi.media_id IS NULL
             AND pi.url ~* '^https?://'
           ORDER BY pi.id
           LIMIT %s""",
        (after_id, batch),
    )
    return cur.fetchall()


def migrate_product_images(
    *,
    batch_size: int = 100,
    limit: int = 0,
    sleep_sec: float = 0.05,
    dry_run: bool = False,
) -> int:
    mode = effective_image_storage_mode("supplier_url")
    if mode != "local":
        print(
            "[migrate-product-images] ERROR: PRODUCT_IMAGES_STORAGE_MODE must be "
            "'local' (current effective mode is supplier_url)."
        )
        return 2

    root = settings.resolved_media_dir()
    print(f"[migrate-product-images] storage root: {root}")
    if dry_run:
        print("[migrate-product-images] DRY RUN — no downloads")

    stats = {"processed": 0, "ok": 0, "skipped": 0, "failed": 0}
    after_id = 0

    while True:
        if limit and stats["processed"] >= limit:
            break
        remaining = (limit - stats["processed"]) if limit else 0
        with managed_cursor() as cur:
            rows = _select_batch(
                cur,
                after_id=after_id,
                batch_size=batch_size,
                limit_remaining=remaining,
            )
            if not rows:
                break
            for row in rows:
                if limit and stats["processed"] >= limit:
                    break
                stats["processed"] += 1
                after_id = row["id"]
                url = row["url"]
                pid = row["product_id"]
                if dry_run:
                    print(f"  would fetch product={pid} image_id={row['id']} url={url[:80]}…")
                    continue
                from app.services.product_image_storage import lookup_by_source_url

                cached = lookup_by_source_url(cur, url)
                if cached:
                    cur.execute(
                        """UPDATE product_images
                           SET url = %s, media_id = %s,
                               path = COALESCE(NULLIF(BTRIM(path), ''), %s),
                               updated_at = NOW()
                           WHERE id = %s AND media_id IS NULL""",
                        (cached.url, cached.media_id, url, row["id"]),
                    )
                    stats["skipped"] += 1
                    continue
                outcome = download_and_store(
                    url, cur, product_id=pid,
                    supplier_code=row["supplier_code"],
                )
                if isinstance(outcome, StoredImage):
                    cur.execute(
                        """UPDATE product_images
                           SET url = %s, media_id = %s,
                               path = COALESCE(NULLIF(BTRIM(path), ''), %s),
                               updated_at = NOW()
                           WHERE id = %s AND media_id IS NULL""",
                        (outcome.url, outcome.media_id, url, row["id"]),
                    )
                    stats["ok"] += 1
                else:
                    stats["failed"] += 1
                if sleep_sec and not dry_run:
                    time.sleep(sleep_sec)

        print(
            f"[migrate-product-images] progress processed={stats['processed']} "
            f"ok={stats['ok']} skipped={stats['skipped']} failed={stats['failed']} "
            f"last_id={after_id}"
        )

    print(f"[migrate-product-images] done: {stats}")
    return 0 if stats["failed"] == 0 else 1


def add_cli_subparser(sub) -> None:
    p = sub.add_parser(
        "migrate-product-images",
        help="Download existing supplier product_images URLs into local storage.",
    )
    p.add_argument("--batch-size", type=int, default=100)
    p.add_argument("--limit", type=int, default=0, help="Max rows (0 = all)")
    p.add_argument("--sleep", type=float, default=0.05, dest="sleep_sec")
    p.add_argument("--dry-run", action="store_true")


def run_cli(args) -> int:
    return migrate_product_images(
        batch_size=args.batch_size,
        limit=args.limit,
        sleep_sec=args.sleep_sec,
        dry_run=args.dry_run,
    )
