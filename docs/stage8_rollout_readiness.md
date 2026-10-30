# Stage 8 — Supplier purchase cost rollout readiness

**Date:** 2026-10-29  
**Scope:** readiness review only (no deploy, no staging/prod migration, no imports, no commit/push).  
**Builds on:** Stage 7.2 (USD purchase cost), Stage 7.3 (verification on `gadgeto_test`).

---

## 1. Local diff readiness

### Git state (verified locally)

```
Branch: main...origin/main (uncommitted)
Modified tracked:  import_runner.py, importer_service.py, itlink.py, supplier.py, docs/imports.md
Untracked (Stage 7): supplier_purchase_cost.py, migration 098, tests ×3, SUPPLIER_PURCHASE_COST.md, stage7_3_review.md
Alembic heads: 098_supplier_purchase_cost_usd (single head)
```

### In scope for rollout (complete)

| Area | Artifact | Role |
|------|----------|------|
| Schema | `migrations/versions/098_supplier_purchase_cost_usd.py` | Nullable purchase columns + history table |
| Normalization | `backend/app/imports/supplier_purchase_cost.py` | UAH/USD drafts, FX, history dedup helpers |
| Parse | `backend/app/imports/itlink.py` | `purchase_cost_draft` on each YML offer (IT-Link + Royal Toys parser) |
| Persist | `backend/app/imports/import_runner.py` | `_persist_supplier_purchase_cost` after supplier snapshot |
| Orchestration | `backend/app/imports/importer_service.py` | Temp feed cleanup in outer `finally` (no feed archive) |
| Model | `backend/app/models/supplier.py` | SQLAlchemy columns (documentation parity) |
| Docs | `docs/imports.md`, `docs/SUPPLIER_PURCHASE_COST.md`, `docs/stage7_3_review.md` | Operator + semantics |
| Tests | `test_supplier_purchase_cost*.py`, `test_098_*.py` | 16 passed on `gadgeto_test` (Stage 7.3) |

### Explicitly out of scope / removed (must not re-enter deploy)

- `supplier_feed_archive.py`, `SUPPLIER_FEED_ARCHIVE_*`, persistent YML/XML archive docs — **absent** from tree.
- No changes to `products.purchase_cost`, retail `calculate_price`, or `markup_rules`.
- **No unrelated product-editor / variation work** in current working tree (only Stage 7 files above).

### Minor fix during Stage 8

- Stale comment in `importer_service.py` (`archived` → `cleanup`) so rollout docs match behavior.

### Pre-merge gate (human)

- [ ] Review full diff (`git diff` + untracked files).
- [ ] Approve commit/PR (not done in Stage 8).
- [ ] Confirm Coolify deploy includes **migrate** one-shot before workers (existing process).

---

## 2. Staging environment

### What the repo documents

| Source | Finding |
|--------|---------|
| `docs/DEPLOYMENT.md` | **Separate Coolify projects** for staging and production on one host; staging hostname example `staging.gadgeto.com.ua` in CORS comments. |
| `docs/staging/DEPLOYMENT_DURING_PIPELINE.md` | Staging procedures explicitly: **“Do not run against production”**, disposable DB, release-gate tests. |
| `docker-compose.yml` | Local dev only (`./data/feeds`, not staging). |
| `docker-compose.production.yml` | Production-oriented compose; not a dedicated staging file in repo. |

### What Stage 8 did **not** verify (blocker for “staging tested” claims)

- No SSH/Coolify/API access to confirm staging project exists, URL, or DB isolation.
- No `alembic current` on staging DB.
- No staging import or migration executed.

### Safe verification options (require operator + approval)

| Option | Isolation | Use when |
|--------|-----------|----------|
| **A. Documented staging Coolify project** | Separate DB volume / DSN from prod | Preferred per `DEPLOYMENT.md` |
| **B. Local `gadgeto_test` + pytest** | Already done (098 applied, 16 tests) | Proves code + schema logic, not live staging |
| **C. Disposable Postgres + restore prod snapshot** | Offline clone | Migration drill without touching prod write path |

**Do not** point migration or test imports at production without explicit approval.

---

## 3. Migration 098 application plan (Alembic only)

### Current revision expectations

| Environment | Expected before rollout | After rollout |
|-------------|-------------------------|---------------|
| Production (typical) | `097_product_variation_group_option_attribute` | `098_supplier_purchase_cost_usd` |
| Local dev `gadgeto` (observed) | `097_*` | Apply on deploy/migrate service |
| Local `gadgeto_test` (observed) | **`098_*` already** | N/A (test only) |

Confirm on target: `alembic -c migrations/alembic.ini current` (with env `DATABASE_URL` for **that** environment only).

### Preconditions

