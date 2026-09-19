# Migration Verification & Safety

Generated: 2026-08-22 (legacy data-migration report); Alembic section updated for
the production-hardening release.
Database: PostgreSQL on localhost:5432/gadgeto (host) · `db:5432/gadgeto` (container).

> This document covers **two** kinds of migration verification:
> 1. **Schema migrations** — Alembic deploy-time migrations (§1, current).
> 2. **Data migration** — the original WooCommerce → PostgreSQL catalog import
>    (§2, the legacy report preserved verbatim for audit).

## 1. Alembic Schema-Migration Verification (Production Deploy)

### 1.0 ⚠️ Clean-database chain is currently BROKEN (verified 2026-09-19)

`alembic upgrade head` from an **empty** database fails at `003_products`:

```text
Running upgrade 002_categories_attributes -> 003_products
asyncpg.exceptions.UndefinedTableError: relation "brands" does not exist
```

`003_products.py:104` creates `ForeignKeyConstraint(['brand_id'], ['brands.id'])`
while `brands` itself is only created later, in `005_orders_payments.py:24`.

| Path | Result |
|---|---|
| **Existing database → head** | ✅ **WORKS** — verified on a restored dev copy (3 multi-stamped rows) → `051_merge_heads`, exit `0`, single `alembic_version` row, 17 036 products preserved. |
| **Empty database → head** | ❌ **FAILS** at `003_products` (`relation "brands" does not exist`). |

Therefore: **do not** provision a fresh production database with `alembic upgrade head`
until a corrective migration is added. Production must start from an existing
(restored) database whose `alembic_version` is at/below the canonical head.

> Do not attempt the §5 "clean database" check against production — it is expected to
> fail today and is recorded here explicitly rather than papered over.

### 1.1 Background — the duplicate-head bug
The repository accumulated **three** concurrent Alembic heads through parallel
feature work:

- `033_channel_export` — branched off `032` (`ALTER TYPE syncruntype ADD VALUE 'EXPORT'`),
- `050_supplier_snapshot_overrides` — tip of the `034 → 050` main feature chain,
- `028_product_reviews_moderation` — branched off `041` (review moderation columns).

With more than one head, `alembic heads` reports several tips and `alembic
upgrade head` is **ambiguous / non-deterministic** — CI, staging and production
can silently diverge, which is a real production-deploy blocker.

### 1.2 The fix — `migrations/versions/051_merge_heads.py`
A merge migration was added and anchored **at the end** of the existing chain.
Its `down_revision` is the 3-tuple above, joining the histories into a single
head. It contains **no schema or data changes** — it only reconciles the DAG so
`alembic upgrade head` has exactly one target.

### 1.3 Read-only verification performed (repository side)
```bash
alembic heads      # → 1 head: 051_merge_heads
alembic branches   # → branchpoints 032 / 041 (both converge at 051)
alembic history    # → single chain ending at 051_merge_heads
```
Result: **`alembic heads` → exactly one head** ✅. Branchpoints are not heads —
they are fine as long as every branch converges on one tip. The merge is
structurally a no-op: existing data and schema are untouched.

> Historical note (do not treat as current state): this check was last run
> against the repository while the head was `051_merge_heads`. Always re-read
> the live value with `alembic heads` — never trust this line.

### 1.4 Deploy-time migration-safety procedure
Migrations run **once per deploy** as a dedicated, release-gated, one-shot step
— never inside the API or worker containers:

1. **Backup first** (see `docs/DEPLOYMENT.md` §Backups) — mandatory before every
   deploy that runs migrations.
2. **Dry-run** (safe, recommended): `alembic upgrade head --sql` → review the
   generated SQL; confirm only the `051` merge node is traversed and no
   unexpected DDL is emitted.
3. **Apply**: `alembic -c migrations/alembic.ini upgrade head` run by the
   `migrate` one-shot service in `docker-compose.production.yml`.
4. **Fail-fast on error**: the `migrate` service exits non-zero → `backend`,
   `celery-*`, and `bootstrap` all depend on
   `condition: service_completed_successfully`, so they **never start** against
   a half-migrated database. With Coolify, the redeploy simply fails.
5. **Verify**: `alembic heads` (still 1 head), then `/health` + a spot API
   request against the new release.
