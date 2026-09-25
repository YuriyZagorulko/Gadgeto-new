"""056: Allow duplicate supplier NAMES for external-ID suppliers (Tier-1 rule).

Architectural rule
------------------
For any supplier entity whose API exposes a stable external identifier, the
identity is ``(supplier_id, external_id)``.  The name is NOT an identity and
must never substitute for a missing/present external ID.

Problem
-------
Migration 014 created ``uq_*_scope_name`` = UNIQUE (supplier_id, supplier_name)
as the ORIGINAL identity, before ``external_id`` existed.  Migration 044 later
introduced the real identity ``uq_*_scope_external_id`` but deliberately left
the older name index untouched.  The two now conflict: a supplier that
legitimately reuses one name for two different external IDs cannot store both
rows.  BRAIN has 99 such duplicate-name groups and works around it by rewriting
the displayed name to "«Назва [ext_id]»", which corrupts the source name shown
in the admin mapping UI.

Change
------
Scope every name-uniqueness index to rows that have NO external ID:

    UNIQUE (supplier_id, supplier_name)            WHERE external_id IS NULL
    UNIQUE (supplier_attribute_id, supplier_value) WHERE external_id IS NULL

Result:
* ID-bearing rows are identified ONLY by (supplier_id, external_id) -- which
  stays unique -- so duplicate names are allowed and map independently.
* ID-less rows (legacy name-based feeds, admin-created rows) keep full
  name-based duplicate protection: there the name IS the identity.
* True duplicate records remain impossible: re-syncing the same source row
  upserts onto the same (supplier_id, external_id).

Mapping stays unambiguous: category_mappings / attribute_mappings /
attribute_value_mappings are UNIQUE on their supplier-side key, so each source
row owns exactly one mapping, and MappingResolver resolves categories strictly
by external ID.

Safety
------
No rows are inserted, updated or deleted, and no mapping is rewritten.  Creating
the replacement indexes cannot fail: the previous full unique indexes guarantee
no duplicates exist today, and a subset of a unique set is unique.
"""

from alembic import op
from sqlalchemy import text

revision: str = "056_supplier_identity_id_first"
down_revision: str = "055_erc_category_hierarchy"
branch_labels = None
depends_on = None


UPGRADE_SQL = """
-- Categories ---------------------------------------------------------------
DROP INDEX IF EXISTS uq_supplier_categories_scope_name;
CREATE UNIQUE INDEX IF NOT EXISTS uq_supplier_categories_scope_name
    ON supplier_categories (supplier_id, supplier_name)
    WHERE external_id IS NULL;

-- Supplier attributes ------------------------------------------------------
DROP INDEX IF EXISTS uq_supplier_attributes_scope_name;
CREATE UNIQUE INDEX IF NOT EXISTS uq_supplier_attributes_scope_name
    ON supplier_attributes (supplier_id, supplier_name)
    WHERE external_id IS NULL;

-- Supplier attribute values ------------------------------------------------
DROP INDEX IF EXISTS uq_supplier_attr_values_scope;
CREATE UNIQUE INDEX IF NOT EXISTS uq_supplier_attr_values_scope
    ON supplier_attribute_values (supplier_attribute_id, supplier_value)
    WHERE external_id IS NULL;
"""


_DUPLICATE_CHECKS = (
    ("categories", """SELECT s.code, sc.supplier_name, count(*)
                       FROM supplier_categories sc
                       JOIN suppliers s ON s.id = sc.supplier_id
                       GROUP BY s.code, sc.supplier_name
                      HAVING count(*) > 1 LIMIT 10"""),
    ("attributes", """SELECT s.code, sa.supplier_name, count(*)
                       FROM supplier_attributes sa
                       JOIN suppliers s ON s.id = sa.supplier_id
                       GROUP BY s.code, sa.supplier_name
                      HAVING count(*) > 1 LIMIT 10"""),
    ("values", """SELECT s.code, sav.supplier_value, count(*)
                       FROM supplier_attribute_values sav
                       JOIN supplier_attributes sa ON sa.id = sav.supplier_attribute_id
                       JOIN suppliers s ON s.id = sa.supplier_id
                       GROUP BY s.code, sav.supplier_value
                      HAVING count(*) > 1 LIMIT 10"""),
)


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Restore the name-unique-everywhere indexes.

    Refuses loudly BEFORE touching anything when duplicate names now exist,
    because the old indexes cannot represent them.  Collapsing those rows would
    merge genuinely different source entities, so a hard failure is the correct
    outcome -- never a silent data loss.
    """
    bind = op.get_bind()
    found = []
    for label, sql in _DUPLICATE_CHECKS:
        for code, name, n in bind.execute(text(sql)).fetchall():
            found.append(f"{label}:{code}/«{name}» x{n}")
    if found:
        raise RuntimeError(
            "056 downgrade refused: duplicate supplier names now exist among "
            "external-ID rows and the old UNIQUE name indexes cannot represent "
            f"them. Sample: {'; '.join(found[:10])}. Keep the new partial "
            "indexes or resolve the duplicates on the source side."
        )
    op.execute("DROP INDEX IF EXISTS uq_supplier_categories_scope_name")
    op.execute("CREATE UNIQUE INDEX uq_supplier_categories_scope_name "
               "ON supplier_categories (supplier_id, supplier_name)")
    op.execute("DROP INDEX IF EXISTS uq_supplier_attributes_scope_name")
    op.execute("CREATE UNIQUE INDEX uq_supplier_attributes_scope_name "
               "ON supplier_attributes (supplier_id, supplier_name)")
    op.execute("DROP INDEX IF EXISTS uq_supplier_attr_values_scope")
    op.execute("CREATE UNIQUE INDEX uq_supplier_attr_values_scope "
               "ON supplier_attribute_values (supplier_attribute_id, supplier_value)")