1. **Release gate idle** — `python -m app.cli release-gate wait-for-idle` (Coolify pre-deploy hook per `docs/DEPLOYMENT.md`); no long `catalog_sync_runs` in `RUNNING`.
2. **Single Alembic head** — `alembic heads` → exactly one (`098_*`).
3. **Backup** — mandatory before migration (`docs/DEPLOYMENT.md`):
   ```bash
   pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB" -f "backups/pre-098-$(date +%Y%m%d-%H%M).dump"
   ```
4. **Rollback artifact** — store dump off-host; note `alembic downgrade -1` reverses 098 **only** if no dependent data relies on new columns (history rows would be dropped on downgrade).

### Application order (staging first, then prod after sign-off)

Production/staging deploy path (existing):

1. Pre-hook: wait-for-idle.
2. `release-gate enter-migrate` → **`alembic -c migrations/alembic.ini upgrade head`** (migrate container) → `release-gate complete`.
3. Backend + celery-worker start **after** migrate success.

**No manual SQL** for DDL; use Alembic only.

### Post-migration schema checks (read-only)

```sql
-- Alembic stamp
SELECT version_num FROM alembic_version;

-- New columns (sample)
SELECT column_name, data_type, numeric_precision, numeric_scale, is_nullable
FROM information_schema.columns
WHERE table_name = 'supplier_products'
  AND column_name LIKE 'purchase%' OR column_name LIKE 'source_purchase%'
ORDER BY column_name;

-- History table exists
SELECT COUNT(*) FROM information_schema.tables
WHERE table_name = 'supplier_product_purchase_cost_history';

-- Existing rows untouched (purchase fields NULL until next import)
SELECT COUNT(*) FILTER (WHERE purchase_cost_usd IS NOT NULL) AS with_usd,
       COUNT(*) AS total
FROM supplier_products;
```

Expected:

- 8 new nullable columns on `supplier_products`.
- Empty `supplier_product_purchase_cost_history` until first post-098 import.
- **No** change to `products.price` or `supplier_products.last_price` from migration itself.

### Downgrade (emergency only, with approval)

```bash
alembic -c migrations/alembic.ini downgrade 097_product_variation_group_option_attribute
```

Drops history table and purchase columns; **does not** restore purchase data from history if already written.

---

## 4. Controlled import verification (staging — after migration + separate approval)

Goal: one **reproducible** check that feed → USD → DB → history works, without relying on full-catalog blast radius.

### Recommended approach: “anchor SKU” spot check

**Before import (record baseline for one SKU):**

```sql
SELECT sp.supplier_sku, sp.last_price, sp.purchase_cost_usd, sp.source_purchase_amount,
       sp.purchase_usd_rate, sp.purchase_cost_status, p.price AS retail_kop
FROM supplier_products sp
JOIN products p ON p.id = sp.product_id
WHERE sp.supplier_id = (SELECT id FROM suppliers WHERE code = 'itlink' LIMIT 1)
  AND sp.supplier_sku = '<ANCHOR_VENDOR_CODE>'
LIMIT 1;
```

Choose `<ANCHOR_VENDOR_CODE>` that:

- Is already mapped and published on **staging**.
- Appears in the current IT-Link or Royal Toys feed with a stable `<price>`.

**Operator step (requires approval):** run **one** supplier import job on staging (prefer supplier with smaller mapped subset; IT-Link often smaller than Royal Toys full catalog).

**System settings (read before import):**

```sql
SELECT value FROM settings WHERE key = 'import_usd_rate';
```

Observed on local dev DB (reference only, **not staging**): `44.78` (UAH per 1 USD).

### Worked example (math checklist)

If feed `<price>` = **443.00 UAH** and `import_usd_rate` = **44.3**:

- Expected `source_purchase_amount` = 443.00, currency UAH  
- Expected `purchase_cost_usd` = 443 / 44.3 = **10.0000** USD (4 dp)  
- Expected `purchase_cost_status` = `confirmed`  
- Expected `last_price` = retail **kopecks after markup** (≠ 443×100 unless markup 1×)  
- **`products.purchase_cost`** remains NULL unless manually set  

After **second** import with **unchanged** feed price and rate:

- `supplier_product_purchase_cost_history` row count for that `supplier_product_id` **unchanged**.

After rate change (settings) with **unchanged** feed UAH:

- New history row with `change_reason` = **`fx_rate`**.

### Pass / fail

| Check | Pass |
|-------|------|
| `purchase_cost_usd` matches formula | Within 0.0001 USD |
| `purchase_usd_rate` matches settings at import time | Exact snapshot stored |
| `last_price` still retail | Not equal to raw feed UAH×100 |
| History | 1 row on first write; no duplicate on unchanged re-import |
| Temp feed files | Removed under `/data/feeds` (no new archive tree) |
| `purchase_cost_status = unconfirmed` | Only when price invalid or rate missing; `purchase_cost_usd` NULL |

### Alternative if full staging import is too heavy

Run on **staging DB clone** or **`gadgeto_test`** (already validated):

