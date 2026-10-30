# Stage 7.3 — Final verification (USD supplier purchase costs)

**Date:** 2026-10-29 · **Scope:** review Stage 7.2 + integration tests · **Production:** not touched.

---

## Executive conclusion

**Ready for separate deployment approval** after:

1. `alembic upgrade head` on **staging** (includes revision `098_supplier_purchase_cost_usd`).
2. Controlled IT-Link / Royal Toys import on staging with spot checks on `supplier_products` + history.

Local dev DB `gadgeto` was **not** upgraded (still at `097_*`). Only isolated **`gadgeto_test`** received migration 098 for verification.

---

## 1. Migration 098 review

**File:** `migrations/versions/098_supplier_purchase_cost_usd.py`  
**Chain:** `097_product_variation_group_option_attribute` → `098_supplier_purchase_cost_usd` (single head).

### Schema changes

| Object | Change |
|--------|--------|
| `supplier_products` | 8 nullable columns (no DEFAULT on purchase fields → existing rows stay NULL) |
| `supplier_product_purchase_cost_history` | New table, FK → `supplier_products.id` ON DELETE CASCADE |

### Money types

- USD / source amounts: `NUMERIC(14, 4)` — matches app `USD_QUANT = 0.0001`.
- FX rate snapshot: `NUMERIC(14, 6)` — matches `RATE_QUANT`.
- Application uses `Decimal` end-to-end; no float in persistence path.

### Binding to supplier + SKU

- Current values: unique key `(supplier_id, supplier_sku)` on `supplier_products` (unchanged).
- History: `supplier_product_id` FK — one history stream per supplier offer row, not per `products.id`.

### Indexes / uniqueness

- History: indexes on `supplier_product_id`, `recorded_at`.
- **No** unique constraint on history (intentional append-only log).
- **No** change to `products.price`, `supplier_products.last_price`, or retail markup tables.

### Downgrade

- Drops indexes → history table → columns in reverse order; symmetric with upgrade.

### Safety for existing data

- Additive only; no UPDATE/DELETE of catalog data in migration.
- No backfill in migration.

### Gaps (acceptable for v1)

- `import_job_id` on history is not FK to `import_jobs` (nullable int only).
- No partial index for “latest row per supplier_product” (queries can use `ORDER BY recorded_at DESC LIMIT 1`).

---

## 2. USD storage & FX semantics (confirmed)

| Topic | Finding |
|-------|---------|
| Rate source | `settings.import_usd_rate` via `get_usd_rate()` |
| Direction | **UAH per 1 USD** (retail: `price_usd * rate → UAH`; purchase: `uah / rate → USD`) |
| UAH feed (IT-Link, Royal Toys) | `<price>` → `draft_from_uah_feed_price` |
| USD feed | `draft_from_usd_feed_price` — no second conversion (not used by YML path today) |
| Invalid / missing rate | `unconfirmed`, `purchase_cost_usd = NULL`, reason code set |
| `last_price` | Still `prod.price` (retail kopecks) in `_upsert_supplier_snapshot` |
| `products.purchase_cost` | Not written by import |

Data path:

```text
<price> UAH → draft_from_uah_feed_price → NormalizedProduct.purchase_cost_draft
→ _upsert_supplier_snapshot → UPDATE supplier_products purchase columns
→ INSERT history if state tuple changed
```

---

## 3. Status semantics (Stage 7.3 clarification)

**Issue:** `purchase_cost_status = confirmed` could be read as “full COGS confirmed”.

**Fix (minimal):**

- Comment in `supplier_purchase_cost.py`.
- **Status semantics** table in `docs/SUPPLIER_PURCHASE_COST.md`.

**Meaning of `confirmed`:** feed source price parsed + UAH→USD normalization succeeded with stored rate. **Not** VAT, delivery, landed cost, or ad margin proof.

---

## 4. No permanent feed archives (Stage 7 rollback verified)

- `supplier_feed_archive.py` removed; no `SUPPLIER_FEED_ARCHIVE_*` config.
- `importer_service` calls `_cleanup_supplier_temp_files` only.
- `test_cleanup_without_archive` + `test_cleanup_removes_job_feed` pass.
- Docs: no persistent YML/XML archive instructions (only `SUPPLIER_PURCHASE_COST.md`).

