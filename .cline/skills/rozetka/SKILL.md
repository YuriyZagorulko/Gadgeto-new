# Rozetka Skill

## Overview

Rozetka is a sales channel (not a supplier). The project interfaces with Rozetka
through its seller API for taxonomy synchronization and product export/listing.

## Architecture

The Rozetka integration lives in:

- `backend/app/channels/rozetka/` — client, taxonomy, mapping, payload, validation
- `admin/src/app/export/rozetka/` — admin UI for mapping management
- `backend/tests/channels/` — tests for client, taxonomy, mapping, validation

Key modules:

| Module | Purpose |
|--------|---------|
| `client.py` | RozetkaAuthClient — OAuth2 authentication to Rozetka seller API |
| `taxonomy.py` | RozetkaTaxonomyService — fetch & cache categories, attributes, values |
| `taxonomy_run.py` | Orchestrated taxonomy refresh runs |
| `mapping_suggestions.py` | Auto-suggest internal ↔ Rozetka mappings |
| `payload.py` | Build product listing payloads for Rozetka |
| `rozetka_validation.py` | Validate product data against Rozetka requirements |
| `api.py` | FastAPI routes for Rozetka taxonomy and mapping |
| `mapping_resolver.py` (parent) | Shared mapping resolution across channels |

## Rozetka Mapping System

The Rozetka mapping system mirrors the internal mapping structure but maps
**internal entities → Rozetka external entities**:

### Category Mappings

Map internal product categories to Rozetka category IDs. Admin-editable via the
mapping UI at `/export/rozetka/mapping`.

### Attribute Mappings

Map internal attributes to Rozetka attributes (scoped to a Rozetka category).
Support search, sorting, pagination, create/edit/delete, enable/disable, and
unresolved mappings.

### Attribute Value Mappings

Map internal attribute values to Rozetka attribute values. Follow the same CRUD
and search semantics as attribute mappings.

### Exclusion

Not all internal entities need to map to Rozetka. Mappings can be toggled
active/inactive. Unresolved mappings remain visible for manual reconciliation.

## Mapping CRUD Behavior

- Deleting a mapping deletes **only the mapping rule**, never the underlying:
  category, attribute, attribute value, or Rozetka external entity.
- For imported/legacy mappings: preserve valid mappings, avoid duplicates,
  prefer idempotent upserts.
- Never overwrite valid mappings with empty values.
- Keep unresolved mappings visible and editable in the UI.

## Taxonomy

Rozetka taxonomy (categories, attributes, attribute values) is fetched from the
Rozetka seller API and cached locally. Taxonomy refresh runs are tracked and
viewable in the admin UI.

Key endpoints:

- `GET /export/channels/rozetka/taxonomy` — browse cached taxonomy
- `POST /export/channels/rozetka/taxonomy/refresh` — trigger refresh
- `GET /export/channels/rozetka/taxonomy/runs/<id>` — view run report
- `GET /export/channels/rozetka/mapping-coverage` — coverage stats
- `GET/POST/PUT/DELETE /export/channels/rozetka/mappings/<type>` — CRUD

## Product Export

Products are exported to Rozetka via the channel export system. The export
process validates products against Rozetka-specific requirements before sending.

### Common export availability criteria

Publication and availability are different decisions.  `products.stock_status`
is the only availability source.  Only `in_stock` may be sent as available.
Every other status, including an empty or unknown one, is absence.

A content-eligible out-of-stock product stays in the **Prom.ua** and
**Google Merchant Center** feeds with `available="false"` or
`g:availability=out of stock`.  Leaving the file is not a confirmed
delisting.  Prom `import_url` sends only the file URL.  Google's URL fetch
keeps the last accepted item until that fetch succeeds, and an item that
cannot be a valid offer (no image, no price, unpublished) cannot carry
`out of stock` inside the file.

A product must NOT be exported when:

- the product has no usable image.

Image usability comes from the shared helper
`backend/app/channels/image_eligibility.py`:

- a local `/media/...` image qualifies only when the file exists on disk;
- a correct HTTP(S) supplier-hosted image qualifies without an HTTP check;
- suppressed, blank and malformed image URLs never qualify.

Channel-specific mandatory criteria (Prom.ua eligibility predicate, Rozetka
validation rules, …) are applied **in addition** to these common criteria.

### Rozetka: marking a previously published product as absent

If a product was previously published on Rozetka but no longer meets **any**
mandatory sales or export criterion, it must be marked as **out of stock
(absent)** on Rozetka. Triggers include, but are not limited to:

- actually out of stock on Gadgeto;
- no usable images;
- missing mandatory data (title, price, category mapping, required attributes, …);
- any other failed publication validation check;
- exclusion from the export by a business rule.

Rules:

- all reasons converge on ONE desired-stock decision —
  `export_run._desired_stock_from_product(product, *, ready)`:
  `ready=False` → desired `stock_quantity = 0`; `ready=True` → the canonical
  `rozetka.payload.final_stock_quantity()` calculation;
- send it through the EXISTING reconciliation / stock-only queue
  (`_reconcile_stock_only` → `_enqueue_commercial` → `PUT /items/mass-update`
  stock-only item `{"item_rz_id": N, "stock_quantity": 0}` without a `price`
  field) — never build a separate independent mechanism per reason;
- diagnostics keep the concrete failure reason (`channel_validation_issues`);
- a product that was **never** published on Rozetka (no `channel_listings`
  `external_id` / `rz_item_id`) requires NO absence update.

### Supplier exclusion (intentional business rule)

Excluding a supplier from the export is a deliberate business rule:

- all products of an excluded supplier are considered absent from sale;
- the existing behavior that zeroes `products.stock_qty` in Gadgeto for
  excluded suppliers is INTENTIONAL and must not be misclassified as a bug;
