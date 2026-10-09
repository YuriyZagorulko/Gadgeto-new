# Mapping Domain

Source of truth for Mapping-specific business rules.

## Architectural Rule — Supplier Scoping (MANDATORY)

> **Supplier attributes and supplier attribute mappings are ALWAYS supplier-scoped.
> There are NO global supplier attributes and NO cross-supplier supplier mappings.**

The word *"global"* may be used **only for an internal catalog attribute on our
side** (e.g. internal attribute 650 `Країна-виробник`). It must never describe a
supplier entity or a supplier mapping.

### Supplier attributes

- Every `supplier_attribute` belongs to **exactly one** supplier.
  `supplier_attributes.supplier_id` is `NOT NULL` with a foreign key, so a
  supplier-less ("global") supplier attribute **cannot exist** in the schema.
- Identical supplier attribute names across suppliers are **independent
  entities** and imply no shared identity.
- Supplier attributes are never shared, inherited, or merged between suppliers.

### Supplier mappings

- Every mapping belongs **exclusively** to its supplier's attribute.
- `category_id = NULL` means a **supplier-wide / default mapping for THAT
  supplier attribute only**. It never means "global across suppliers".
- The same internal attribute **may** be targeted by many independent mappings
  from different suppliers. That is valid and expected — they stay separate rows.
- Never create, reuse, or inherit a cross-supplier mapping.
- `create_mapping` requires a `supplier_code`; a global/supplier-less mapping is
  rejected (HTTP 422).

```text
Internal attribute:            Країна-виробник   (internal — may be shared as a TARGET)

IT-Link     "Країна"        -> internal "Країна-виробник"    (mapping 1)
DC-Link     "Країна"        -> internal "Країна-виробник"    (mapping 2)
Yug         "country"       -> internal "Країна-виробник"    (mapping 3)
ERC         "Країна"        -> internal "Країна-виробник"    (mapping 4)
```

Four **independent** supplier mappings that happen to share one internal
target. ❌ Never collapse them into one shared supplier mapping.

### Resolution precedence

```text
same supplier + exact external ID
        ↓
same supplier + exact category mapping
        ↓
same supplier + supplier-wide/default mapping (category_id IS NULL)
        ↓
unmapped
```

❌ **Never** `other supplier -> global supplier mapping`. A resolver must never
fall back across a supplier boundary; an attribute that no mapping of the current
supplier covers is **unmapped**, not borrowed from another supplier.

### Attribute-value mappings

`attribute_value_mappings` are supplier-scoped the same way, through ownership:
`supplier_attribute_value_id` → `supplier_attribute_id` → `supplier_id`.
External-ID value maps are keyed `(supplier_attribute_id, external_id)`, so two
suppliers may use the same value external ID independently.

## Uniqueness — Supplier Attribute Mappings

For one `supplier_attribute_id`:

| Scope | Rule | Enforced by (migration 058) |
|---|---|---|
| Supplier-wide / default (`category_id IS NULL`) | **at most one mapping** | `uq_am_supplier_attr_default` |
| Category-specific | at most one per `(supplier_attribute_id, category_id)` | `uq_am_supplier_attr_category` |

> A plain `UNIQUE (supplier_attribute_id, category_id)` is **insufficient**:
> PostgreSQL treats `NULL != NULL`, so duplicate supplier-wide mappings can
> coexist. Migration 058 replaces it with the two partial unique indexes above.

Mapping identity is therefore:

```text
supplier scope  = REQUIRED (structural, via the supplier attribute)
category scope  = OPTIONAL
identity        = supplier_attribute_id + category_id
```

### Correct vs incorrect models

```text
✅ CORRECT — one supplier attribute per supplier, each independently mapped
   supplier_attributes: (itlink, "Країна"), (dclink, "Країна"), (yug, "country")
   attribute_mappings:  3 rows, each -> internal 650

✅ CORRECT — one supplier attribute, default + one category override
   sa 11532 "Матеріал"
        category NULL   -> internal 527  Матеріал           (supplier-wide default)
        category 42     -> internal 515  Матеріал поверхні   (override)
        category 153    -> internal 516  Матеріал одягу     (override)

❌ INCORRECT — two supplier-wide mappings for the SAME supplier attribute
   sa 11532 "Матеріал" -> 527  AND  sa 11532 "Матеріал" -> 527
   (exact duplicates; only the NULL!=NULL hole allowed this)

❌ INCORRECT — same supplier attribute + same scope, DIFFERENT internal target
   sa 11834 "Потужність" -> 174  AND  sa 11834 "Потужність" -> 627
   (a real semantic conflict: requires an explicit domain decision,
    never a silent pick and never a schema-level merge)

❌ INCORRECT — reusing another supplier's mapping because the name matches
   resolving dclink "Країна" from itlink's mapping row
```

### Regression contract

`backend/tests/test_supplier_scoped_attribute_mappings.py` pins the supplier
scope, the resolution precedence, the value scoping and the uniqueness rule.
Entity-identity tests: `backend/tests/test_supplier_identity_id_first.py`.

