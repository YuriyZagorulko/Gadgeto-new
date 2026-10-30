# Supplier purchase cost (USD)

## Why not archive full feeds

Royal Toys / IT-Link YML files are **temporary import inputs**. After parse +
persist, `_cleanup_supplier_temp_files` removes them. Long-term audit uses
**structured rows in PostgreSQL**, not XML/YML copies.

## Where data lives

| Location | Role |
|----------|------|
| `supplier_products.purchase_cost_usd` | Normalized purchase cost (**USD**, NUMERIC) |
| `supplier_products.source_purchase_*` | Original feed amount + currency (provenance) |
| `supplier_products.purchase_usd_rate` | **UAH per 1 USD** applied at import (`settings.import_usd_rate`) |
| `supplier_products.purchase_cost_status` | `confirmed` or `unconfirmed` (see **Status semantics** below) |
| `supplier_products.purchase_cost_source` | e.g. `feed_price_uah` |
| `supplier_product_purchase_cost_history` | Append-only changes (no duplicate unchanged rows) |
| `supplier_products.last_price` | **Retail** after markup (kopecks) — **not** purchase cost |
| `products.purchase_cost` | Manual / catalog field — **not** set by supplier import |

Migration: `098_supplier_purchase_cost_usd`.

## FX direction

Gadgeto stores **`import_usd_rate` = UAH per 1 USD** (`pricing_service.get_usd_rate`).
Retail import uses `price_usd * rate → UAH`. Purchase normalization inverts:

`purchase_cost_usd = source_purchase_amount_uah / import_usd_rate`

Historical rows keep the rate stored at import time; changing Admin/settings rate
does **not** rewrite old history.

## IT-Link / Royal Toys feed semantics

- **Field:** YML `<price>` (UAH string).
- **Retail:** `calculate_price(price_uah, …)` → `products.price` (kopecks).
- **Purchase draft:** same `<price>` → `draft_from_uah_feed_price` (no markup).
- **`<rrp>`:** affects `old_price` only, not purchase cost.
- **Not confirmed:** VAT-included status, supplier discounts, delivery, landed cost.

## Multi-supplier products

Purchase cost is keyed by **`(supplier_id, supplier_sku)`**. Importing IT-Link
does not overwrite Royal Toys purchase fields on another `supplier_products`
row for the same `product_id`.

## Status semantics

| Value | Meaning | Does **not** mean |
|-------|---------|-------------------|
| `confirmed` | Feed `<price>` parsed; UAH→USD succeeded with stored `import_usd_rate`; values written to `supplier_products` + history when changed | Full landed cost, VAT proof, ad-ready margin, or `products.purchase_cost` |
| `unconfirmed` | Missing/invalid source price or FX rate; `purchase_cost_usd` is NULL | That retail price or `last_price` is wrong |

Downstream Google Shopping / economics workflows must treat `confirmed` as **feed-normalized USD only**.

## Unconfirmed cost

If `<price>` is invalid or `import_usd_rate` is missing/invalid, status is
`unconfirmed` with a reason code; **`purchase_cost_usd` stays NULL** (no fake
USD). Source amount may still be stored when the feed price was readable.

## Deployment

1. Apply migration `098` on staging.
2. Verify `settings.import_usd_rate` is set (seeded by migration `016`, default 44.3).
3. Run controlled IT-Link / Royal Toys import; spot-check `supplier_products` +
   history for sample SKUs.
4. Production rollout after staging sign-off.

**Backfill** of historical purchase costs from old feeds is **out of scope** —
requires archived feeds or a dedicated approved job.

## Post-rollout fill plan (Royal Toys / IT-Link)

After migration + import on staging/production:

1. Confirm `import_usd_rate` matches business expectation.
2. Run full import per supplier; validate random SKUs vs feed `<price>` / USD math.
3. Use `supplier_product_purchase_cost_history` for Google Shopping economics
   (Stage 6 style analysis) without raw XML.
4. Document SKUs with `purchase_cost_status = unconfirmed` for manual review.