```bash
TEST_DATABASE_URL=postgresql+asyncpg://gadgeto_test:...@localhost:5432/gadgeto_test \
  pytest tests/test_supplier_purchase_cost_persist.py -q
```

This does **not** replace one live staging import sign-off before production.

---

## 5. Production rollout sequence

| Step | Action | Approval |
|------|--------|----------|
| 1 | Code review + merge/release artifact | Team |
| 2 | Staging: backup → release-gate idle → deploy → migrate 098 → schema SQL checks | Staging |
| 3 | Staging: controlled import + anchor SKU verification | **Separate import approval** |
| 4 | Production: backup (`pg_dump -Fc`) + pre-hook idle | **Production deploy approval** |
| 5 | Production: migrate 098 via migrate service | Same release |
| 6 | Post-migrate schema checks (read-only) | Operator |
| 7 | Production import | **Separate import approval** (not in initial deploy) |
| 8 | Spot-check USD + history + retail unchanged for sample SKUs | Operator |
| 9 | Written rollout report | Operator |

### Stop conditions (do not proceed)

- `alembic upgrade` fails or multiple heads.
- `release-gate wait-for-idle` timeout with active pipeline (exit 2).
- Post-migrate: missing columns/table.
- Import: spike in `failed_count` or widespread `purchase_cost_status = unconfirmed` without known cause.
- Unexpected change in `products.price` for SKUs not expected to move (compare pre/post export sample).

### Recovery

| Failure | Action |
|---------|--------|
| Migrate failed mid-release | `release-gate fail`; fix forward; **do not** run prod import on old schema. Restore from pre-098 dump if DB inconsistent. |
| Migrate OK, import bad data | Stop imports; purchase columns are per-row — fix rate/settings; re-import; history is append-only (no auto rewrite of old rows). |
| Need to revert code only | Redeploy previous image; DB can stay at 098 (new columns nullable, unused by old code). |
| Need to revert schema | Approved `alembic downgrade` to 097 + restore from backup if data loss unacceptable. |

---

## 6. Permissions still required (not executed in Stage 8)

| Operation | Status |
|-----------|--------|
| Git commit / push / PR merge | Not done |
| Staging deploy + migrate 098 | Not done |
| Staging supplier import | Not done |
| Production deploy + migrate | Not done |
| Production import | Not done |
| Backfill historical purchase costs | Out of scope |
| `products.purchase_cost` mass fill | Forbidden without plan |
| Google Ads | Not in scope |

---

## 7. Test evidence (local, reproducible)

```bash
cd backend
TEST_DATABASE_URL="postgresql+asyncpg://gadgeto_test:gadgeto_test@localhost:5432/gadgeto_test" \
  PYTHONDONTWRITEBYTECODE=1 pytest \
  tests/test_supplier_purchase_cost.py \
  tests/migrations/test_098_supplier_purchase_cost.py \
  tests/test_supplier_purchase_cost_persist.py \
  tests/test_royaltoys_importer.py::test_cleanup_removes_job_feed \
  tests/test_royaltoys_importer.py::test_royaltoys_parse_uses_supplier_code_for_markup \
  -q
```

**Last known result (Stage 7.3):** 16 passed, 0 skipped, 0 failed.

Staging/production test runs: **not performed** in Stage 8.

---

## 8. Blockers and limitations

| Item | Severity |
|------|----------|
| Staging Coolify/DB not live-checked in Stage 8 | Medium — operator must confirm DSN isolation before migrate |
| No staging import executed | Medium — required before prod import approval |
| Code not on origin/main until commit/PR | Expected |
| `confirmed` status label (semantic nuance documented, not renamed) | Low — see `SUPPLIER_PURCHASE_COST.md` |
| Import job may `SUCCEEDED` with per-SKU failures (existing behavior) | Low — monitor `failed_count` + `unconfirmed` SKUs |
| Clean DB migration chain historical blocker (`003`/`brands`) | Unchanged — **upgrade on existing DB only** (normal prod/staging path) |

---

## 9. Readiness verdict

| Question | Answer |
|----------|--------|
| **Ready for staging rollout approval?** | **Yes, conditionally** — local diff is complete and tested on `gadgeto_test`; migration 098 is additive and reviewed. Proceed only after PR merge plan and **confirmed staging environment**. |
| **Ready for production?** | **No** — requires successful staging migrate + controlled import verification + explicit production deploy and import approvals. |
| **Operations remaining** | Commit/PR → staging backup + migrate → staging import spot-check → production steps 4–9 above. |

---

## Related documents

- `docs/SUPPLIER_PURCHASE_COST.md` — storage, FX, status semantics  
- `docs/stage7_3_review.md` — migration + test verification  
- `docs/DEPLOYMENT.md` — release gate, migrate service, backups  
- `docs/staging/DEPLOYMENT_DURING_PIPELINE.md` — staging-only pipeline tests  
- `.cursor/skills/database-migrations/SKILL.md` — migration discipline  
