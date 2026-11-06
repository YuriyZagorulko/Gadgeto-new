---
name: supplier-import
description: Supplier feed import system: ingestion, mapping, and import lifecycle.
---
# Supplier Import Skill

## Overview

The import system ingests product data from supplier feeds, maps it to the
internal catalog, and upserts products. Imports run as background Celery jobs,
never in HTTP requests.

## Supported Suppliers

Fixed system suppliers are registered in `backend/app/imports/registry.py` and
seeded via idempotent migrations (`suppliers` table). The admin UI lists rows
from the database — not a user-created supplier list.

| Supplier | Code | Feed Format | Download Method |
|----------|------|-------------|-----------------|
| IT-Link  | `itlink` | XML (YML) | OAuth2 via headless Playwright |
| DC-Link  | `dclink` | JSON | REST API with MD5 auth |
| BRAIN    | `brain` | JSON | REST API |
| ERC      | `erc` | JSON | REST API |
| YUGCONTRACT | `yugcontract` | JSON | REST API (+ content pass) |
| Royal Toys | `royaltoys` | XML (YML) | Browser login + export (Playwright), HTTP download |

Do not:

- create arbitrary suppliers;
- add supplier CRUD;
- add "Create supplier" / "Delete supplier";
- create test suppliers.

Adding a new supplier is an explicit architecture/code/database change (registry
+ importer + seed migration).

### Royal Toys (`royaltoys`, `supplier_id=6`)

- **Credentials:** `ROYALTOYS_LOGIN`, `ROYALTOYS_PASSWORD`, optional `ROYALTOYS_HEADLESS`.
- **Migration:** `073_royaltoys_supplier` — seeds disabled row; apply on staging before use.
- **Pipeline:** `RoyalToysImporter` → `ITLinkImporter.parse_offers` with `SUPPLIER_CODE=royaltoys`; one download per job (`sync_dictionaries` cache + `run()`).
- **Pricing:** uses `pricing_service.calculate_price(..., supplier_code='royaltoys')`. No `royaltoys` rows are seeded in `markup_rules` — global `*` tiered rules apply until Admin adds supplier-specific rules. **Verify markup before enabling on staging/production.**
- **Remote export:** local temp XML is deleted after import; **remote delete on royaltoys.com.ua is not implemented** (no confirmed API).
- **Lock:** `{SUPPLIER_FEEDS_DIR}/royaltoys/import.lock` (`fcntl`) — one browser export at a time.

## Import Pipeline

> **Supplier entity identity is `(supplier_id, external_id)` whenever the API
> provides an external ID — the name is never a substitute for it.** The name
> fallback applies only to rows without an external ID, and duplicate source
> names must stay independent entities with independent mappings. Full rule:
> `docs/DATA_MAPPING.md` §2.1 and the `mapping-domain` skill. Regression
> contract: `backend/tests/test_supplier_identity_id_first.py`.

```
POST /admin/imports → ImportJob (PostgreSQL) → Celery task (Redis)
  → download supplier feed (credentials via env)
  → sync supplier dictionary by (supplier_id, external_id)
  → parse & normalize into internal DTOs
  → apply DB mappings (category / attribute / values) — external-ID first
  → validate (fail-fast; per-row errors recorded)
  → upsert products by UNIQUE (supplier_id, supplier_sku)
  → update price / stock / brand / images (idempotent)
  → statistics: created / updated / skipped / failed / errors
  → import_logs rows for the admin UI
```

### Key source files

| File | Purpose |
|------|---------|
| `backend/app/imports/tasks.py` | Celery task definitions |
| `backend/app/imports/importer_service.py` | Main import orchestration |
| `backend/app/imports/import_runner.py` | Per-supplier import runner |
| `backend/app/imports/import_stats.py` | Import statistics tracking |
| `backend/app/imports/itlink.py` | IT-Link parser and normalization |
| `backend/app/imports/royaltoys_importer.py` | Royal Toys (browser export + IT-Link YML parser) |
| `backend/app/suppliers/royaltoys/` | Royal Toys Playwright export, download, lock |
| `backend/app/imports/dclink.py` | DC-Link parser and normalization |
| `backend/app/imports/supplier_dict_sync.py` | Supplier dictionary upsert (ID-first identity) |
| `backend/app/imports/mapping_resolver.py` | Resolve supplier → internal mappings |
| `backend/app/imports/attribute_processor.py` | Attribute processing logic |
| `backend/app/imports/pricing_service.py` | Price calculation and markup |
| `backend/app/imports/job_health.py` | Import job health monitoring |
| `backend/app/imports/image_helper.py` | Image download and management |
| `backend/app/imports/base.py` | Base import classes |
| `backend/app/imports/registry.py` | Supplier registry |

