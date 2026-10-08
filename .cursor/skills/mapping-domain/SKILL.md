---
name: mapping-domain
description: Mapping domain business rules including mandatory supplier scoping.
---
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