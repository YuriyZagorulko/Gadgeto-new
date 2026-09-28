"""058: Supplier-scoped attribute mappings + NULL-safe uniqueness.

Architectural rule
------------------
Supplier attributes and supplier attribute mappings are ALWAYS supplier-scoped.
There are no global supplier attributes and no cross-supplier supplier mappings.

The word "global" may only describe an *internal* catalog attribute.  Every
``supplier_attributes`` row carries a NOT NULL ``supplier_id`` FK, so a mapping
can never escape its supplier: supplier scope is mandatory and structural.
``attribute_mappings.category_id IS NULL`` means "supplier-wide/default mapping
for THIS supplier attribute", never "shared across suppliers".

Two suppliers may hold same-named supplier attributes and map each of them to the
same internal attribute; those are independent rows and remain valid.

Problem
-------
``uq_am_supplier_attr_cat`` is a plain ``UNIQUE (supplier_attribute_id,
category_id)``.  PostgreSQL treats NULLs as distinct in a normal UNIQUE
constraint, so two mappings for the SAME supplier attribute with
``category_id IS NULL`` (the supplier-wide default) can coexist.  The domain
rule is one mapping per (supplier_attribute_id, category_id) INCLUDING the NULL
case.

This is not theoretical: the live database already carries 7 such duplicate
rows, all DC-Link, created because admin saves never hit the constraint:

    sa 11532 "Матеріал"  x3  (9451, 9654, 9689) -> all attribute 527
    sa 11680 "Напруга"   x2  (2649 -> NULL, 9710 -> 628)
    sa 11834 "Потужність" x2  (9501 -> 174, 9709 -> 627)

It also makes resolution non-deterministic: MappingResolver._load() only marks a
name ambiguous when the duplicate rows belong to a DIFFERENT supplier_attribute,
so for these same-sa_id duplicates the last row loaded silently wins.

Change
------
1. Delete four reviewed rows, by EXPLICIT ID with strict verification
   predicates, so no other mapping can ever be affected:

     9654, 9689  exact duplicates of 9451 (sa 11532 "Матеріал", NULL
                 category, internal 527, active) — identical target, so no
                 semantic change
     9710         approved domain decision: "Напруга" (sa 11680) stays
                 explicitly unmapped through 2649; the default mapping to the
                 EMPTY internal 628 is dropped
     9709         approved interim decision: "Потужність" (sa 11834) keeps
                 9501 -> 174 together with all 42 existing value mappings;
                 the shadowing mapping to 627 is dropped

   2649 and 9501 are deliberately KEPT: they become the single supplier-wide
   mapping for their supplier attribute.

   This is an interim data-preservation decision. It does NOT claim that
   internal 174 is semantically correct for every DC-Link product — the
   generic-device-power vs PSU-wattage question is a separate catalog-modelling
   task and is explicitly out of scope here.

2. Replace the NULL-unsafe constraint with two partial unique indexes that
   together cover every case and keep the (supplier_attribute_id,
   category_id) uniqueness rule enforced by the database:

       UNIQUE (supplier_attribute_id)              WHERE category_id IS NULL
       UNIQUE (supplier_attribute_id, category_id) WHERE category_id IS NOT NULL

   Partial indexes are used (as in migration 056) rather than
   ``UNIQUE ... NULLS NOT DISTINCT`` because they are the project's established
   idiom and do not require PostgreSQL 15+.

Safety
------
No supplier attribute, internal attribute, category, product or channel data is
touched.  Yug mappings, including ``country -> 650``, are not modified.
"""
from alembic import op
from sqlalchemy import text

revision: str = "058_supplier_scoped_attribute_mappings"
down_revision: str = "057_google_merchant_channel"
branch_labels = None
depends_on = None


