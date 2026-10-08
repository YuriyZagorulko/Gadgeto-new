---
name: gadgeto-seo
description: Gadgeto SEO architecture and rules. Read before any SEO-related changes.
---
# Gadgeto SEO Architecture & Rules

**Read this before changing anything SEO-related in Gadgeto.**

It documents the SEO architecture **as it exists now** and the rules that keep
already-fixed bugs from coming back. It is not a tutorial and not a history of
how the code got here.

---

# DO NOT BREAK THESE RULES

1. **Never regenerate existing product slugs during import.**
2. **Never create supplier-specific or endpoint-specific SEO generators.**
3. **Never restore the retired WooCommerce-era title template**
   (`"{name} — купити в Україні | Gadgeto"`).
4. **Never overwrite a manually protected SEO field** (`*_manual = true`).
5. **Never use SKU as GTIN/MPN.**
6. **Never fabricate structured-data identifiers, reviews or ratings.**
7. **Never use the stale `categories.product_count` column for public SEO decisions.**
8. **Never automatically noindex empty categories without an explicit policy change.**
9. **Never blindly truncate specification-heavy product names.**
10. **Never create a second URL alias / redirect mechanism.**
11. **Never let SEO generation modify product slugs or aliases.**
12. **Never run a large production SEO backfill without an explicit task, a dry-run and a rollback strategy.**
13. **Never use localhost as the production canonical / site URL.**
14. **Never rewrite historical `focus_keyphrase` values without an explicit decision.**
15. **Always locate the existing SEO source of truth before adding new SEO logic.**

---

## 1. Product SEO flow

```
Supplier feed
  ↓
Supplier importer (erc | dclink | brain | yugcontract | itlink)
  ↓
ImportRunner                     backend/app/imports/import_runner.py
  ├─ resolves category ids
  └─ _refresh_seo_metadata()     ← re-generates with full context
  ↓
generate_product_seo()           backend/app/services/seo.py   (facade, no algorithm)
  ↓
generate_product_metadata()      backend/app/services/product_seo.py   ← the algorithm
  ↓
products.seo_title / seo_description / focus_keyphrase
  ↓
GET /api/v1/products/{slug}      backend/app/api/v1/catalog_new.py
  ↓
Next.js generateMetadata + JSON-LD   frontend/src/app/[locale]/product/[slug]/page.tsx
  ↓
Search engines
```

`product_seo.py` is the **single production generator** for all three product
SEO fields. `services/seo.py` is a thin compatibility facade — it holds no
algorithm. It exists only so the five importers keep one stable call signature.

The facade accepts `Name`, `Brand` (required) and optionally `Category`,
`Attributes`, `InStock`. `Regular price` is accepted and **ignored** — a price
must never reach metadata.

## 2. Import pipeline order

Importers call `generate_product_seo()` while building a `NormalizedProduct`,
which happens **before** the category exists. So at that point only name and
brand are known.

`ImportRunner._refresh_seo_metadata()` (called at `import_runner.py:720`, right
after categories are resolved at `:701`) regenerates the metadata with the real
category path, the product's attributes and stock state, and writes the result
onto the `NormalizedProduct`. The values then flow through the normal
`_effective_content_updates()` → `_update_product()` path, which is what keeps
manual-override protection intact.

Consequence: **an imported product and a backfilled product produce the same
metadata.** Do not move SEO generation into a supplier importer, and do not
remove the enrichment call.

All five suppliers share this path. There is no per-supplier SEO behaviour.

## 3. Product title rules (`product_seo.py`)

* `_clean()` — NFKC, strip HTML, decode common entities, collapse whitespace.
* **Brand is added only when absent** from the name, matched token-aware.
  Measured data: of 18,092 branded products, ~18,000 already contain their
  brand as a whole word and 577 contain it twice — so prepending
  unconditionally produced "Samsung Samsung …".
* **Equivalent brand spellings are recognised**: `Cooler Master` / `CoolerMaster`,
  `GamerStorm` / `GAMER STORM`, `PcCOOLER` / `PC COOLER`, `TP-Link` / `TP Link`.
  Implemented as whole-word / whole-run **equality** on letters+digits, never
  substring, so `HP` does not match inside `Headphones`. A run match requires a
  brand of at least 4 characters, so short brands fall back to the whole-token
  check.
* **A brand repeated inside the supplier's own name is left untouched**
  ("Samsung Clear View Cover Samsung Galaxy S7 Edge" — the second token is the
  compatibility target, not redundancy). Ambiguity ⇒ do not change.
* **Shortening drops filler words only.** The droppable set is a closed list of
  function words and marketing adjectives. A token containing a digit, unit or
  model code is never a candidate.
