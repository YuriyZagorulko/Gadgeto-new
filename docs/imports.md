# Import System

For the comprehensive audit report, see `docs/IMPORT_SYSTEM.md`.

## Overview

The import system ingests product data from supplier feeds, maps it to the
internal catalog, and upserts products. Imports run as background Celery jobs,
never in HTTP requests.

## Supported Suppliers

| Supplier | Code | Feed Format | Download Method | SKU Prefix | Markup (import) |
|----------|------|-------------|-----------------|------------|-----------------|
| IT-Link  | `itlink` | XML (YML) | OAuth2 via headless Playwright | `ITL-` | `pricing_service` + `markup_rules` (`supplier_code=itlink`, then global `*`) |
| DC-Link  | `dclink` | JSON | REST API with MD5 auth | `DCL-` | `pricing_service` + tiered `markup_rules` |
| Royal Toys | `royaltoys` | XML (YML) | Browser UI login + export (Playwright) | `RTOY-` | **Same engine as other suppliers** — `supplier_code=royaltoys`; **no dedicated rules seeded** → global `*` tiered rules apply until Admin pricing rules are added |

Other fixed system suppliers (BRAIN, ERC, YUGCONTRACT) use their own importers; see `backend/app/imports/registry.py`.

### Royal Toys — environment & staging checklist

| Variable | Purpose |
|----------|---------|
| `ROYALTOYS_LOGIN` | Email for https://royaltoys.com.ua/ua/auth/email/ (UA locale; avoids language modal) |
| `ROYALTOYS_PASSWORD` | Account password (never commit) |
| `ROYALTOYS_HEADLESS` | Playwright Chromium headless (default `true`) |
| `SUPPLIER_FEEDS_DIR` | Temp feed directory (default `/data/feeds`) |

**Infrastructure:** backend image must include Playwright Chromium (same as IT-Link).

**Database:** migration `073_royaltoys_supplier` seeds `suppliers.id=6`, `code=royaltoys`, **`enabled=FALSE`**. Apply on staging before first import; do not enable in production until pricing and mapping are signed off.

**Safe first run on staging:**

1. Apply migration `073` on staging only.
2. Set credentials in staging env (not in git).
3. Map Royal Toys categories (`supplier_id=6`) in Admin → Mapping.
4. **Decide markup:** add `markup_rules` rows for `supplier_code='royaltoys'` in Admin pricing **or** accept global `*` tiered rules (see `pricing_service.find_markup_multiplier`). Do **not** assume IT-Link’s documented 1.3× applies to Royal Toys automatically.
5. Enable `Royal Toys` in Admin → Automation (staging only).
6. Run one controlled full import; inspect `import_jobs`, `import_logs`, sample SKUs `RTOY-*`.

**Remote export cleanup:** the supplier site may retain generated XML exports. This integration **does not** delete remote exports. Local temp files `royaltoys_{job_id}.xml` / `itlink_*.yml` are **deleted after import** once products and supplier snapshots are persisted (feeds are not kept on disk permanently).

**Supplier purchase cost (IT-Link + Royal Toys):** YML ``<price>`` (UAH) is stored per `supplier_products` row as normalized **USD** plus source amount/currency and the **import USD rate** snapshot (`settings.import_usd_rate`, UAH per 1 USD). Append-only history lives in `supplier_product_purchase_cost_history` (no duplicate rows when nothing changed). See `docs/SUPPLIER_PURCHASE_COST.md`. **`products.purchase_cost` is not auto-filled** from imports.

**Concurrency:** a process-wide `flock` on `{SUPPLIER_FEEDS_DIR}/royaltoys/import.lock` serialises browser export; scheduled + manual runs must not overlap.

## Pipeline

```
POST /admin/imports
  → ImportJob created (PostgreSQL)
  → Celery task picked up (Redis)
  → download feed
  → parse & normalize
  → apply DB mappings (category, attribute, values)
  → validate (fail-fast, per-row errors)
  → upsert products by UNIQUE(supplier_id, supplier_sku)
  → update price / stock / brand / images
  → record stats + logs
```

Royal Toys uses the shared orchestrator (`importer_service.run_full_import`):

1. `assign_job_feed_path(job_id)` → unique XML path.
2. `sync_dictionaries()` → download once, cache `_cached_xml_path`, sync `supplier_categories` (IT-Link YML logic, scoped to `supplier_code=royaltoys`).
3. `run()` → reuses cached XML (no second download).
4. Parse via `ITLinkImporter.parse_offers` with `SUPPLIER_CODE=royaltoys`.
5. `_cleanup_supplier_temp_files` after `run()` (feed bytes discarded; purchase cost already in DB).

## Key Source Files

| File | Purpose |
|------|---------|
| `backend/app/imports/tasks.py` | Celery task definitions |
| `backend/app/imports/importer_service.py` | Main import orchestration |
| `backend/app/imports/supplier_purchase_cost.py` | Feed purchase cost → USD + history helpers |
| `backend/app/imports/import_runner.py` | Per-supplier import runner |
| `backend/app/imports/import_stats.py` | Import statistics tracking |
| `backend/app/imports/itlink.py` | IT-Link parser (Royal Toys reuses YML parsing) |
| `backend/app/imports/royaltoys_importer.py` | Royal Toys browser download + IT-Link parser |
| `backend/app/suppliers/royaltoys/` | Playwright export, HTTP download, lock |
| `backend/app/imports/dclink.py` | DC-Link parser and normalization |
| `backend/app/imports/mapping_resolver.py` | Resolve supplier → internal mappings |
| `backend/app/imports/pricing_service.py` | Markup rules + kopeck rounding |
| `backend/app/imports/registry.py` | Fixed system supplier registry |
| `migrations/versions/073_royaltoys_supplier.py` | Seed supplier row (disabled) |

## Import Job Tracking

Each import is tracked via an `ImportJob` row with status, stage, progress,
statistics, and error details — all surfaced in the admin UI.

## Debugging

1. Inspect the import job state (status, stage, stats, errors).
2. Check `import_logs` for per-item messages.
3. Inspect `supplier_products` for specific SKU data.
4. Use dry-run / preview when available.
5. Do NOT restart a full import as the first debugging step.

## Related Documentation

- `docs/IMPORT_SYSTEM.md` — comprehensive supplier import audit report
- `docs/DATA_MAPPING.md` — mapping data audit and migration plan
- `docs/ARCHITECTURE.md` — system architecture with import pipeline diagram
- `.cursor/skills/supplier-import/SKILL.md` — import operational skill