# Every statement is executed SEPARATELY through op.execute().
#
# They must NOT be sent as one multi-statement string: production connects
# through asyncpg (see migrations/env.py), and asyncpg rejects a prepared
# statement containing more than one command with
# "cannot insert multiple commands into a prepared statement".
# Each element below is a single, self-contained statement.
UPGRADE_STATEMENTS = (
    # 1. Exact duplicates of the surviving mapping 9451
    #    (sa 11532 "Матеріал", category NULL, internal 527, active).
    #    Strict predicate: the row must match its full expected shape, so an
    #    unrelated mapping can never be deleted by this statement.
    """
    DELETE FROM attribute_mappings
     WHERE id = 9654
       AND supplier_attribute_id = 11532
       AND category_id IS NULL
       AND attribute_id = 527
       AND is_active
    """,
    """
    DELETE FROM attribute_mappings
     WHERE id = 9689
       AND supplier_attribute_id = 11532
       AND category_id IS NULL
       AND attribute_id = 527
       AND is_active
    """,
    # 2. Approved conflict resolutions (DC-Link, supplier-wide).
    #    "Напруга": keep 2649 -> NULL (explicitly not imported), drop 9710 -> 628.
    """
    DELETE FROM attribute_mappings
     WHERE id = 9710
       AND supplier_attribute_id = 11680
       AND category_id IS NULL
       AND attribute_id = 628
       AND is_active
    """,
    #    "Потужність": keep 9501 -> 174 and its 42 value mappings, drop
    #    9709 -> 627 (interim, data-preserving).
    """
    DELETE FROM attribute_mappings
     WHERE id = 9709
       AND supplier_attribute_id = 11834
       AND category_id IS NULL
       AND attribute_id = 627
       AND is_active
    """,
    # 3. NULL-safe uniqueness for supplier attribute mappings.
    "ALTER TABLE attribute_mappings DROP CONSTRAINT IF EXISTS uq_am_supplier_attr_cat",
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_am_supplier_attr_default
        ON attribute_mappings (supplier_attribute_id)
        WHERE category_id IS NULL
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_am_supplier_attr_category
        ON attribute_mappings (supplier_attribute_id, category_id)
        WHERE category_id IS NOT NULL
    """,
)

# Same asyncpg constraint applies to the rollback path.
DOWNGRADE_STATEMENTS = (
    "DROP INDEX IF EXISTS uq_am_supplier_attr_default",
    "DROP INDEX IF EXISTS uq_am_supplier_attr_category",
    """
    ALTER TABLE attribute_mappings
        ADD CONSTRAINT uq_am_supplier_attr_cat
        UNIQUE (supplier_attribute_id, category_id)
    """,
)

# Kept for readability/inspection and used by the regression tests: the
# statements joined back together, one per entry.
UPGRADE_SQL = "\n".join(s.strip() + ";" for s in UPGRADE_STATEMENTS)
DOWNGRADE_SQL = "\n".join(s.strip() + ";" for s in DOWNGRADE_STATEMENTS)


def _row_exists(bind, mapping_id: int, sa_id: int, category_id, attribute_id, active: bool) -> bool:
    """True when the mapping still has exactly the reviewed shape."""
    return bool(bind.execute(text("""
        SELECT 1 FROM attribute_mappings
         WHERE id = :mid AND supplier_attribute_id = :sa
           AND category_id IS NOT DISTINCT FROM :cat
           AND attribute_id IS NOT DISTINCT FROM :attr
           AND is_active = :active
    """), {"mid": mapping_id, "sa": sa_id, "cat": category_id,
           "attr": attribute_id, "active": active}).fetchone())


def _mapping_id(bind, mapping_id: int):
    row = bind.execute(text(
        "SELECT id FROM attribute_mappings WHERE id = :mid"), {"mid": mapping_id}).fetchone()
    return row[0] if row else None


def upgrade() -> None:
    bind = op.get_bind()

    # ── Pre-flight: verify every reviewed row BEFORE any change ────────────
    problems = []
    for mid, sa_id, cat_id, attr_id, active, _code, _name, why in APPROVED_DELETIONS:
        if not _row_exists(bind, mid, sa_id, cat_id, attr_id, active):
            problems.append(
                f"mapping {mid} (sa {sa_id} -> {attr_id}) is missing or has changed "
                f"shape; expected for: {why}")
    for mid in MUST_KEEP_IDS:
        if _mapping_id(bind, mid) is None:
            problems.append(f"mapping {mid} must be KEPT but is missing")

    # A duplicate (supplier_attribute_id, category_id) group would make the new
    # unique indexes fail. The approved deletions resolve some of them, so the
    # check must be evaluated AFTER accounting for the rows about to be deleted
    # — checking the pre-delete state would refuse forever.
    remaining = bind.execute(text("""
        SELECT supplier_attribute_id, COALESCE(category_id, -1) AS cat, count(*)
          FROM attribute_mappings
         WHERE id <> ALL(:deleted)
         GROUP BY supplier_attribute_id, COALESCE(category_id, -1)
        HAVING count(*) > 1
    """), {"deleted": [d[0] for d in APPROVED_DELETIONS]}).fetchall()
    for sa_id, cat_id, n in remaining:
        problems.append(
            f"supplier_attribute {sa_id} still has {n} mappings for category "
            f"{'NULL (supplier-wide)' if cat_id == -1 else cat_id}")

    if problems:
        raise RuntimeError(
            "058 upgrade refused BEFORE changing anything:\n  - "
            + "\n  - ".join(problems))

    # ── Apply ────────────────────────────────────────────────────────────
    # One op.execute() per statement: asyncpg refuses multi-command
    # prepared statements. All of it still runs inside Alembic's single
    # migration transaction, so any failure rolls the whole thing back.
    for statement in UPGRADE_STATEMENTS:
        op.execute(statement)

    # ── Post-verify: the deletions happened and the rows we keep survived ──
    for mid, *_rest in APPROVED_DELETIONS:
        if _mapping_id(bind, mid) is not None:
            raise RuntimeError(
                f"058 upgrade failed: mapping {mid} was not deleted.")
    for mid in MUST_KEEP_IDS:
        if _mapping_id(bind, mid) is None:
            raise RuntimeError(
                f"058 upgrade failed: mapping {mid} was deleted but must be kept.")

    dupes = bind.execute(text("""
        SELECT supplier_attribute_id, COALESCE(category_id, -1), count(*)
          FROM attribute_mappings
         GROUP BY supplier_attribute_id, COALESCE(category_id, -1)
        HAVING count(*) > 1
    """)).fetchall()
    if dupes:
        raise RuntimeError(
            "058 upgrade failed: duplicate (supplier_attribute_id, category_id) "
            f"mappings remain: {dupes}")


def downgrade() -> None:
    """Restore the NULL-unsafe constraint.

    Refuses BEFORE touching anything when duplicates exist, because the old
    constraint cannot represent them and dropping rows would destroy mappings.
    """
    bind = op.get_bind()
    dupes = bind.execute(text("""
        SELECT sa.supplier_name, am.id
          FROM attribute_mappings am
          JOIN supplier_attributes sa ON sa.id = am.supplier_attribute_id
         WHERE am.supplier_attribute_id IN (
               SELECT supplier_attribute_id FROM attribute_mappings
                GROUP BY supplier_attribute_id, category_id HAVING count(*) > 1)
         ORDER BY sa.supplier_name, am.id LIMIT 10
    """)).fetchall()
    if dupes:
        raise RuntimeError(
            "058 downgrade refused: duplicate (supplier_attribute_id, "
            "category_id) mappings exist and the old UNIQUE constraint cannot "
            f"represent them. Sample: {[(r[0], r[1]) for r in dupes]}. Keep the "
            "partial indexes."
        )
    for statement in DOWNGRADE_STATEMENTS:
        op.execute(statement)


# ── Reviewed deletions ─────────────────────────────────────────────────────
# (id, supplier_attribute_id, category_id, attribute_id, is_active,
#  supplier code, supplier attribute name, rationale)
APPROVED_DELETIONS = (
    # exact duplicates of the surviving mapping 9451
    (9654, 11532, None, 527, True, "dclink", "Матеріал",
     "exact duplicate of mapping 9451"),
    (9689, 11532, None, 527, True, "dclink", "Матеріал",
     "exact duplicate of mapping 9451"),
    # approved conflict resolutions
    (9710, 11680, None, 628, True, "dclink", "Напруга",
     "approved: keep 2649 (unmapped); 628 is empty, so this default is dropped"),
    (9709, 11834, None, 627, True, "dclink", "Потужність",
     "approved interim: keep 9501 -> 174 and its 42 value mappings; "
     "627 would strand 26/42 values and 128 products"),
)

# Rows that must survive untouched.
MUST_KEEP_IDS = (2649, 9451, 9501)