## Contexts

- Import Categories
- Import Attributes
- Import Values
- Import Review
- Rozetka Categories
- Rozetka Attributes
- Rozetka Attribute Values

## Core Rules

- Mapping contexts are independent.
- Never infer filters or fields from another mapping context.
- Never reuse mapping-specific state across contexts.
- Internal and external entities are separate dimensions.
- Reusable UI primitives are allowed; reusable domain-specific filter state is discouraged.
- Do not add a filter to another context because it exists in a similar tab.

## Supplier Mapping Identity Priority (Tier 1 — applies to ALL suppliers)

For ANY supplier entity whose API exposes a stable external identifier
(`external_id`, category ID, attribute ID, value ID, …), mapping MUST resolve in
this order:

1. **`supplier_id + external_id` — primary and authoritative.**
2. **`supplier_id + name` — fallback ONLY** when the external ID is absent
   (legacy feeds, admin-created rows) or the source genuinely provides none.

**If an entity HAS an external ID, its name MUST NOT be used instead of that ID.**

```text
supplier_id   = 4
external_id   = "12345"
name          = "Кабели"
```

identifies exactly one entity:

```text
(supplier_id = 4, external_id = "12345")
```

and never `(supplier_id=4, name="Кабели")`.

### Duplicate names are legitimate source data

```text
ID=100, Name="Кабели"      -> internal_category=10
ID=200, Name="Кабели"      -> internal_category=25
```

These are **two independent entities** with **independent mappings**. An equal
name must never merge them, collide, or silently pick one.

### Rules that follow from this

- The name fallback may only adopt a row whose `external_id IS NULL`. It must
  never hijack a row that already carries a *different* external ID.
- A name that matches more than one supplier entity is **ambiguous**: report it
  as unmapped, never guess.
- Category resolution is **always** ID-only (`MappingResolver.resolve_category`);
  there is no name fallback for categories at all.
- Attribute/value name fallback stays available only for suppliers listed in
  `NAME_FALLBACK_SUPPLIERS` and for feeds that provide no IDs.
  It resolves **within the current supplier only** — never across suppliers.
- Name uniqueness in `supplier_categories` / `supplier_attributes` /
  `supplier_attribute_values` is scoped to ID-less rows
  (`UNIQUE (...) WHERE external_id IS NULL`) — see migration 056.
- Never work around duplicates by rewriting the stored name
  (e.g. `«Назва [ext_id]»`): that corrupts the source name shown in the UI.

Regression contract: `backend/tests/test_supplier_identity_id_first.py`.

## Filter Matrix

| Filter | RZ Categories | RZ Attributes | RZ Values | Import |
|---|---:|---:|---:|---:|
| Internal Category | ✅ | ✅ | ✅ | per existing implementation |
| Parent Category | ✅ | ✅ | ✅ | per existing implementation |
| Rozetka Category | ✅ | ✅ | ✅ | ❌ |
| Internal Attribute | ❌ | ✅ | ✅ | per existing implementation |
| Rozetka Attribute | ❌ | ✅ | ✅ | ❌ |
| Internal Value | ❌ | ❌ | ✅ | per existing implementation |
| Rozetka Value | ❌ | ❌ | ✅ | ❌ |

## Search Rules

- Internal and external search must be independent.
- Do not use a generic `q` when separate search dimensions are required.
- Verify API parameter semantics before changing search behavior.

## State Rules

Each tab owns its own:
- filters
- search
- pagination
- sorting
- reset
- API query state

One tab must never mutate another tab's state.

## API Rules

API parameters must match the exact mapping context.

Do not send attribute-specific parameters to Category Mapping.
Do not send value-specific parameters to Category or Attribute Mapping.
Do not send Rozetka-specific parameters to Import Mapping.

## Adding a Filter

Before adding a filter:
1. Identify its mapping context.
2. Identify the entity it filters.
3. Check this matrix.
4. Check backend support.
5. Add it only to the correct context.

When uncertain, do not guess.

## Completion

Before reporting completion, verify:
- correct filters
- correct context
- independent state
- correct API parameters
- no cross-context leakage
## Marketplace Category Mapping Audit & Commission Fallback Policy

Applies to **outbound** channel category mapping (`channel_category_mappings` for
`channel_id = 1 rozetka`, `2 prom`, `19 google`) and to commission resolution
(`rozetka_category_pricing_rules`, `prom_category_pricing_rules`).

### Mandatory algorithm

When auditing or creating a channel category mapping, follow this order. Do not
skip to a mapping just to make validation pass.

1. **Find the correct external category first.** Start from the internal category
   and its real product composition, not from an ID that happens to be free.
2. **Verify the candidate against the real products.** Use the FULL
   `product_categories JOIN products` set of the internal category — never the
   export feed, a sample, or only the products that already carry a mapping.
3. **Obtain the commission from the ACTIVE pricing rule** through the correct
   resolver path: exact category → parent → grandparent → … → root → None.
   Never take a rate from a superseded import.
