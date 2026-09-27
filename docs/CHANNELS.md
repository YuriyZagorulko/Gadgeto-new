# Export channels

Gadgeto exports its own catalogue to external sales channels. Three channels
exist:

| Channel | Code | Kind | Transport | Output |
|---|---|---|---|---|
| Rozetka | `rozetka` | push | Rozetka Seller API (per product) | listings in the Rozetka account |
| Prom.ua | `prom` | feed | YML file fetched by Prom.ua | `/static/exports/prom.xml` |
| Google Merchant | `google` | feed | RSS 2.0 fetched by Merchant Center | `/static/exports/google-merchant.xml` |

All three share one pipeline:

```text
celery beat (hourly tick, gated by the admin interval)
  → catalog_sync run
      → import_supplier  × N enabled suppliers
      → (only if EVERY import succeeded)
      → export_channel   × each ENABLED + syncable channel
```

---

## Channel capability: adapter vs. feed

A **push** channel calls a marketplace API and therefore implements
`ChannelAdapter` (`app/channels/base.py`): create, update price/stock,
unpublish, status lookup, error classification.

A **feed** channel publishes a file. There is nothing to push, so feed channels
deliberately have **no adapter**. That used to be a bug: the export scheduler
and the admin channel list both asked "does an adapter exist?", so every feed
channel was invisible even with `channels.is_enabled = TRUE`.

`app/channels/registry.py` is now the single source of truth:

| Function | Meaning |
|---|---|
| `is_feed_channel(code)` / `is_push_channel(code)` | what kind of channel it is |
| `has_sync_capability(code)` | may it export at all (**the gate to use**) |
| `get_feed_generator(code)` | how to run a feed export |
| `get_taxonomy_runner(code)` | how to refresh its taxonomy |

`state.list_channels()` therefore reports **two** independent flags:

* `has_adapter` — a push adapter exists (Rozetka only).
* `has_sync` — the channel can export (adapter **or** feed generator).

Everything that decides whether a channel participates filters on `has_sync`.

---

## Google Merchant Center

### What it is

A pull channel. Gadgeto writes an RSS 2.0 document with Google's `g:`
namespace; Merchant Center fetches it on a schedule. No push API, no OAuth, no
Content API, no account connection — only a public HTTPS URL.

### Feed location

```text
file: backend/static/exports/google-merchant.xml
url : <public site URL>/static/exports/google-merchant.xml
```

Served by the existing `/static` mount in `app/main.py`. There is no `/feeds`
prefix: the project already had a canonical location for generated feed files
and Google reuses it.

The document:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"
     xmlns:g="http://base.google.com/ns/1.0"
     xmlns:c="http://base.google.com/cns/1.0">
  <channel>
    <title>Gadgeto</title>
    <link>https://…/</link>
    <description>Gadgeto</description>
    <item>
      <g:id>106396</g:id>
      <title>…</title>
      <description>…</description>
      <link>https://…/product/…</link>
      <g:image_link>…</g:image_link>
      <g:availability>in stock</g:availability>
      <g:price>289.35 UAH</g:price>
      <g:condition>new</g:condition>
      <g:brand>…</g:brand>
      <g:identifier_exists>NO</g:identifier_exists>
      <g:product_type>Комп'ютери > Периферія > …</g:product_type>
      <g:additional_image_link>…</g:additional_image_link>
    </item>
  </channel>