* **No truncation.** If the identity still exceeds the target, it is kept.
* No SKU, supplier SKU, barcode, MPN, GTIN, database id, random token or
  supplier name is ever used as identity.
* The stored value ends in `| Gadgeto`; the storefront strips it
  (`stripBrandSuffix`) and the layout template re-adds exactly one.

> **70 characters is a quality target, not a truncation requirement.**
> A blind `title.slice(0, 60)` was measured to delete the model or capacity on a
> large share of long names. Losing the model makes two different products share
> a title. If a title stays long, that is the correct outcome.

`build_title()` / `build_identity()` / `shorten_identity()` are the entry points.

## 4. Meta descriptions

Composed as: **identity → category path → up to 3 safe attributes → "В наявності"
only when genuinely in stock.** Target 120–160.

* If over target, trailing clauses are dropped **one whole clause at a time**.
  The identity and category are never shed, and no word is ever cut in half.
* **The body description is never used.** 12,049 products shared body text
  (largest single group: 2,486 products of COBRA brand marketing copy), so
  reusing it would stamp identical text onto thousands of different products.
* `generate_product_metadata()` has no `description` / `short_description`
  parameter at all, so boilerplate cannot leak in structurally.
* Plain text only — HTML is stripped upstream in `_clean()`.

### Attribute safety heuristics

`attributes.type` in the schema only records the storage type
(`text` / `select` / `number`) and says nothing about commercial meaning, so
there is **no semantic allowlist**. `is_usable_attribute()` accepts a value only
when it is:

* non-empty name and value,
* ≤ `MAX_ATTRIBUTE_VALUE_LEN` (40) characters,
* not a URL,
* free of marketing / warranty / service wording,
* ≤ 4 words (rejects paragraphs),
* not already used in the same description.

At most `MAX_DESCRIPTION_ATTRIBUTES` (3) are used. 96% of attribute rows pass;
the rejections are intentional. **Prefer fewer attributes over noisy ones.**

## 5. Manual SEO overrides

Three independent flags on `products`:

`seo_title_manual`, `seo_description_manual`, `focus_keyphrase_manual`
(all `BOOLEAN NOT NULL DEFAULT false`, added by migration 050).

* `focus_keyphrase` is in `import_runner.PROTECTED_FIELDS`.
* An admin edit flows through `product_editor._apply_update()` →
  `_set_manual_flags()`, which sets that field's flag.
* An import drops the field via `_effective_content_updates()` when its flag is
  `true`; the other two still update.

The flags are **per field**, not one global switch:

```text
seo_title_manual = true, seo_description_manual = false
  → only the title is protected
```

Do not collapse them, and do not bypass them.

## 6. Focus keyphrase — current status

* The column exists; the generator **does** produce it (for new and re-imported
  products).
* The storefront does **not** read it: 0 occurrences in `frontend/src`, and it
  is absent from the rendered `<title>`, description, canonical, OpenGraph,
  Product JSON-LD and visible content.
* **Historical values were deliberately not backfilled** when titles and
  descriptions were migrated. They are Phase-15 "B — stored but currently unused".
* It must not be removed, and historical values must not be rewritten or
  synchronised without an explicit task.
* `focus_keyphrase_manual` protection is active.

This is a deliberate current-state decision, not an unfinished bug.

## 7. Product slugs (`product_slug.py`)

Central implementation. `PRODUCT_SLUG_MAX_LENGTH = 120`.

Import rule (`resolve_product_slug_for_import`):

| situation | behaviour |
|---|---|
| existing slug is non-empty | **PRESERVE** |
| no existing slug (new or empty) | generate → normalise → make unique |

Regenerating on every import is what produced the historical `-N` suffix
explosion: a self-collision made a product flip between `foo` and `foo-2` on
alternate imports, minting a 301 alias each time. `unique_product_slug()` takes
`exclude_product_id` so a product never blocks itself.

Manual admin change (`change_product_slug()`), all inside one transaction:

1. normalise through the central transliterator,
2. reject an empty result,
3. no-op if identical to the stored slug (no write, no alias),
4. **reject** if another product owns it,
5. `UPDATE products.slug`,
6. insert the old → new alias.

**An explicitly requested conflicting slug is rejected. It is never silently
rewritten to `slug-2`.** That suffixing is for *generated* slugs only.

## 8. Product URL aliases (`product_url_alias.py`)

Stored format is the locale-less storefront path: `product/{slug}`, status 301.

Resolution is `GET /api/v1/resolve-alias?slug=`, consumed by
`frontend/src/middleware.ts` which emits the **301** (not 308 — middleware is the
only layer that can). Middleware **fails open**: if the backend is unreachable
the request continues to the normal product route.

Rules enforced by `resolve_product_alias()`:

1. **A current product URL always wins.** If the slug is a live `products.slug`,
   return no redirect — checked before the alias table is consulted for
   anything but reporting. This is what makes the conflicting historical aliases
   harmless.
2. A redirect is returned **only** if the terminal target is a live product.
3. Chains collapse: `A → B → C → live` yields a single 301 to `live`, never a
   hop to `B`.
4. Cycles are refused (the CTE flags the loop-closing edge).
5. Traversal is bounded by `MAX_ALIAS_DEPTH = 50`.
6. A broken alias falls through to a normal 404 — never redirected to a
   category, the homepage or search.

Cost is a fixed 3 queries regardless of chain length (one recursive CTE); there
is no N+1. Statuses: `NO_ALIAS`, `CURRENT_SLUG`, `CURRENT_SLUG_CONFLICT`,
`VALID_DIRECT`, `VALID_CHAIN`, `BROKEN_TARGET`, `CYCLE`, `DEPTH_EXCEEDED`.

Do not add a second redirect mechanism.

## 9. Category SEO

**Slugs** — one central transliterator, `app/utils.slugify` (Ukrainian
romanisation), reached from the importer via `_slugify_category()`. Collisions
resolve with `-N` (`_unique_slug(..., 'categories')`). Latin/transliterated
only, so no percent-encoded Cyrillic slugs reach the sitemap.

**Counts** (`category_counts.py`) — always computed live from
`product_categories` + `products`, over the recursive subtree (self + all
descendants). Product eligibility is:

```text
products.is_active = true  AND  products.is_visible = true
```

There is deliberately **no stock filter**, and the legacy
`categories.product_count` column is never read (it has no writer in the
application and is wrong in both directions). `category_closure` is not
populated, so the recursive CTE is used.

**Indexability** (`category_indexability.py`) — a category is indexable when it
is **active** and not in the evidence-backed `NOINDEX_EXCLUSIONS` map. Product
inventory is **not** an input: not the count, not a threshold, not a ratio. A
category with 0 products and one with 2,599 return the same answer.

The same policy drives the API → category page → sitemap → navigation, so they
cannot drift. Navigation (`lib/navigation.ts`) reads `is_indexable`, treating
absent as indexable so a partial response never silently drops URLs.

## 10. Canonical URLs

* Absolute, derived from `SITE_URL` in `frontend/src/lib/site.ts`
  (`NEXT_PUBLIC_SITE_URL`). That one constant feeds `metadataBase`, canonical,
  `og:url`, Product `offers.url`, JSON-LD `url` and sitemap `<loc>`.
* Product canonical == current public product URL (`/product/{slug}`).
* Category canonical == current public category URL; paginated `?page=N` is
  self-canonical, filter/sort combinations canonicalise to the base category.
* **Production refuses to start without a valid, non-local public origin.** A
  silent localhost fallback is a de-indexing condition, so it is not tolerated.

## 11. Structured data

**Product page**: `Product` (+ `Offer`, optional `Brand`) and `BreadcrumbList`.
**Category page**: `BreadcrumbList`, plus `ItemList` for the actual current-page
product slice.

Never fabricate GTIN, MPN, reviews or aggregate ratings. Omit a field when no
genuine value exists. The catalogue currently has **no barcode data at all**, so
GTIN/MPN are correctly absent, and SKU must not be substituted for them.

## 12. OpenGraph

* Homepage → live hero/slide image.
* Category → category image with a fallback (`SITE_OG_IMAGE_PATH`).
* Product → primary product image with a fallback (`ogImageUrl()`).
* `og:url` stays consistent with canonical.

**Known limitation — `og:type=product` is intentionally not used.** Next.js
15.5.23 resolves `openGraph.type` through a hard-coded switch whose default
branch throws; `product` is not implemented, and the throw aborts the *entire*
metadata render (verified against a production build: every product tag
vanished). Product pages therefore use `og:type=website` and express product
semantics through Product JSON-LD. Do not hand-write conflicting OpenGraph
metadata without a dedicated investigation.

## 13. Sitemap

* `sitemap.xml` is an index over generated chunks; chunk count is derived live.
* Categories appear only when indexable (`is_indexable !== false`) and active.
* Products include **out-of-stock** items on purpose: a stock change does not
  invalidate a URL, so it must not remove a page from the sitemap.
* Sitemap policy must stay consistent with category indexability.

## 14. Robots and noindex

`robots.txt` is a *crawl* control, not an *indexing* control. The rules are
deliberately split:

* Service/account/auth routes (cart, checkout, account, login, search, …) stay
  **crawlable** and carry `noindex, follow` from `noindexMetadata()` in
  `lib/seo.ts`. Blocking them *and* noindexing them is the contradictory
  combination — a `Disallow`ed URL is never fetched, so its `noindex` is never
  observed.
