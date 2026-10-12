# Local product image storage

Gadgeto can persist supplier product photos on the shop’s own disk instead of
hot-linking supplier CDNs. The same mechanism is used by **all** supplier import
paths (price feeds, content feeds, Yugcontract pictures, etc.).

## Architecture

| Layer | Responsibility |
|--------|----------------|
| `PRODUCT_IMAGES_STORAGE_MODE` | Global switch: `local` forces download for every supplier import; `supplier_url` keeps legacy behaviour unless a supplier’s `config_json.image_storage_mode` is `local`. |
| `app.services.product_image_storage` | HTTPS download, SSRF checks, streaming size limits, magic-byte validation, sha256 dedup, atomic file write, file locks. |
| `media_files` | One row per physical file (`storage_path`, public `url`, `sha256`, optional `source_url`). |
| `product_images` | Gallery rows; `url` is what the storefront uses (`/media/...` when local). Column `path` stores the **supplier HTTPS URL** for re-import matching only — it is **not** a filesystem path and is never used for disk I/O. |
| FastAPI `/media` | Serves files from `settings.resolved_media_dir()`. |
| Next.js | Rewrites `/media/*` → backend (see `frontend/next.config.js`). |

Public URLs never contain host filesystem paths such as `/mnt/gadgeto-images`.

## Storage layout (manual vs supplier)

Local files are split into two trees under `MEDIA_DIR`. The discriminator is the
**`storage_path` prefix** stored in `media_files` — no extra DB column is needed:

| Tree | Written by | Path |
|------|-----------|------|
| `custom-uploads/products/<uuid>.<ext>` | Manual admin uploads (media library, product editor, slides, banners — via `app.api.admin.media.save_upload`). | Re-backup target; not re-downloadable. |
| `supplier-images/<supplier_code>/<sha256>.<ext>` | Supplier import downloads (`app.services.product_image_storage`). | Re-downloadable; `supplier_code` is sanitized to `[a-z0-9_-]` (falls back to `_unknown`). |

Both trees are served under the same `/media/` prefix, so a URL like
`/media/custom-uploads/products/x.jpg` or `/media/supplier-images/erc/<sha>.jpg`
resolves through the single StaticFiles mount. Legacy files under `products/`
keep working (existing `/media/products/...` URLs are never rewritten).

Supplier deduplication (by `source_url` / `sha256`) is **scoped to exclude the
`custom-uploads/` tree**, so a supplier image can never resolve to (or overwrite)
a manual upload, even if the bytes are identical. Manual uploads always store
`NULL` `sha256` and `NULL` `source_url`, so they are additionally never matched
by supplier dedup.

## Environment variables

| Variable | Default (dev) | Description |
|----------|---------------|-------------|
| `PRODUCT_IMAGES_STORAGE_MODE` | `supplier_url` | `local` or `supplier_url`. |
| `PRODUCT_IMAGES_STORAGE_PATH` | *(empty)* | Absolute directory for image files when mode is `local`. Empty → `MEDIA_DIR` (resolved to an absolute path). |
| `MEDIA_DIR` | `./media` | Legacy name; still used when `PRODUCT_IMAGES_STORAGE_PATH` is unset. |
| `MEDIA_BASE_URL` | `/media` | URL prefix stored in DB and returned to clients. |

Misconfiguration (non-absolute path with `local`, or non-writable directory) fails at **startup** with an explicit error — the app does not silently fall back to a temp directory.

## Docker / Coolify volumes

**Development** (`docker-compose.yml`): `./data/media` → `/app/media`. To exercise local storage:

```env
PRODUCT_IMAGES_STORAGE_MODE=local
PRODUCT_IMAGES_STORAGE_PATH=/app/media
```

**Production** target layout:

1. Mount a host HDD directory (example: `/mnt/gadgeto-images`) into **both**
   `backend` and `celery-worker` at `/app/media`.
2. Set inside containers:
   ```env
   PRODUCT_IMAGES_STORAGE_MODE=local
   PRODUCT_IMAGES_STORAGE_PATH=/app/media
   MEDIA_DIR=/app/media
   ```
3. Ensure the container user can write to the mount (`chown` / `chmod` on the host).

The default production compose file declares a **named volume** `media_data`
(stored on the Docker host SSD, not your HDD). **Before enabling local storage
in production**, replace `media_data:/app/media` on **both** `backend` and
`celery-worker` with a bind mount, e.g. `/mnt/gadgeto-images:/app/media`, in
Coolify’s volume UI. Keep `PRODUCT_IMAGES_STORAGE_PATH=/app/media` (container
path). If backend and worker mount different volumes, imports and HTTP serving
will diverge.

When `PRODUCT_IMAGES_STORAGE_MODE=local`, the API **refuses to start** if the
configured directory is missing or not writable — it will not write into an
ephemeral container layer instead.

