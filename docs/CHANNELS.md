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

## Inbound data: marketplace ORDER sync

The pipeline above is **outbound** (catalogue → marketplace). Orders flow the
other way and are deliberately **not** part of it: an order sync is a pull that
grows without bound, so mixing it into the timed catalogue cycle would make the
cycle's duration depend on marketplace history size.

| Aspect | Value |
|---|---|
| Engine | `app/channels/orders_run.py` |
| Persisted in | `sync_runs` with `run_type = 'ORDERS'` (one row per channel) |
| Statuses | `QUEUED → RUNNING → SUCCEEDED / PARTIAL / FAILED` |
| Scheduling | **Manual only.** Not in `build_beat_schedule()` — one schedule source only |
| Celery task | `app.tasks.channel_orders.sync_marketplace_orders` (registered, not scheduled) |
| Direct call | `sync_channel_orders(channel_code, user_id)` |
| Progress | throttled writes into `sync_runs.progress_json` + rolling log (max 300) |
| Busy guard | one QUEUED/RUNNING run per channel; a second attempt raises `OrderSyncRunBusy` |
| Stale guard | a run with no heartbeat for `ORDERS_STALE_MINUTES` (default 5) is reconciled to `PARTIAL` |

Both channels write through `app/channels/order_store.py`, so a marketplace
order is shaped exactly like a website one:

| Marketplace | Endpoints | Engine |
|---|---|---|
| Prom.ua | `GET /orders/list` (cursor `last_id`) | `app/channels/prom/orders.py` |
| Rozetka | `GET /orders/search` (`_meta` pagination), `GET /order-statuses/search` | `app/channels/rozetka/orders.py` |

### Order source and idempotency

`orders.channel_code` (`website` | `prom` | `rozetka`) is the canonical
discriminator — **not** the `number` prefix. Idempotency rests on the partial
unique index `uq_orders_channel_external (channel_code, external_order_id)`, so:

* a repeated sync updates the existing order in place, never duplicates it;
* website orders have `external_order_id IS NULL`, which the index excludes, so
  a marketplace sync can never overwrite one.

### Status mapping

`app/models/order.py` defines `SALE_STATUSES = ('PAID', 'SHIPPED', 'DELIVERED')`
— the same set `app/api/admin/dashboard.py` already used for revenue.

| Prom | → | Rozetka `status_group` | → |
|---|---|---|---|
| `paid` | `PAID` | `2` (Успішно завершені) | `DELIVERED` |
| `delivered` | `DELIVERED` | `1` (В обробці) | `PROCESSING` |
| `received` | `PROCESSING` | `3` (Неуспішно завершені) | `CANCELLED` |
| `pending` / `draft` | `PENDING` | missing | `PENDING` (counted) |
| `cancelled` / `canceled` | `CANCELLED` | | |

An unrecognised external status is stored `PENDING`, counted in
`unknown_statuses` and logged — never silently promoted to a sale.

### Known limitations (deliberate, not oversights)

* **Refunds / partial returns are not modelled.** `REFUNDED` exists in the enum
  but nothing writes it, and there is no per-line return or refund-amount column.
  Rozetka's `PurchaseModel.status = 2` ("item returned by the buyer") and its
  `order.refund_status` are therefore NOT captured.
* **`paid_at` / `delivered_at` stay NULL for both marketplaces.** Neither
  documented model exposes a payment or delivery instant; Rozetka only offers
  `last_update_status` (time of the *last* change), which is not the same thing.
  Inferring them from status names would fabricate data.
* **Prom statuses `returned` / `rejected` / `lost` are unmapped** — the official
  reference was unreachable, so they are counted rather than guessed.
* **Attribution is website-only.** A marketplace order is attributed to its
  channel (`prom` / `rozetka`), never to Google Ads or any other acquisition
  source, because the buyer never passed through the site.

---

## Sales analytics API (read-only)

`backend/app/api/admin/analytics.py` serves the numbers the admin dashboard
will draw. It is **read-only**: it never writes and never triggers a Prom/Rozetka
sync. The manual `ORDERS` run infrastructure stays the only thing that imports
orders.

### Route prefix

The endpoints live at **`/api/v1/admin/analytics/*`**, not at bare
`/api/v1/analytics/*`. The admin Next.js app rewrites `/api/*` →
`/api/v1/admin/*` (see `admin/next.config.js`), so any other mount point would
be unreachable from the dashboard. Auth is the existing `require_admin`
dependency, exactly like every other admin route.