## Import Job State

Each import is tracked via an `ImportJob` row with:

- `status` — queued, running, succeeded, failed, aborted
- `current_stage` — download, parse, map, validate, upsert
- `progress_json` — detailed progress counters
- `stats_json` — created/updated/skipped/failed counts
- `error_details_json` — per-row and system errors
- `created_at`, `started_at`, `finished_at`

## ATTRIBUTE CONTENT SYNCHRONIZATION INVARIANT

For every **successful authoritative** supplier content/full import:

1. Existing and new products use the same content resolution path.
2. Current supplier content is **authoritative** for supplier-owned content
   attributes.
3. Current supplier attributes are resolved using **current** mappings on every
   content/full import.
4. Newly created attribute mappings take effect on the next content/full import.
5. Newly created value mappings take effect on the next content/full import.
6. Removed/deactivated mappings must stop producing the old `product_attribute`.
7. Supplier attributes no longer present in the current content payload must not
   leave stale `product_attributes`.
8. Unmapped attributes/values must not leave their previous mapped result behind.
9. Empty but successfully retrieved authoritative content must clear obsolete
   supplier-owned content attributes.
10. Import/API failures must **NOT** clear existing content attributes.
11. Price/stock-only imports must **NOT** clear content attributes.
12. Repeated identical content imports must be idempotent.
13. Category-scoped mappings must use the product's **current** category.
14. Supplier ownership must always be resolved through
    `supplier_attributes.supplier_id`, not by external ID alone.

This is **not** an accumulating model. After a successful content/full import,
supplier-owned `product_attributes` must equal the current supplier content —
no stale attributes carried over from previous imports.

### Authoritative empty content vs failed retrieval

| Situation | Effect |
|---|---|
| Payload retrieved, structurally valid, resolves to nothing | **clear** the supplier-owned scope |
| Payload retrieved but malformed (no `params` / no `groups`) | **touch nothing** |
| Per-category API failure | counted in `category_failures`, skipped, **touch nothing** |
| Job-level failure | `ROLLBACK`, **touch nothing** |

`ResolvedContent.authoritative` / `ResolvedWare.authoritative` carry this flag.

### Delete scope — where it comes from

`product_attributes` has **no provenance/source column**. Ownership is recovered
by walking back through the mapping chain:

```
product_attributes.attribute_id
  -> attribute_mappings.attribute_id
  -> attribute_mappings.supplier_attribute_id
  -> supplier_attributes.supplier_id   == THIS supplier
```

`supplier_attributes.external_id` is unique only *within* one supplier
(partial unique index `uq_supplier_attributes_scope_external_id`), so two
suppliers may publish the same external id. **Never scope by external id alone.**

Use `load_supplier_owned_attribute_scope(cur, supplier_id, exclude_...)`
(`backend/app/imports/mapping_resolver.py`). It includes **deactivated**
mappings on purpose (a deactivated row still carries its target, which is how
"mapping removed" retires the old row) and excludes the internal attributes
owned by that supplier's **price feed**.

### Rules

1. **Never** `DELETE FROM product_attributes WHERE product_id = ...`. Every
   delete must be `... WHERE product_id = %s AND attribute_id = ANY(%s)`.
2. A content pass deletes its whole supplier-owned scope and re-inserts what
   resolves now. The scope is **not** derived from the rows currently stored and
   **not** from what happened to resolve this pass — both are wrong, both leak.
3. The price pass scopes to the attributes it resolved. It is not an
   authoritative source for content and must never clear content attributes.
4. No `if is_new / if created / if not already_processed` gate around
   attribute or content materialization.
5. Category-scoped mappings resolve against the product's current category.
6. An **empty** scope deletes nothing.
7. Manual attributes (owned by no supplier) are in no supplier scope and can
   never be deleted by a content sync.

### Transaction safety

Both content passes run in ONE real transaction (`conn.autocommit = False`,
`commit()` on success, `rollback()` + re-raise on error), so a failure leaves
the previous state untouched. No new transaction abstraction was introduced.

### Price/stock vs content/full

| Pass | May update | Content attributes |
|---|---|---|
| price/stock-only refresh | price, stock, availability | **must not clear** |
| content/full import | everything above + attributes | **authoritative sync** |

### Known structural gaps (report, do not paper over)

