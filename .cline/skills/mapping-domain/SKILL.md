# Mapping Domain

Source of truth for Mapping-specific business rules.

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