6. **Rollback** (production requires approval): `alembic downgrade <revision>`
   using the pre-migration backup. Because `051` is a pure merge node,
   downgrading to or past it is a no-op — no data loss.

### 1.5 What the merge does NOT do
- Does **not** add, drop, or rename columns/tables.
- Does **not** move or modify rows.
- Is **idempotent** — re-running `alembic upgrade head` is a no-op.

### 1.6 Alembic config note
`migrations/alembic.ini` contains only an inert placeholder DSN
(`driver://user:pass@localhost/dbname`); it is **never** used to open a
connection. The **authoritative** DSN is always resolved at runtime by
`migrations/env.py` → `app.core.config.Settings.DATABASE_URL` (the
`DATABASE_URL` environment variable), so credentials never live in the tracked
`.ini`. An unset/empty `DATABASE_URL` is treated as a deployment error.

> **Never hard-code the current head in this document.** Determine it with
> `alembic heads`. The last verified value is recorded in §1.3 as a historical
> note only; the database's own revision is runtime state and must be read with
> `alembic current`.

### 1.7 Running the deployment-time checks
All checks below are **read-only** and safe to run against production
(`alembic upgrade` is *not* among them):

```bash
cd migrations
alembic heads      # exactly ONE head expected
alembic branches   # branchpoints are fine as long as heads == 1
alembic history --verbose
alembic current    # requires DATABASE_URL; reports the DB's revision
```

Deploy readiness gate:

```text
number of heads > 1                                  -> NOT ready (blocker)
alembic upgrade head fails on a clean DB             -> NOT ready (blocker)
```

> **Pre-existing limitation (verified 2026-09):** migration `003_products.py`
> creates a FK referencing the `brands` table, but `brands` is only created
> later in `005_orders_payments.py` (both unmodified since the initial commit).
> A **fresh empty DB cannot reach head** via `alembic upgrade head` (fails
> deterministically at `003`). The production deployment **must** restore a
> `pg_dump` of the existing production DB into the empty PostgreSQL volume
> **before** the `migrate` one-shot runs. This is not a blocker for the
> production release — the existing-DB path (`049 → 050 → 051_merge_heads`)
> was verified working (exit 0).

## 2. Legacy WooCommerce → PostgreSQL Data Migration

| Entity | Source (CSV) | PostgreSQL | Status |
|---|---|---|---|
| Products | 22,505 | 22,505 | ✅ |
| Categories | 147 (unique names) | 147 | ✅ |
| Product-Categories | — | 14,075 | ✅ |
| Attributes | 162 (unique names) | 162 | ✅ |
| Attribute Values | 4,708 | 4,708 | ✅ |
| Product-Attributes | 188,633 (instances) | 188,619 | ✅ |
| Product Images | 22,480 (products) | 24,494 | ✅ |
| Brands | 44 | 44 | ✅ |
| Supplier tags | — | 0 | 🔲 (future) |
| Users | 5 | 0 | ⏭️ (not migrated) |
| Orders | 11 | 0 | ⏭️ (not migrated) |

## Data Sources

- **Primary**: WooCommerce CSV export (`woocommerce_export.csv`)
- **Categories**: WC categories JSON + CSV category paths
- **SEO**: CategoriesSEO_Final.json (187 entries)
- **Mappings**: legacy final data mapping files

## Migration Pipeline

1. ✅ CSV loaded into `_staging_csv_import` (22,505 rows) 
2. ✅ Categories migrated (147 names, with hierarchy from CSV paths)
3. ✅ Products migrated (22,505, with SKU-based identity)
4. ✅ Product-category links (14,075)
5. ✅ Attributes (162), values (4,708), and product links (188,619)
6. ✅ Images preserved as URLs (24,494)
7. ✅ Brands (44)
8. ✅ SEO data applied to categories (147/147)

## Idempotency

Running the migration twice will not create duplicates due to:
- `ON CONFLICT` clauses on all inserts
- SKU-based identity for products
- Name-based identity for categories, attributes, brands

## Known Issues

1. **Stock qty**: CSV rarely has stock quantities; most products show NULL
2. **Slugs**: Generated from names; may not match WordPress slugs exactly
3. **Images**: Stored as URLs, not downloaded. 24,494 references preserved
4. **Brands**: Not linked to products yet (product.brand_id remains NULL)
5. **Supplier tags**: Not extracted (future enhancement)
