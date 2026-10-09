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