* `/api/` **is** disallowed — resources that should never be crawled.
* `/media/*` and `/sitemap/*` stay open (image search, discovery).

Crawl/indexability changes must be evaluated across robots, canonical, sitemap
and page metadata together.

---

## Known limitations — do not "fix" automatically

These are current facts, not open bugs. Several require a business decision.

| item | why it is not safe to change automatically |
|---|---|
| 26 duplicate product title groups (52 products) | 10 are genuinely indistinguishable from available data; the rest would need a model token, and the catalogue has no usable `Model` attribute. Appending SKU/IDs would fabricate identity. |
| Long, specification-heavy titles | 90.8% are long because the product genuinely carries that many specifications. Shortening deletes model/capacity/connector information and merges distinct products. |
| A small number of descriptions over 160 chars | Their identity alone is 170–257 chars; shortening would cut product identity. |
| Historical alias conflicts (5,359) | Each is a URL that is live today *and* claimed by an older alias. The resolver already refuses them (live product wins). Deleting rows destroys history. |
| 4 alias cycles | Each is a genuine loop in stored data. Which side survives is a product decision. |
| Out-of-stock products remain in the model | Out-of-stock is a normal state, not "discontinued". Removing them would invalidate live URLs. |
| Active categories with no products | Intended taxonomy; indexability deliberately ignores inventory. |
| Categories without SEO descriptions | Would need per-category copy, a business/content task. |
| Categories with hidden inventory | Inventory is not an indexability input by policy. |
| `focus_keyphrase` unused | Classified "B — stored but currently unused"; an external feed may consume it. |
| `og:type=product` unsupported | Next.js 15.5.23 limitation; the workaround attempt removes all product metadata. |

---

## Source of truth

| Concern | Source of truth |
|---|---|
| Product SEO generation | `backend/app/services/product_seo.py` |
| SEO facade (importers' entry point) | `backend/app/services/seo.py` |
| Central slugify / transliteration | `backend/app/utils/slugify.py` |
| Product slug policy | `backend/app/services/product_slug.py` |
| Product URL aliases | `backend/app/services/product_url_alias.py` |
| Category indexability policy | `backend/app/services/category_indexability.py` |
| Category live counts | `backend/app/services/category_counts.py` |
| Import orchestration & SEO enrichment | `backend/app/imports/import_runner.py` |
| Public product/category API | `backend/app/api/v1/catalog_new.py` |
| Admin product editing & manual flags | `backend/app/api/admin/product_editor.py` |
| Frontend SEO utilities | `frontend/src/lib/seo.ts` |
| Public origin / absolute URLs | `frontend/src/lib/site.ts` |
| Category 404-vs-5xx contract | `frontend/src/lib/catalogCategory.ts` |
| Category navigation | `frontend/src/lib/navigation.ts` |
| 301 product redirects | `frontend/src/middleware.ts` |
| robots.txt | `frontend/src/app/robots.ts` |
| Sitemap | `frontend/src/app/sitemap.xml/route.ts`, `frontend/src/app/sitemap/[id]/route.ts` |
| Product page metadata + JSON-LD | `frontend/src/app/[locale]/product/[slug]/page.tsx` |
| Category page metadata + JSON-LD | `frontend/src/app/[locale]/catalog/[slug]/page.tsx` |
| Read-only SEO previews | `scripts/preview_product_seo.py`, `scripts/preview_seo_cutover.py` |
| SEO backfill (dry-run by default) | `scripts/backfill_product_seo.py` |

## Tests that lock these rules in

`backend/tests/`: `test_product_seo.py`, `test_seo_cutover.py`,
`test_product_api_seo_title.py`, `test_product_slug.py`,
`test_product_slug_admin_edit.py`, `test_product_url_alias.py`,
`test_product_url_alias_db.py`, `test_product_url_alias_api.py`,
`test_category_counts.py`, `test_category_indexability.py`,
`test_category_loops.py`, `test_slugify.py`, `test_supplier_snapshot_overrides.py`.

`test_seo_cutover.py` is the structural guard: it fails if the retired template
or the old brand list reappears in any module, if an importer stops using the
facade, or if a hand-built `seo_title` is introduced outside the generator.

## Workflow for future agents

1. Read this skill first.
2. Locate the existing implementation and identify the source of truth above.
3. Inspect the existing tests — the behaviour may already exist.
4. **Do not duplicate logic.** Extend the owner module instead.
5. Use a read-only audit / dry-run before any data-affecting change.
6. Add regression tests that fail without your change.
7. For a bulk change: snapshot hashes, dry-run, apply in batches, verify, and
   have a rollback file ready.
8. Report discrepancies you find; do not fix unrelated code silently.
9. Do not commit or push unless explicitly asked.