- channel-specific rules and the existing publication-update mechanisms still
  apply on top of it.

### Safety & consistency

- Never change real Gadgeto stock because of an ordinary validation error or
  a missing photo — marketplace absence is expressed only through the
  stock-only update above (supplier exclusion is the separate, intentional
  exception described earlier).
- Never mass-zero products because of a DB error, an incomplete import, or a
  failed/incomplete export run (a crashed run must not flush pending updates).
- Re-runs must be idempotent: when the remote stock already equals the desired
  value, no request is sent.
- If a product must be delisted, no later stage of the SAME run may give it a
  positive stock back (one stock-only entry per listing per run; absence wins).
- Do not change pricing logic or other channels' availability rules without a
  separate explicit requirement.

### Rules for AI agents before changing export code

1. Read the relevant skill first (this one plus the automation-pipeline skill).
2. Inspect the existing implementation and ALL export paths before assuming
   anything.
3. Do NOT assume that dropping a product from a feed automatically delists an
   already-published marketplace listing.
4. Check feed generation, validation, reconciliation and update sending
   separately.
5. Add regression tests for any behavior change (e.g.
   `backend/tests/channels/test_rozetka_imageless_availability.py`).
6. Never run a production export/sync or modify the production DB without
   explicit permission.

## Known Implementation Details

- Rozetka auth uses OAuth2 with seller credentials (`ROZETKA_SELLER_LOGIN`,
  `ROZETKA_SELLER_PASSWORD`).
- Taxonomy data: categories, attributes (with required/optional flags), values.
- Mapping suggestions are based on name similarity between internal and Rozetka entities.
- The channel export run system (`export_run.py`) manages the full export lifecycle
  with status tracking and error reporting.

## Testing

Tests are in `backend/tests/channels/`:

- `test_rozetka_client.py` — auth client error handling
- `test_rozetka_taxonomy.py` — taxonomy service with HTTP mocking
- `test_rozetka_mapping.py` — mapping CRUD and resolution
- `test_validation.py` — Rozetka-specific validation
- `test_export_products_api.py` — product export API
- `test_export_taxonomy_api.py` — taxonomy export API
- `test_mapping_integrity.py` — mapping data integrity checks

Run with: `cd backend && pytest tests/channels/`
## Commission & Category-Mapping Quality

Rozetka commission resolution and category-mapping quality follow the general
algorithm in `.cline/skills/mapping-domain/SKILL.md`
("Marketplace Category Mapping Audit & Commission Fallback Policy"). This section
records only the **Rozetka-specific** values.

### Formula

```text
export_price = cost / (1 - commission)
```

Commission is Rozetka's share of the final price, so the seller keeps
`(1 - commission)`. Never multiply by `(1 + commission)`.

### Rozetka fallback commission — 25 %

When no rule resolves (no mapping, or no rule anywhere in the hierarchy), Rozetka
uses a **25 %** fallback with the same gross-up formula.

Derivation (from the ACTIVE import, not from Prom.ua):

| Evidence | Value |
| --- | --- |
| max commission, all rules | 35 % — only `Гарантійні сервіси та обслуговування` |
| next highest | 30 % — only `Піротехніка` |
| **max commission, physical goods** | **25 %** |
| p99 of all rules | 25 % |
| median (p50) | 10 % |

25 % is genuinely observed for real products (phone/tablet cases, headphones,
watches, carpets, footwear, clothing, backpacks, travel bags, БАДи, wearables).

- **Re-derive this value whenever a new `rozetka_pricing_imports` is activated.**
- **Do not share the constant with Prom.ua.** Prom's 25 % is a business decision;
  Rozetka's is a data-derived ceiling. Equal numbers, independent sources.
- The fallback is a **pricing policy, not a mapping**. A product without an
  `external_category_id` still fails validation and must not be exported.

### Resolver path

```text
exact category -> parent -> grandparent -> ... -> root -> None
```

Parent links come from `channel_external_categories.parent_external_id`
(`channel_id = 1`). `_resolve_exact` matches brand (`NULL` matches any) then price
band; **bounds are UAH while `base_price` is kopecks** — converted once inside
`_resolve_exact` (regression: product 117245 was pushed into the 3 % tier).
Specificity order: brand+price > brand > price > category-only.

### Active import

Verify before any commission work:

```sql
SELECT id, original_filename, is_active, rules_imported, categories_found, created_at
  FROM rozetka_pricing_imports ORDER BY id;
```

Rules must always be read from the `is_active = true` import only.

### Known quality issues (local audit, read-only, NOT fixed)

| Issue | Scale |
| --- | --- |
| mappings pointing at IDs absent from `channel_external_categories` | 127 categories / 9 078 products |
| accepted mappings with **no** resolvable commission rule | 135 categories / 8 947 products |
| `80119 «Резервне копіювання»` used as a catch-all for 11 unrelated categories | 774 products |
| `80066 «Ігри»` inherited as a parent by 3 hand-tool categories @17 % | 787 products |
| semantic-neighbour mappings (`899 → Йогуртниці`, `907 → Бутербродниці`, `812 → Вентилятори`, `814 → Блоки живлення`) | ~870 products |

The dominant risk: those 8 947 products export at `price_markup_value`
(default **0 %**), so the entire Rozetka commission comes out of margin. Fixing
that requires the 25 % fallback in `calculate_rozetka_export_price`, which needs
explicit approval — it is not done.

Audit artefacts (temporary, not repository files):
`/tmp/rozetka_mapping_full_reaudit.csv`, `/tmp/rozetka_mapping_patch_plan.csv`,
`/tmp/rozetka_commission_fallback_analysis.md`.
