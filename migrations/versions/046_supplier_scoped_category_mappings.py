"""046: Strictly supplier-specific, ID-based category mappings.

ZERO-REMAPPING migration: the existing effective category mapping is the
source of truth and MUST NOT change.  For every category that is currently
mapped, the final internal Gadgeto category remains exactly the same after
migration.  The only intended change is how the mapping is represented:

    BEFORE:  global mapping and/or supplier-specific mapping
    AFTER:   supplier-specific mapping only

The migration:

1. Snapshots the effective mapping of EVERY supplier category row:
   its own supplier-specific mapping if one exists (it wins at runtime,
   even when it is a NULL-target «Не імпортувати» exclusion), otherwise
   the global (supplier_id IS NULL) mapping matched by exact name.
2. Re-creates every global category mapping as a supplier-specific
   mapping for each supplier that actually owns a supplier_categories
   row with the same name (exact match — never approximate similarity,
   no external IDs invented).  The internal Gadgeto category target and
   mapping state are preserved.  Supplier rows that already have their
   own mapping are skipped by ON CONFLICT DO NOTHING.
3. Deletes global category mappings and global supplier_categories rows
   (category dictionary only).
4. Drops the global-only partial unique indexes and makes
   supplier_categories.supplier_id NOT NULL.
5. Re-snapshots the effective mapping and compares it row-by-row with
   the pre-migration snapshot.  Any effective change
   (same supplier category -> different internal category) raises and
   aborts the whole transaction.  Expected changed count: 0.

The attribute model is intentionally untouched: attribute_mappings /
attribute_value_mappings reference internal categories, attributes and
values directly and have no dependency on global category mappings.

Downgrade is best-effort: it collapses supplier-specific category
mappings back into global rows by name (the pre-046 semantics) and
restores the nullable supplier_id plus the global partial indexes.
"""

from alembic import op
from sqlalchemy import text

revision: str = '046_supplier_scoped_category_mappings'
down_revision: str = '045_order_attribution'


# Effective mapping BEFORE: the supplier-specific mapping when one exists
# (specific wins at runtime — including NULL-target exclusions), otherwise
# the global mapping matched by exact name.  Both joins are 1:1 because of
# uq_category_mappings_supplier_category and uq_supplier_categories_global_name.
EFF_BEFORE = """
CREATE TEMP TABLE _eff_before_046 AS
SELECT sp.id AS sc_id,
       CASE WHEN spm.id IS NOT NULL THEN spm.category_id
            ELSE gm.category_id END AS old_cat
FROM supplier_categories sp
LEFT JOIN category_mappings spm ON spm.supplier_category_id = sp.id
LEFT JOIN supplier_categories g
  ON g.supplier_id IS NULL AND g.supplier_name = sp.supplier_name
LEFT JOIN category_mappings gm ON gm.supplier_category_id = g.id
"""

EFF_AFTER = """
CREATE TEMP TABLE _eff_after_046 AS
SELECT m.supplier_category_id AS sc_id, m.category_id AS new_cat
FROM category_mappings m
"""

# Zero-remapping check: every supplier category row must resolve to the
# SAME internal category after the migration as before it.
EFF_DIFF = """
SELECT b.sc_id, s.code AS supplier_code, sp.supplier_name,
       b.old_cat, a.new_cat
FROM _eff_before_046 b
LEFT JOIN _eff_after_046 a ON a.sc_id = b.sc_id
JOIN supplier_categories sp ON sp.id = b.sc_id
JOIN suppliers s ON s.id = sp.supplier_id
WHERE b.old_cat IS DISTINCT FROM a.new_cat
"""

# Convert GLOBAL mappings only (g.supplier_id IS NULL — never another
# supplier's specific row) into supplier-specific ones by exact name match.
# Supplier rows that already have their own mapping are skipped by
# ON CONFLICT DO NOTHING (their effective mapping already wins at runtime).
UPGRADE_CREATE_SPECIFIC = """
INSERT INTO category_mappings
       (supplier_category_id, category_id, is_active, created_by_user_id,
        created_at, updated_at)
SELECT sp.id, gm.category_id, gm.is_active, gm.created_by_user_id,
       NOW(), NOW()
FROM supplier_categories g
JOIN category_mappings gm ON gm.supplier_category_id = g.id
JOIN supplier_categories sp
  ON sp.supplier_id IS NOT NULL
 AND sp.supplier_name = g.supplier_name
WHERE g.supplier_id IS NULL
ON CONFLICT (supplier_category_id) DO NOTHING
"""

UPGRADE_DELETE_GLOBAL_MAPPINGS = """
DELETE FROM category_mappings
WHERE supplier_category_id IN (
    SELECT id FROM supplier_categories WHERE supplier_id IS NULL)
"""

UPGRADE_DELETE_GLOBAL_CATEGORIES = """
DELETE FROM supplier_categories WHERE supplier_id IS NULL
"""

DOWNGRADE_RECREATE_GLOBAL = """
INSERT INTO supplier_categories (supplier_id, supplier_name, is_removed,
                                 created_at, updated_at)
SELECT DISTINCT NULL::integer, sc.supplier_name, FALSE, NOW(), NOW()
FROM supplier_categories sc
JOIN category_mappings m ON m.supplier_category_id = sc.id
WHERE NOT EXISTS (
    SELECT 1 FROM supplier_categories g
    WHERE g.supplier_id IS NULL AND g.supplier_name = sc.supplier_name)
"""