Only **backend** (read/write for admin uploads) and **celery-worker** (import
downloads) need write access. The Next.js containers only proxy `/media` to the
API.

## Disk, permissions, backup

- Plan ~60k products × average photo size; monitor free space on the HDD mount.
- Backup: snapshot or `rsync` the **`products/`** subtree under the storage root
  plus a DB dump (`media_files`, `product_images`).
- Restore: restore files first, then DB, so `storage_path` / `url` stay consistent.

## Behaviour on import

1. Normalize supplier URL.
2. If `media_files.source_url` already exists and the file is on disk → reuse.
3. Else download (retries on transient errors), validate, write atomically.
4. Update `product_images.url` / `media_id`; store supplier URL in `product_images.path`.
5. If download fails but a local row already exists for that source → **keep** the local copy.
6. Failures are logged and recorded in `product_image_fetch_failures` for retry.

Empty feed image lists do **not** wipe existing galleries (unchanged contract).

## Migrating existing catalogue images

Do **not** run this automatically on deploy.

**Required first:** apply Alembic revision `065_product_image_storage` (`source_url`,
`product_image_fetch_failures`).

Safe sequence:

```bash
# 1) Preview only — no HTTP, no DB writes, no files
python -m app.cli migrate-product-images --dry-run --limit 20

# 2) Small live batch
python -m app.cli migrate-product-images --limit 100 --batch-size 50 --sleep 0.1

# 3) Full run (resume-safe; re-run skips rows that already have media_id)
python -m app.cli migrate-product-images --batch-size 100 --sleep 0.05
```

Options: `--batch-size`, `--limit`, `--sleep`, `--dry-run`. Progress prints
`processed`, `ok`, `skipped` (reused existing `media_files`), and `failed`.
Individual failures do not abort the command.

## Admin Media library

List endpoint `GET /api/admin/media` supports server-side filters (with pagination):

| Query | Values | Meaning |
|-------|--------|---------|
| `category` | `all` (default), `products`, `other` | **products** — at least one `product_images.url` match; **other** — no product gallery link (includes homepage slides and unreferenced files). |
| `usage` | `all`, `used`, `unused`, `missing` | Based on product + slide references and on-disk presence. |
| `mime_type`, `search`, `sort`, `order`, `page`, `per_page` | — | Unchanged. |

`GET /api/admin/media/stats` adds `category_products`, `category_other`,
`cleanup_candidates`, and `cleanup_candidates_size` for filter badges and cleanup preview.

## Orphan media cleanup (manual)

Admin UI flow: `GET /api/admin/media/cleanup-unused/preview` (count + size) → confirm →
`POST /api/admin/media/cleanup-unused` (batched delete with per-row re-check).

CLI (dry-run by default):

```bash
python -m app.cli cleanup-orphan-media              # preview only
python -m app.cli cleanup-orphan-media --execute    # delete unreferenced files
```

Candidates have **no** `product_images` and **no** `homepage_slides` reference. Partial
upload files (`*.part`) and `.locks/` are never touched. Nothing runs on deploy.

Physical file removal happens only when the row passes the reference check; DB row deletion
follows a successful unlink (or missing file on disk). Shared URLs are never removed while
any product or slide still references them.

## Diagnostics

- Startup log: `Product image local storage OK: …`
- Import warnings: Ukrainian messages on failed downloads / preserved local copies.
- SQL: `SELECT * FROM product_image_fetch_failures ORDER BY last_attempt_at DESC LIMIT 50;`
- Missing file: `media_files` row exists but file absent under its `storage_path` (`custom-uploads/…`, `supplier-images/<code>/…` or legacy `products/…`) → re-run migration for that URL (supplier rows) or restore from backup (manual uploads).

## Production rollout checklist

1. Prepare HDD: partition/mount at `/mnt/gadgeto-images`, filesystem with adequate inodes.
2. `mkdir -p /mnt/gadgeto-images/custom-uploads/products /mnt/gadgeto-images/supplier-images` and set ownership for the container UID.
3. Configure Coolify bind mount → `/app/media` on **backend** and **celery-worker** (replace `media_data`).
4. Set env vars (`PRODUCT_IMAGES_STORAGE_MODE=local`, `PRODUCT_IMAGES_STORAGE_PATH=/app/media`, `MEDIA_DIR=/app/media`).
5. Deploy migrations (`065`) before or with the release that enables local mode.
6. Deploy app; confirm `/health` and startup log `Product image local storage OK`.
7. `migrate-product-images --dry-run --limit 20`, then incremental live batches.
8. Verify `/media/custom-uploads/…` and `/media/supplier-images/…` via storefront rewrite and homepage image filters.

## Storefront fallback

Products without a local file but with a supplier `https://` URL in `product_images.url`
continue to work (gradual migration). Local `/media/...` URLs are preferred when
present. Homepage merchandising still requires a non-empty image URL in SQL.
