"""CLI: remove unreferenced local media files (dry-run by default pattern)."""

from __future__ import annotations

from app.core.db_connect import managed_cursor
from app.services.media_lifecycle import (
    delete_local_media_file,
    find_orphan_media_candidates,
    orphan_disk_bytes,
)


def cleanup_orphan_media(*, dry_run: bool = True) -> int:
    with managed_cursor() as cur:
        rows = find_orphan_media_candidates(cur)
    total_bytes = orphan_disk_bytes(rows)
    print(
        f"[cleanup-orphan-media] candidates={len(rows)} "
        f"approx_size={total_bytes} bytes dry_run={dry_run}"
    )
    if dry_run:
        for row in rows[:50]:
            print(f"  would delete id={row['id']} {row['storage_path']}")
        if len(rows) > 50:
            print(f"  … and {len(rows) - 50} more")
        return 0

    deleted = 0
    errors = 0
    with managed_cursor() as cur:
        for row in rows:
            ok = delete_local_media_file(
                cur, row["id"], row["storage_path"], row["url"]
            )
            if ok:
                deleted += 1
            else:
                errors += 1
    print(f"[cleanup-orphan-media] deleted={deleted} errors={errors}")
    return 0 if errors == 0 else 1


def add_cli_subparser(sub) -> None:
    p = sub.add_parser(
        "cleanup-orphan-media",
        help="Delete media_files (and disk) with no product/slide references.",
    )
    p.add_argument(
        "--execute",
        action="store_true",
        help="Actually delete (default is dry-run preview only).",
    )


def run_cli(args) -> int:
    return cleanup_orphan_media(dry_run=not args.execute)
