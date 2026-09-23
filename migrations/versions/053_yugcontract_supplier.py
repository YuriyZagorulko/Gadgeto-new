"""053: Seed YUGCONTRACT as the fifth fixed system supplier (supplier_id=5).

Suppliers are SYSTEM DATA created automatically by idempotent migrations —
never by an administrator (see 012_system_suppliers, 043_brain_supplier,
052_erc_supplier).

YUGCONTRACT is seeded with an EXPLICIT ``id = 5`` because the inbound
(Tier 1) isolation model, the mapping documentation and the supplier
dictionary tables reference ``supplier_id = 5`` by number.

``enabled = TRUE``: the YUGCONTRACT API integration is implemented
(``app.imports.yugcontract.YUGContractImporter``) and ready to participate
in catalog syncs.  An administrator may disable it via Admin → Automation.

Purely additive and idempotent: re-running is a no-op; no existing supplier,
mapping, dictionary or catalog row is modified.
"""

from alembic import op

revision: str = "053_yugcontract_supplier"
down_revision: str = "052_erc_supplier"
branch_labels = None
depends_on = None

UPGRADE_SQL = """
INSERT INTO suppliers (id, code, name, enabled, created_at, updated_at) VALUES
    (5, 'yugcontract', 'YUGCONTRACT', TRUE, NOW(), NOW())
ON CONFLICT DO NOTHING;
"""

# An explicit-id insert does not advance the sequence: keep it ahead of MAX(id)
# so the next sequence-assigned supplier insert cannot collide with id = 5.
SEQUENCE_SQL = """
SELECT setval('suppliers_id_seq',
              GREATEST(COALESCE((SELECT MAX(id) FROM suppliers), 1), 5));
"""

DOWNGRADE_SQL = """
DELETE FROM suppliers WHERE code = 'yugcontract';
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)
    op.execute(SEQUENCE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)