"""073: Seed Royal Toys as the sixth fixed system supplier (supplier_id=6).

Suppliers are SYSTEM DATA created automatically by idempotent migrations —
never by an administrator (see 012_system_suppliers, 043_brain_supplier,
052_erc_supplier, 053_yugcontract_supplier).

Royal Toys is seeded with an EXPLICIT ``id = 6`` so inbound (Tier 1) isolation,
mapping documentation and supplier dictionary tables can reference
``supplier_id = 6`` by number.

``enabled = FALSE``: the integration must be verified (credentials, browser
export, XML mapping) before an administrator enables it via Admin → Automation.

Purely additive and idempotent: re-running is a no-op; no existing supplier,
mapping, dictionary or catalog row is modified.
"""

from alembic import op

revision: str = "073_royaltoys_supplier"
down_revision: str = "072_order_notification_reliability"
branch_labels = None
depends_on = None

UPGRADE_SQL = """
INSERT INTO suppliers (id, code, name, enabled, created_at, updated_at) VALUES
    (6, 'royaltoys', 'Royal Toys', FALSE, NOW(), NOW())
ON CONFLICT DO NOTHING;
"""

SEQUENCE_SQL = """
SELECT setval('suppliers_id_seq',
              GREATEST(COALESCE((SELECT MAX(id) FROM suppliers), 1), 6));
"""

DOWNGRADE_SQL = """
DELETE FROM suppliers WHERE code = 'royaltoys';
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)
    op.execute(SEQUENCE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)