---

## 5. Integration tests (Stage 7.3)

### Environment

```bash
# Applied ONLY on gadgeto_test (not gadgeto dev DB):
DATABASE_URL="postgresql+asyncpg://gadgeto_test:gadgeto_test@localhost:5432/gadgeto_test" \
  alembic -c migrations/alembic.ini upgrade head
# → 097 → 098_supplier_purchase_cost_usd
```

### Command & results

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

**Result: 16 passed, 0 skipped, 0 failed** (1 warning: postgres admin user password for auto-create DB — irrelevant when `gadgeto_test` exists).

### Persist tests now cover

| Scenario | Test |
|----------|------|
| USD + UAH + rate direction | `test_supplier_purchase_cost.py` |
| DB write + history row | `test_persist_purchase_cost_and_history` |
| Duplicate import → no extra history | same |
| FX rate change → `fx_rate` history | `test_fx_rate_change_writes_history_row` |
| Two suppliers, one product | `test_two_suppliers_same_product_independent_purchase` |
| Royal Toys parse → draft | `test_royaltoys_parse_attaches_uah_purchase_draft` |
| `last_price` ≠ purchase USD | `test_persist_purchase_cost_and_history` (12500 vs 10 USD) |
| Temp feed cleanup | `test_cleanup_removes_job_feed` |

Tests use `db_connection` fixture (rollback teardown) — no commits to test DB.

---

## 6. Bugs fixed during 7.3

| Issue | Fix |
|-------|-----|
| Persist tests skipped without migration 098 | `alembic upgrade head` on `gadgeto_test` |
| Tests used `gadgeto` fallback / wrong INSERT columns | `TEST_DATABASE_URL=gadgeto_test`, `_insert_test_product()` helper |
| Ambiguous `confirmed` status | Docs + code comment |

No changes to migration SQL or retail pricing logic in this pass.

---

## 7. Files changed in Stage 7.3

| File | Change |
|------|--------|
| `backend/tests/test_supplier_purchase_cost_persist.py` | Integration tests, `db_connection`, migration gate, new cases |
| `backend/app/imports/supplier_purchase_cost.py` | Status semantics comment |
| `docs/SUPPLIER_PURCHASE_COST.md` | Status semantics section |
| `docs/stage7_3_review.md` | This report |

(Stage 7.2 files unchanged in 7.3 except above.)

---

## 8. Remaining limitations

| Limitation | Notes |
|------------|-------|
| No full `run_full_import` E2E in CI | Covered by unit + persist + parser tests |
| Import job **overall** status vs single SKU failure | Per-product errors use existing savepoint/isolation; job may still `SUCCEEDED` with `failed_count` — pre-existing orchestrator behavior |
| Historical COGS | No backfill; old imports have NULL purchase columns until re-import |
| `confirmed` label | Kept for backward compatibility; semantics documented — consider rename in future API if needed |
| Staging/prod migration | Must run 098 explicitly; dev `gadgeto` DB not upgraded in this task |
| Production storage | Not exercised; only `gadgeto_test` |

---

## 9. Safe deployment plan (requires approval)

1. **Staging:** backup DB → `alembic upgrade head` → confirm `alembic_version = 098_*`.
2. Verify `SELECT value FROM settings WHERE key = 'import_usd_rate'`.
3. One controlled IT-Link + Royal Toys import; SQL spot-check:

   ```sql
   SELECT supplier_sku, last_price, purchase_cost_usd, source_purchase_amount,
          purchase_usd_rate, purchase_cost_status
   FROM supplier_products WHERE last_import_job_id = <job_id> LIMIT 20;
   ```

4. Confirm temp files removed under `/data/feeds` (no new archive dirs).
5. **Production:** repeat after staging sign-off; no backfill without separate plan.

---

## 10. Post-rollout COGS fill (Royal Toys / IT-Link)

After approved deploy + **new** imports:

- Economics / Google Shopping use `purchase_cost_usd` + history (no XML).
- SKUs with `unconfirmed` → manual review (rate, feed price).
- Do **not** populate `products.purchase_cost` automatically from last supplier.

---

**Verified by:** local pytest on `gadgeto_test` with migration 098.  
**Not verified:** production hosts, Coolify volumes, live supplier imports.
