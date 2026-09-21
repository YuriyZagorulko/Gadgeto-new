"""052: Seed ERC as the fourth fixed system supplier (supplier_id=4).

Suppliers are SYSTEM DATA created automatically by idempotent migrations —
never by an administrator (see 012_system_suppliers, 043_brain_supplier).

ERC is seeded with an EXPLICIT ``id = 4`` because the inbound (Tier 1)
isolation model, the mapping documentation (.cursor/rules/catalog_mapping.mdc)
and the supplier dictionary tables reference ``supplier_id = 4`` by number.

``enabled = FALSE``: the ERC API integration does not exist yet
(``app.imports.erc.ERCImporter`` is a scaffold), so ERC must not participate in
automated catalog syncs nor in "import all enabled suppliers".  An
administrator enables it explicitly (Admin → Automation) once the integration
is live — this migration is never edited afterwards.

Purely additive and idempotent: re-running is a no-op; no existing supplier,
mapping, dictionary or catalog row is modified.
"""

from alembic import op

revision: str = "052_erc_supplier"
down_revision: str = "051_merge_heads"
branch_labels = None
depends_on = None

UPGRADE_SQL = """
INSERT INTO suppliers (id, code, name, enabled, created_at, updated_at) VALUES
    (4, 'erc', 'ERC', FALSE, NOW(), NOW())
ON CONFLICT DO NOTHING;
"""

# An explicit-id insert does not advance the sequence: keep it ahead of MAX(id)
# so the next sequence-assigned supplier insert cannot collide with id = 4.
SEQUENCE_SQL = """
SELECT setval('suppliers_id_seq',
              GREATEST(COALESCE((SELECT MAX(id) FROM suppliers), 1), 4));
"""

DOWNGRADE_SQL = """
DELETE FROM suppliers WHERE code = 'erc';
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)
    op.execute(SEQUENCE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)