4. **If the mapping is confirmed — use it** and its real commission.
5. **If the category is mixed** (several product types needing different
   categories), determine whether it can be split safely or whether an existing
   internal category already fits. Do not average types into one mapping.
6. **If the correct category cannot be established — STOP searching.** Do not
   spend unbounded time and **never assign a random or invented external ID**.
7. **For price calculation use the maximum safe fallback commission of that
   marketplace** (see the table below), applied with the existing formula
   `cost / (1 - commission)` — never `cost * (1 + commission)`.
8. **Record the category/product on a manual-review list** and continue auditing
   the next category. Never silently drop it.
9. **Keep `price calculated` and `export ready` distinct.** A fallback rate makes
   a price computable; it does NOT remove the requirement for an external
   category. A product whose category has no `external_category_id` still fails
   `ISSUE_MISSING_CATEGORY_MAPPING` and must not be exported.
10. **Never write product prices in bulk** without explicit approval.
11. **Record every decision** in an audit report: confidence, old and proposed
    mapping, old and proposed commission, product counts, and the reason.
12. **Before applying bulk changes**: preflight, back up the affected rows,
    assert expected row counts, and prepare a rollback plan. A versioned Alembic
    migration must abort on any unexpected pre-state rather than apply partially.

### Classification vocabulary

Use exactly these states when reporting:

| State | Meaning |
| --- | --- |
| `CONFIRMED` | mapping is unambiguously correct |
| `SPLIT_REQUIRED` | internal category mixes product types needing different mappings |
| `WRONG` | assigned category is semantically incorrect |
| `MEDIUM` | several defensible candidates; needs a human decision |
| `NO_SAFE_CATEGORY` | the correct external category cannot be established |

Allowed remediations: `KEEP_MAPPING`, `CHANGE_MAPPING`,
`REUSE_EXISTING_INTERNAL_CATEGORY`, `SPLIT_INTERNAL_CATEGORY`,
`FALLBACK_MAX_COMMISSION`, `NONE`.

### Confidence thresholds used in practice

- name/score match ≥ 0.95 to a different, better-rated category → `WRONG`
- ≥ 0.60 → `CHANGE_MAPPING` is safe to propose
- 0.30 … 0.60 → `MEDIUM`, manual confirmation required
- below 0.30 or no candidate → `NO_SAFE_CATEGORY` + fallback
- homogeneity: dominant product type < 35 % across ≥ 12 distinct types →
  `SPLIT_REQUIRED`; < 55 % → `MEDIUM`

> Name similarity is only a **candidate finder**. It is never proof. Confirm every
> `WRONG`, `MEDIUM` and `NO_SAFE_CATEGORY` against real product names.
>
> Do not use name-token overlap between the internal category name and product
> names as a homogeneity metric: product titles rarely restate the category name,
> which produces massive false `SPLIT_REQUIRED` counts. Use the dominant product
> type instead.

### Dangling vs wrong — do not conflate

An `external_category_id` that is absent from `channel_external_categories` is a
**taxonomy-sync gap**, not automatically a wrong mapping. If that ID carries its
own active pricing rule and the rule name matches the internal category, the
mapping is **correct** and only the taxonomy cache is stale. Re-point the mapping
only when a *better-matching rated category* actually exists.

### Commission fallback — PER MARKETPLACE, NEVER GLOBAL

**Never hardcode one commission for all channels.** Each marketplace's fallback is
derived from **its own** active pricing import and must be re-derived whenever a
new import is activated.

| Channel | Confirmed rate source | Fallback when nothing resolves |
| --- | --- | --- |
| Prom.ua | active `prom_category_pricing_rules` | **25 %** — agreed business rule (rev. 063) |
| Rozetka | active `rozetka_category_pricing_rules` | **25 %** — max physical-goods rate in Rozetka import id=5 (2026-09-29); p99 = 25 %. 35 % applies only to warranty services, 30 % only to pyrotechnics |

The equal numbers are a **coincidence of the data**. Rozetka's value comes from
Rozetka's rules, Prom's from the business decision. Do not introduce a shared
`DEFAULT_COMMISSION` constant.

Fallback rules for every channel:

- use the existing formula `cost / (1 - commission)`;
- never `cost * (1 + commission)` — it under-recovers;
- fire only when no rule resolves anywhere in the hierarchy;
- a smaller `price_markup_value` (default `0.0`) must never silently replace the
  fallback;
- the fallback does not unblock export for an unmapped category.

### Namespace sanity check (Prom.ua vs Rozetka)

Before assuming an ID namespace is trustworthy, check it:

```sql
SELECT (external_id::bigint < 90000) AS seeded_range,
       fetched_at IS NULL          AS not_fetched,
       count(*)
  FROM channel_external_categories
 WHERE channel_id = :ch
 GROUP BY 1, 2;
```

`fetched_at IS NULL` on a large block means locally seeded IDs — verify them
against the real pricing import before trusting any ID-based match. Rozetka's
`8xxxx` range is real (4 760 fetched nodes, 670 active rules); Prom.ua's
`1001–2040` block was seeded and collided with the real classifier IDs.