- **Physically deleted mapping rows.** If an admin *deletes* an
  `attribute_mappings` row (rather than deactivating it), the internal attribute
  it targeted leaves the recoverable scope and its previously materialized
  `product_attributes` row can survive. Deactivating keeps the row in scope.
- **No provenance column.** Two passes writing the same internal attribute for
  the same product cannot be distinguished after the fact. YUG content and YUG
  price overlap on 5 internal attributes (354, 540, 642, 643, 650); they are
  excluded from the content scope, but the price pass may still rewrite them.
- **Single-feed suppliers** (DC-Link, IT-Link, BRAIN) publish attributes in the
  price feed only. Their price pass scopes to what it resolved, so a price
  attribute that stops being published is not retired. There is no separate
  authoritative content pass for them.

### Availability synchronization invariant

This is an architectural invariant for every current and future Gadgeto
supplier, regardless of API, XML, CSV, XLSX or any other source. It is not a
per-supplier option.

A **successful import that is confirmed complete** is the authoritative source
of that supplier's availability.

- The product is in the price list and the supplier reports it available → `in_stock`.
- The product is in the price list and the supplier reports it unavailable → `out_of_stock`.
- The product was available and is absent from the new confirmed-complete price list → `out_of_stock`.
- The product stays absent on later complete imports → remains `out_of_stock`.
- The product appears again → availability follows the supplier's current data.

> previously available products of supplier S **MINUS** products present in the
> confirmed-complete current feed **=** products that must be OUT_OF_STOCK

A price list that was downloaded and processed to the end is the source of
truth, whatever its size. Do not compare it with a previous import, the
published catalog, or a fill ratio. There is no `MINIMUM_FEED_RATIO` and no
`SUPPLIER_FEED_RATIOS`.

`feed_complete` is true only when the download finished, every API page and
every file part was processed, and persistence of the feed did not fail.
A skipped page or category is an error: the job is `FAILED` and absence sync
does not run.

After a confirmed-complete import, every product of supplier `S` whose
`supplier_sku` is not in that feed is set to the canonical out-of-stock state:

| field | value |
|---|---|
| `stock_qty` | `0` |
| `stock_status` | `'out_of_stock'` |
| `is_active` | `TRUE` |
| `is_visible` | `TRUE` |
| `status` | `'PUBLISHED'` |

The matching `supplier_products` row of **this** supplier is updated in a
separate statement: `is_removed_from_feed = TRUE`, `updated_at = NOW()`.
`last_seen_at` stays the last time the SKU was present. The product row is
never deleted. Other suppliers' rows are not written.

**The previous state does not matter.** `PUBLISHED`, `HIDDEN`, inactive or
invisible all converge to the same canonical state. A missing product is never
hidden and never deleted — it stays in the catalog as "Немає в наявності".

`stock_qty = 0` is not a universal signal that the supplier has no stock.
DC-Link availability is a boolean star on warehouse 67; `products.stock_qty`
stays 0 even while `stock_status` is `in_stock`. Each importer maps its own
source fields onto `NormalizedProduct.in_stock`. The absence UPDATE writes
`stock_qty = 0` only because the SKU is no longer in a complete feed.

### Mandatory rules for every supplier import

1. Do not ship a supplier importer that cannot account for products missing from a complete price list.
2. Every confirmed-complete import must synchronize availability through `ImportRunner.finalize`.
3. Products of that supplier that were available and are absent from the new price list become `out_of_stock`.
4. A failed or unfinished import must not mass-clear availability. An unfinished price list is `FAILED`, not a success.
5. Changes to this path must be checked in `finalize()`. Do not add a size threshold.
6. Add regression tests for the shared runner and for the supplier adapter.
7. A new supplier is not done until it obeys this invariant.
8. A change to the shared import mechanism must be checked against every registered supplier (`itlink`, `dclink`, `brain`, `erc`, `yugcontract`, `royaltoys`).

### Several suppliers and manual data

A live offer from another supplier (`supplier_products` of a different
`supplier_id`, `is_removed_from_feed` not true, `last_stock > 0`) keeps the
product card in stock. The absent supplier's own offer is still marked
`is_removed_from_feed = true`.

Manual content flags are not columns of the absence UPDATE. A product that
does not belong to this supplier is not updated. There is no separate manual
stock column; do not invent one to bypass this rule.

### The absence set must come from the FEED, not from our writes

The set of SKUs treated as "present" is `ImportRunner.seen_feed_skus`, recorded
in `importer_service` **before** persistence for every product the importer
yields. It deliberately includes products that are later *skipped* (e.g. empty
name) or *fail to persist*: the supplier still publishes them, so they must not
be mistaken for delisted ones. Using the set of rows we actually wrote
(`new_skus`) would produce false positives and wrongly out-of-stock live
products.