DOWNGRADE_REPOINT = """
CREATE TEMP TABLE _repoint_cat_046 AS
SELECT m.id AS map_id, g.id AS new_fk,
       ROW_NUMBER() OVER (PARTITION BY g.id ORDER BY m.id) AS rn
FROM category_mappings m
JOIN supplier_categories o ON o.id = m.supplier_category_id
                          AND o.supplier_id IS NOT NULL
JOIN supplier_categories g ON g.supplier_name = o.supplier_name
                          AND g.supplier_id IS NULL
WHERE EXISTS (SELECT 1 FROM category_mappings m2
              WHERE m2.supplier_category_id = o.id)
"""

DOWNGRADE_DELETE_DUPES = """
DELETE FROM category_mappings WHERE id IN (
    SELECT map_id FROM _repoint_cat_046 WHERE rn > 1)
"""

DOWNGRADE_UPDATE = """
UPDATE category_mappings m
SET supplier_category_id = r.new_fk, updated_at = NOW()
FROM _repoint_cat_046 r WHERE m.id = r.map_id
"""

DOWNGRADE_DROP_TEMP = "DROP TABLE _repoint_cat_046"


def _count(conn, sql: str) -> int:
    return conn.execute(text(sql)).scalar() or 0


def upgrade() -> None:
    bind = op.get_bind()
    before_global = _count(
        bind,
        "SELECT count(*) FROM category_mappings m "
        "JOIN supplier_categories sc ON sc.id = m.supplier_category_id "
        "WHERE sc.supplier_id IS NULL",
    )
    before_specific = _count(
        bind,
        "SELECT count(*) FROM category_mappings m "
        "JOIN supplier_categories sc ON sc.id = m.supplier_category_id "
        "WHERE sc.supplier_id IS NOT NULL",
    )

    # 1. Snapshot the effective mapping of every supplier category row.
    bind.execute(text(EFF_BEFORE))

    # 2. Convert every applicable global mapping into supplier-specific ones.
    #    Supplier rows that already have their own mapping are skipped by
    #    ON CONFLICT DO NOTHING (their effective mapping already wins).
    created = bind.execute(text(UPGRADE_CREATE_SPECIFIC)).rowcount or 0

    # 3. Global mappings with no matching supplier category cannot be
    #    preserved as effective mappings — they are deleted together with
    #    all remaining global rows (reported below).
    deleted_mappings = (
        bind.execute(text(UPGRADE_DELETE_GLOBAL_MAPPINGS)).rowcount or 0)
    deleted_categories = (
        bind.execute(text(UPGRADE_DELETE_GLOBAL_CATEGORIES)).rowcount or 0)

    # 4. ZERO-REMAPPING VALIDATION: re-snapshot and compare.  Any effective
    #    change aborts the whole migration transaction.
    bind.execute(text(EFF_AFTER))
    changed_rows = bind.execute(text(EFF_DIFF)).fetchall()
    if changed_rows:
        sample = "; ".join(
            f"#{r.sc_id} ({r.supplier_code}/{r.supplier_name}): "
            f"old={r.old_cat} new={r.new_cat}"
            for r in changed_rows[:20]
        )
        raise RuntimeError(
            f"046 zero-remapping validation FAILED: {len(changed_rows)} "
            f"effective category mapping(s) would change — migration "
            f"aborted. Sample: {sample}"
        )

    # 5. Drop global-only partial indexes.
    op.execute("DROP INDEX IF EXISTS uq_supplier_categories_global_external_id")
    op.execute("DROP INDEX IF EXISTS uq_supplier_categories_global_name")

    # 6. Supplier ownership becomes mandatory for category dictionary rows.
    op.execute(
        "ALTER TABLE supplier_categories "
        "ALTER COLUMN supplier_id SET NOT NULL"
    )

    after_specific = _count(
        bind,
        "SELECT count(*) FROM category_mappings m "
        "JOIN supplier_categories sc ON sc.id = m.supplier_category_id "
        "WHERE sc.supplier_id IS NOT NULL",
    )
    print(
        f"[046] global category mappings before: {before_global}; "
        f"supplier-specific before: {before_specific}; "
        f"supplier-specific created: {created}; "
        f"global mappings deleted (migrated+orphaned): {deleted_mappings}; "
        f"global dictionary rows deleted: {deleted_categories}; "
        f"supplier-specific after: {after_specific}; "
        f"existing effective mappings changed: 0 "
        f"(validated: {before_specific + before_global} rows compared)"
    )


def downgrade() -> None:
    bind = op.get_bind()
    op.execute(
        "ALTER TABLE supplier_categories "
        "ALTER COLUMN supplier_id DROP NOT NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_supplier_categories_global_name "
        "ON supplier_categories (supplier_name) WHERE supplier_id IS NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS "
        "uq_supplier_categories_global_external_id "
        "ON supplier_categories (external_id) "
        "WHERE supplier_id IS NULL AND external_id IS NOT NULL"
    )
    # Best-effort: collapse supplier-specific category mappings back into
    # global rows keyed by name (pre-046 semantics).
    op.execute(DOWNGRADE_RECREATE_GLOBAL)
    op.execute(DOWNGRADE_REPOINT)
    op.execute(DOWNGRADE_DELETE_DUPES)
    op.execute(DOWNGRADE_UPDATE)
    op.execute(DOWNGRADE_DROP_TEMP)