</rss>
```

### Required configuration

1. **Migration** — apply `057_google_merchant_channel` (seeds the `google`
   channel row, disabled).
2. **Public site URL** — set `CATALOG_SYNC_PUBLIC_BASE_URL` (preferred) or
   `FRONTEND_URL` to the public origin. The feed needs absolute, crawlable
   links; in production a `localhost` / `backend:8000` origin makes the export
   fail with a clear error rather than publishing an unusable feed.
3. **Enable the channel** — admin → «Автоматизація» → tick *Google Merchant*.
   This writes `channels.is_enabled` through the same endpoint as every other
   channel.

Optional: the Google Product Taxonomy file (see below).

### Product selection

An item reaches the feed only when **all** of these hold:

| Gate | Column / condition |
|---|---|
| active | `products.is_active = TRUE` |
| visible | `products.is_visible = TRUE` |
| published | `products.status = 'PUBLISHED'` |
| priced | `products.price > 0` |
| has a main image | at least one `product_images` row with `is_suppressed = FALSE` and a non-blank url |
| has a description | `description`, or `short_description` as a fallback |

**Unpublished products are EXCLUDED, not exported as `out_of_stock`.** Rozetka
keeps withdrawn listings and zeroes their stock (that is the marketplace's
deactivation contract); for Google that would mean advertising thousands of
withdrawn products. A product that must not be published does not belong in the
feed.

Availability is then a *stock* fact, not a *publication* fact:

```text
stock_status = 'in_stock'      →  <g:availability>in stock</g:availability>
anything else                  →  <g:availability>out of stock</g:availability>
```

An accepted category mapping is **not** a gate. `g:google_product_category` is
optional, so an unmapped catalogue still exports.

### Field mapping

| Google | Source | Notes |
|---|---|---|
| `g:id` | `products.id` | stable |
| `title` | `products.name` | HTML stripped, max 150 chars |
| `description` | `products.description` → `short_description` | supplier HTML flattened to plain text, max 5000 |
| `link` | `products.slug` + site URL | `/product/<slug>` (default locale has no prefix) |
| `g:image_link` | `product_images.url`, primary first | real url, never derived from the id |
| `g:additional_image_link` | remaining `product_images` | capped at 10 |
| `g:price` | `products.price / 100` + `UAH` | **storefront price, no markup** |
| `g:availability` | `products.stock_status` | see above |
| `g:condition` | constant `new` | the store imports new goods only |
| `g:brand` | `brands.name` | omitted when absent — no placeholder |
| `g:product_type` | internal category path (`Root > Child > …`) | the merchant's own taxonomy |
| `g:google_product_category` | `channel_category_mappings` → `channel_external_categories` | optional |
| `g:gtin` | `products.barcode` | **only** after GS1 check-digit validation |
| `g:identifier_exists` | literal `NO` | when there is no verified GTIN/MPN |

### Identifiers — never fabricated

The catalogue has **no `product_identifiers` model**, no MPN column, and
`products.barcode` is empty for every row.

* A `barcode` value is published as `g:gtin` only when it is 8/12/13/14 digits
  **and** its GS1 mod-10 check digit is correct. A supplier SKU or an internal
  id fails the check and is dropped.
* When nothing verifies, the item gets `<g:identifier_exists>NO</…>` — the
  Google-sanctioned way to say "this product legitimately has no identifier",
  which keeps it eligible as a generic listing instead of getting it rejected.
* No MPN is invented; the column does not exist.
* A product with no brand simply has no `g:brand`. It is not given a fake one.

### Images

Images come from `product_images.url` — the real stored asset (in this
catalogue, supplier CDN urls). Admin-suppressed images are excluded, the main
image comes first, and the order matches the storefront
(`is_primary DESC, sort_order, id`).

**No url is ever generated from a product id.** The Prom.ua feed once emitted
`/media/products/{id}.jpg` for every offer and every one of them 404'd; the
Google exporter has a validation rule (`GOOGLE_IMAGE_FABRICATED`) and tests that
guard against a repeat.

Images are loaded in **one batched query** for the whole export — there is no
per-product lookup.

### Price

Google requires the feed price to equal the landing-page price. Therefore:

* the exporter uses `products.price / 100` verbatim;
* `app.channels.export_settings.get_pricing_resolver` has an **explicit**
  `google` branch returning `None` (no commission resolver);
* `calculate_google_export_price` ignores the generic markup/commission
  settings on purpose.

A configured 30% Rozetka markup can therefore never reach the Google price.

### Google Product Taxonomy

Google's taxonomy is a **static file**, not an API. It is stored in the
project's existing `channel_external_categories` table (scoped by
`channel_id`) — the same storage Rozetka and Prom.ua use. There is no second
mapping system.

```text
Merchant Center → Settings → Products → Taxonomy → download
  → mount the file (default /data/feeds/google_product_taxonomy.txt,
    override with GOOGLE_TAXONOMY_FILE)
  → admin → Google Merchant → Налаштування → «Імпортувати таксономію»
  → admin → Google Merchant → Мапінг категорій
```

File format, one category per line:

```text
2271	Electronics > Computers
2781	Electronics > Computers > Computer Monitors
```

The importer is idempotent, so it can be re-run whenever Google publishes a new
taxonomy. Lines that do not parse are counted and skipped, never guessed at.
Importing the taxonomy does **not** create mappings — the operator maps internal
categories through the normal mapping UI. No bulk mapping is performed
automatically.

### Export behaviour

| Trigger | What happens |
|---|---|
| Scheduled catalog sync | `export_channel("google")` regenerates the feed after all supplier imports succeed |
| Admin button «Згенерувати фід» | same generator, run in a request thread |
| `POST /export/channels/google/export` | generic manual export endpoint, offloaded to a worker thread |

Each run writes an `EXPORT` row into the existing `sync_runs` table, so the
standard history page, status poller and admin history list work with no
Google-specific storage.

After every export the diagnostics report the full funnel:

```text
catalog_total · eligible · exported · skipped
validation_errors · warnings · issues_by_code
in_stock · with_brand · with_gtin · with_identifier_exists
```

### Admin surface

`/export/google` — overview: feed URL, last run, selection rules, diagnostics
preview, taxonomy counters.
`/export/google/mapping` — internal category → Google category mapping, using
the shared generic mapping endpoints.
`/export/google/history` — export run history (generic endpoint).
`/export/google/settings` — public URL, feed location, taxonomy import.

Enable/disable and the export schedule live in the shared «Автоматизація» page.

---

## Adding another channel

1. Seed a `channels` row (migration).
2. Feed channel → add the code to `FEED_CHANNEL_CODES` and a
   `generate_feed` branch in `app/channels/registry.py`.
   Push channel → implement `ChannelAdapter` and register it in `get_adapter`.
3. No other change is needed: the automation page, export scheduling, run
   history and channel rows are all channel-generic.