### Scope

Keyed on `supplier_id + supplier_sku` — never on the SKU alone. One supplier's
feed never affects another supplier's products.

### Failure safety — never mass-out-of-stock on a bad feed

Absence is authoritative **only** for a complete, successful feed.
`ImportRunner.finalize(feed_complete=...)` refuses to act when:

- `feed_complete` is False (cancellation, per-product persist failures, or
  rows the importer itself failed to read);
- the adapter did not finish the price list — that raises, and the job is
  `FAILED`, before `finalize()` runs.

API errors, timeouts, auth failures and parse errors propagate out of
`importer.run()` and abort the job **before** `finalize()` is reached. So none
of the following can ever zero out the catalogue: HTTP/API failure,
authentication failure, timeout, malformed response, parser failure, pagination
failure, cancellation, or an importer exception. A price list that did finish,
including one that is empty or much smaller than the previous one, does update
absence.

Stock, supplier offers and `is_removed_from_feed` written while products are
processed share one catalog transaction with the absence update. That
transaction commits only after the price list is fully processed. A failure
rolls it back, so a `FAILED` import does not leave a partial stock change.
Job status and import logs use a separate connection and are not part of
that rollback. Do not commit each product batch on its own.

### Relist

No manual step. A SKU that reappears in a later complete feed is excluded from
the availability UPDATE and is re-published + re-stocked by `_update_product`
(`is_active=TRUE`, `is_visible=TRUE`, `status='PUBLISHED'`, live
`stock_qty`/`stock_status`). The next content pass then refreshes its
characteristics.

### Availability vs content — never conflate them

| Concern | Owner | Effect |
|---|---|---|
| Availability (in stock / out of stock) | `ImportRunner.finalize` | stock + canonical status only |
| Content characteristics | `write_product_content` (content passes) | `product_attributes` only |

A product disappearing from the feed must **not** delete its
`product_attributes`; a content-import failure, a missing characteristic or a
failed API request must **not** make a product out of stock.

### Product data preservation

The product row's price, categories, images, attributes, SKU and URL stay as
they were. Manual content flags are not written. `supplier_products` changes
only `is_removed_from_feed` and `updated_at` for the supplier whose feed just
completed. A content pass uses `mark_removed_products=False` and must not
clear availability.

### Checklist

- [ ] Existing products are reprocessed during content/full import.
- [ ] Attribute mappings created after first import are picked up.
- [ ] Value mappings created after first import are picked up.
- [ ] Removed/deactivated mappings stop producing the old `product_attribute`.
- [ ] Supplier attributes absent from the payload leave no stale row.
- [ ] Authoritative empty content clears the supplier-owned scope.
- [ ] Import/API failures do NOT clear content attributes.
- [ ] Price/stock-only refresh does NOT clear content attributes.
- [ ] Category-scoped mappings use the current product category.
- [ ] Repeated imports are idempotent.
- [ ] New and existing products use the same content resolution path.
- [ ] Supplier scope resolves through `supplier_id`, never external ID alone.
- [ ] Regression tests cover existing-product enrichment.
- [ ] A confirmed-complete import marks this supplier's absent SKUs `out_of_stock`.
- [ ] A failed, partial or untrusted import does not mass-clear availability.
- [ ] `finalize()` was checked. A successful import clears absences with no size threshold.
- [ ] The new or changed supplier has an absence regression test.
- [ ] Shared import changes were checked against every registered supplier.

Regression contract: `backend/tests/test_content_reprocessing_invariant.py`
(37 tests, incl. three that drive the real `import_content` orchestrator).

## Debugging Workflow

1. Inspect import job state (check DB or admin UI for status/stats/errors).
2. Check `import_logs` for detailed per-item messages.
3. Inspect `supplier_products` for specific supplier SKU data.
4. Use dry-run mode when available (preview without persisting).
5. Parse and validate supplier feed locally.
6. Do NOT restart a full import as the first debugging step.

A failed diagnostic command does **not** mean the import itself failed.

## Testing

Regression tests are in `backend/tests/`:

```bash
cd backend
pytest tests/test_import_stats.py
pytest tests/test_itlink_regression.py
pytest tests/test_import_runner_finalize.py
pytest tests/test_supplier_feed_completeness.py
```

Key test areas:

- Import statistics accuracy (created/updated/skipped/failed)
- Unmapped attribute handling
- Unmapped category handling
- Image deduplication
- Image suppression
- DC-Link image fixes