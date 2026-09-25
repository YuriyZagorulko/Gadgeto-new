"""055: Formalize supplier category hierarchy metadata.

The live development database already has ``parent_external_id`` because the
BRAIN importer historically executed idempotent runtime DDL. This migration
makes the column part of the reproducible Alembic schema for fresh databases.
It does not create, update, or delete any supplier/category/mapping data.
"""

from alembic import op

revision: str = "055_erc_category_hierarchy"
down_revision: str = "054_back_in_stock"
branch_labels = None
depends_on = None


UPGRADE_SQL = """
ALTER TABLE supplier_categories
    ADD COLUMN IF NOT EXISTS parent_external_id TEXT;

CREATE INDEX IF NOT EXISTS ix_supplier_categories_parent_external_id
    ON supplier_categories(parent_external_id);
"""

# The column predates this migration in the live development database (BRAIN
# performs idempotent runtime DDL), so downgrade must not drop it.
DOWNGRADE_SQL = """
DROP INDEX IF EXISTS ix_supplier_categories_parent_external_id;
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)


