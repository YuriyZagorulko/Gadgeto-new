# Local product image storage

Gadgeto can persist supplier product photos on the shop’s own disk instead of
hot-linking supplier CDNs. The same mechanism is used by **all** supplier import
paths (price feeds, content feeds, Yugcontract pictures, etc.).

## Architecture

| Layer | Responsibility |
|--------|----------------|
| `suppliers.config_json.image_storage_mode` | Per-supplier switch set in the admin cabinet («Налаштування імпорту»): `local` downloads images on import for that supplier only; `supplier_url` keeps legacy hot-linking. There is **no** global env override. |
| `app.services.image_storage_mode.effective_image_storage_mode` | Reads the supplier’s config (default `supplier_url`); the import path consults it per supplier. |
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

## Configuration

The download mode is **per supplier**, configured in the admin cabinet →
suppliers → «Налаштування імпорту» (stored as `config_json.image_storage_mode`).
There is no global environment switch: an env `PRODUCT_IMAGES_STORAGE_MODE`
variable existed historically but has been removed and is ignored.

## Environment variables

| Variable | Default (dev) | Description |
|----------|---------------|-------------|
| `PRODUCT_IMAGES_STORAGE_PATH` | *(empty)* | Absolute directory for downloaded image files. Empty → `MEDIA_DIR` (resolved to an absolute path). |
| `MEDIA_DIR` | `./media` | Legacy name; still used when `PRODUCT_IMAGES_STORAGE_PATH` is unset. |
| `MEDIA_BASE_URL` | `/media` | URL prefix stored in DB and returned to clients. |

Misconfiguration (non-absolute path, or non-writable directory) fails at **startup** with an explicit error — the app does not silently fall back to a temp directory.

## Docker / Coolify volumes

**Development** (`docker-compose.yml`): `./data/media` → `/app/media`. To exercise local storage for a supplier, set `PRODUCT_IMAGES_STORAGE_PATH=/app/media` (already the compose default) and switch the supplier’s «Налаштування імпорту» mode to `local` in the admin cabinet:

```env
PRODUCT_IMAGES_STORAGE_PATH=/app/media
```

**Production** (`docker-compose.production.yml`) — bind mount configured in the repo:

1. Host directory on the production server (must already exist as a **directory**
   before the first `docker compose up` — Docker creates an empty root-owned
   directory otherwise, e.g. on a typo):
   `/media/yuri/5320da06-3690-40f7-9731-205db7e129d1/gadgeto_media`
2. Mounted into **both** `backend` and `celery-worker` at the same container
   path (identical file set for imports and HTTP serving):
   `/media/yuri/5320da06-3690-40f7-9731-205db7e129d1/gadgeto_media:/app/media`
3. Inside containers (compose `environment:`):
   ```env
   PRODUCT_IMAGES_STORAGE_PATH=/app/media
   MEDIA_DIR=/app/media
   ```
   `PRODUCT_IMAGES_STORAGE_MODE` no longer exists — the mode is per-supplier
   (`suppliers.config_json.image_storage_mode`, admin cabinet).
4. Production containers run as root, so writes only need the host directory to
   be writable for root. Verify after deploy:
   `docker exec gadgeto-backend sh -c 'test -w /app/media && echo OK'`.

The legacy **named volume** `media_data` is still *declared* in the production
compose but no longer mounted by any service — keep the declaration until the
transition is confirmed and the volume is verified unused (do not delete it
yet). If backend and worker ever mount different sources, imports and HTTP
serving diverge — both must keep the bind mount above.

The API **refuses to start** if the
configured directory is missing or not writable — it will not write into an
ephemeral container layer instead.

Only **backend** (read/write for admin uploads) and **celery-worker** (import
downloads) need write access. The Next.js containers only proxy `/media` to the
API.

### Startup guard (fail-closed, mandatory for the separate disk)

A healthcheck or a Pre-deployment Command is **not** enough: without the disk,
the containers would start normally and write into an empty directory. Instead,
both media containers verify a **marker file inside `/app/media` before the
application process starts**:

1. The image `ENTRYPOINT` is `backend/scripts/start_with_media_guard.sh`.
   When `GADGETO_MEDIA_MOUNT_GUARD=1` (set **only** for `backend` and
   `celery-worker` in `docker-compose.production.yml`), it runs
   `backend/scripts/media_mount_guard.sh` **before** the original
   `/entrypoint.sh` and before the container `command`, then `exec`s into the
   original entrypoint — PID 1, `SIGTERM` handling and graceful shutdown are
   unchanged.
2. The guard exits non-zero (container dies **before** uvicorn/Celery start
   and before any image write) unless **both** hold:
   - `/app/media` is a real mount point (checked via
     `/proc/self/mountinfo` — a container-layer directory without a bind mount
     can never pass);
   - the marker `/app/media/.gadgeto_media_mounted` exists and is readable.