| Endpoint | Purpose |
|---|---|
| `GET /analytics/summary` | headline cards + per-channel breakdown |
| `GET /analytics/sales-over-time` | chart buckets (`group=day\|week\|month`) |
| `GET /analytics/channels` | per-channel sales + revenue share |
| `GET /analytics/products/top-by-units` | best sellers by quantity |
| `GET /analytics/products/top-by-revenue` | best sellers by money |
| `GET /analytics/products` | full sortable/searchable/paginated grid |
| `GET /analytics/acquisition` | website-only traffic sources |

### Canonical semantics

These are enforced in one place, `backend/app/services/analytics.py`, so
`summary`, `channels` and `products` can never disagree.

* **Sale** — `SALE_STATUSES = ("PAID", "SHIPPED", "DELIVERED")`, imported from
  `app/models.order` and never redefined. `PENDING`, `PROCESSING`, `CANCELLED`
  and `REFUNDED` contribute nothing.
* **Revenue** — `SUM(order_items.total)`, the historical line total. **Never**
  `products.price` (the current catalogue price, which a supplier import changes
  retroactively) and never `orders.shipping_amount`. All amounts are integer
  kopiyky.
* **`average_order_value`** — `revenue / sale orders`, never revenue per item.
  Returns `0` when there are no sales, so there is no division by zero.
* **Date range** — `from` and `to` are both **inclusive**; a bare `to` date
  covers that entire day. No server-local conversion is applied anywhere. With
  neither bound the filter spans the **full** order history — there is no
  existing default window, and inventing a 7/30/90-day default would silently
  hide older sales.
* **Channels** — `website | prom | rozetka`. All three are always returned,
  including those with no sales, so the dashboard legend stays stable.

### Aggregation approach

Everything is aggregated in PostgreSQL — `date_trunc` + `GROUP BY`,
`COUNT(DISTINCT o.id)`, and `FILTER (WHERE channel_code = ...)` for the
per-channel product columns. No endpoint materialises per-order rows in Python
and none runs a query per row. The product grid uses two queries
(`COUNT` + page) and appends `product_id` as a stable `ORDER BY` tiebreaker, so
equal sort values can never skip or repeat a row across pages. `sort` is
validated against a whitelist, so no user input reaches the SQL text.

`sales-over-time` zero-fills gaps only when **both** bounds are supplied and the
span stays within `MAX_GAP_BUCKETS` (1500); otherwise it returns only real
buckets.

### Unmapped items

A line whose product could not be resolved — or whose product was later deleted
(the admin product delete nulls `order_items.product_id` on purpose so history
survives) — gets no product row, but its units and revenue **remain counted** in
`summary`, `channels` and `sales-over-time`. Only the product-level rows, which
need an internal product to point at, exclude them. No money silently vanishes.

### Attribution

`/analytics/acquisition` is **website-only**. A Rozetka or Prom.ua buyer never
passed through Gadgeto, so attributing their order to "Google Ads" or "Direct"
would be a fabrication; those orders are reported separately under
`marketplace`, attributed to their own channel. First-touch is used, and a NULL
`first_source` is reported as `Unknown` — never as direct. Classification
mirrors `frontend/src/lib/attribution.ts` `classify()`.

### Analytics limitations (deliberate, not oversights)

* **All figures are GROSS.** Refunds and returns are not modelled — see the
  order-sync limitations above — so net revenue is not derivable from this
  schema. This is the single most important caveat for the dashboard.
* **A sale order with no items counts as an order** with 0 units and 0 revenue,
  which lowers the average order value. That is the honest reading, not a bug.
* **Marketplace revenue is zero until a sync actually runs.** The endpoints are
  complete; the data arrives only when an `ORDERS` sync is executed. Do not
  present a zero as "no sales on Rozetka" without saying the sync has not run.
* **Time series are bucketed by `orders.created_at`**, because `paid_at` and
  `delivered_at` are NULL for both marketplaces.
* **Timestamp timezone caveat** — `orders.created_at` is
  `timestamp without time zone`. Website orders are stamped with `NOW()`,
  which PostgreSQL renders in the session `TimeZone` (`Europe/Kyiv`), while
  marketplace orders are normalised to UTC by
  `app.channels.order_store.to_naive_datetime`. The two therefore sit up to
  3 hours (2 with DST) apart, so a marketplace order near midnight can be
  bucketed into a neighbouring day. Fixing this would mean rewriting recorded
  order timestamps, so it is reported rather than silently patched.
* **No "customers" metric.** The schema has no reliable guest identity
  (`user_id` is NULL for guest checkout), so an order is the only countable
  unit; inventing a customer count would be guesswork.
* **Channels are not ranked.** The endpoints return factual values only — no
  "best channel" verdict and no implied comparison, since Rozetka/Prom
  commissions are not modelled and a revenue split is not a profit split.

---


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
