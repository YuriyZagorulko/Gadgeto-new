"""078: Seed the own-catalogue supplier (Me) for admin-created products.

Not an import integration — no row in ``app.imports.registry``. Re-running is
a no-op when ``code = 'me'`` already exists.
"""

from alembic import op

revision: str = "078_me_supplier"
down_revision: str = "077_category_images"
branch_labels = None
depends_on = None

UPGRADE_SQL = """
INSERT INTO suppliers (code, name, enabled, created_at, updated_at) VALUES
    ('me', 'Me', TRUE, NOW(), NOW())
ON CONFLICT (code) DO NOTHING;
"""

DOWNGRADE_SQL = """
DELETE FROM suppliers WHERE code = 'me';
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)