3. The guard **never creates** the marker itself, and the image contains
   neither the marker nor the disk UUID — otherwise Docker's auto-created
   empty bind directory (typo / missing path) would defeat the check.

Services without the flag (`migrate`, `bootstrap`, `release-gate`,
`celery-beat`) are unaffected: the wrapper simply `exec`s the original
entrypoint.

#### Creating the marker (on the server, before deploying this change)

The marker must be created **on the host, inside the already-mounted
directory, only after verifying the actual mount point and filesystem UUID**:

```bash
UUID="5320da06-3690-40f7-9731-205db7e129d1"
MEDIA="/media/yuri/$UUID/gadgeto_media"

# 1) The directory must live ON the data disk: `findmnt -T` must print the
#    disk mount (…/5320da06-…) — if it prints "/", the disk is NOT mounted:
#    STOP, do not create the marker.
findmnt -T "$MEDIA"

# 2) The filesystem UUID must match exactly (fallback: blkid).
findmnt -no UUID -T "$MEDIA"
# blkid -s UUID -o value "$(findmnt -no SOURCE -T "$MEDIA")"

# 3) Only if 1) and 2) are correct — create the marker:
touch "$MEDIA/.gadgeto_media_mounted"
```

Rules:

- **Never** create the marker from inside a container (`docker exec …`) — it
  would land in the container layer / an empty directory and bypass the guard.
- The marker lives **on the disk**: after an unmount it disappears and the
  containers refuse to start again; re-verify with the procedure above after
  remounting (never copy a stale marker from elsewhere).
- Rollback of the guard: remove `GADGETO_MEDIA_MOUNT_GUARD=1` from `backend` /
  `celery-worker` in `docker-compose.production.yml` and redeploy. The marker
  file on the disk is harmless and may stay.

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
- Startup guard: `[media-guard] OK: …` before `Starting: …`; a crash loop with
  `[media-guard] FATAL: …` means the media disk is not mounted or the marker
  `.gadgeto_media_mounted` is missing (see §Startup guard).
- Import warnings: Ukrainian messages on failed downloads / preserved local copies.
- SQL: `SELECT * FROM product_image_fetch_failures ORDER BY last_attempt_at DESC LIMIT 50;`
- Missing file: `media_files` row exists but file absent under its `storage_path` (`custom-uploads/…`, `supplier-images/<code>/…` or legacy `products/…`) → re-run migration for that URL (supplier rows) or restore from backup (manual uploads).

## Production rollout checklist

1. Verify the host path `/media/yuri/5320da06-3690-40f7-9731-205db7e129d1/gadgeto_media`
   exists as a directory (`ls -ld`), is on the mounted data disk, not the root
   partition (`findmnt -T <path>`), has free space/inodes (`df -h <path>`), and
   matches the compose string byte-for-byte — a mismatch makes Docker create a
   new empty directory at deploy time.
2. If the directory is fresh: `mkdir -p <path>/custom-uploads/products <path>/supplier-images`
   (containers run as root — no chown required).
3. Create the startup-guard marker **only after** verifying the actual mount
   point and filesystem UUID (`findmnt -T <path>` → the disk mount, **not** `/`;
   `findmnt -no UUID -T <path>` → `5320da06-3690-40f7-9731-205db7e129d1`):
   `touch <path>/.gadgeto_media_mounted` — without it `backend` and
   `celery-worker` refuse to start before the app (see §Startup guard).
   Never create it inside a container.
4. Compose already mounts `<path>:/app/media` on **backend** and
   **celery-worker** — confirm Coolify does not re-add an override for
   `media_data`; keep the `media_data` declaration until the transition is
   confirmed.
5. Set env vars (`PRODUCT_IMAGES_STORAGE_PATH=/app/media`, `MEDIA_DIR=/app/media`).
6. Deploy migrations (`065`) before or with the release that enables local mode.
7. Deploy app; confirm `/health`, startup log `Product image local storage OK`
   and `[media-guard] OK` in the `backend`/`celery-worker` logs.
8. In the admin cabinet, set each supplier’s «Налаштування імпорту» mode (`local` / `supplier_url`).
9. `migrate-product-images --dry-run --limit 20`, then incremental live batches.
10. Verify `/media/custom-uploads/…` and `/media/supplier-images/…` via storefront rewrite and homepage image filters.

## Storefront fallback

For suppliers with `image_storage_mode = supplier_url` nothing changed: the
supplier `https://` URL in `product_images.url` is served as-is (legacy
hot-linking).

For suppliers with `image_storage_mode = local` there is NO supplier-CDN
fallback: if the download failed, the feed entry has no public image until a
retry succeeds (the source URL is kept in `product_images.path` and in
`product_image_fetch_failures` for the retry). On import, a legacy row that
still exposes the supplier URL is neutralized to a blank `url` (row and
`path` are kept so the next import retries it). Public API queries additionally
filter to local `/media/...` rows for local-mode suppliers, so rows imported
before this fix cannot leak a supplier URL to the storefront either.
