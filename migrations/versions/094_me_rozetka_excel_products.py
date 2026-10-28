"""094: Seed own-catalogue (Me) products from Rozetka Excel export.

Payload: ``migrations/data/me/rozetka_excel_094.json``

Creates 18 products (7 hubs, 5 mice/keyboard, 6 cables) with two HDMI
variation groups. Idempotent on ``(supplier_id, supplier_sku)`` for supplier Me.
"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import op

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from me.apply_094 import downgrade as me_downgrade  # noqa: E402
from me.apply_094 import upgrade as me_upgrade  # noqa: E402

revision: str = "094_me_rozetka_excel_products"
down_revision: str = "093_prom_category_remediation_wave4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    stats = me_upgrade(conn)
    print("Me 094 Rozetka Excel products:", stats)


def downgrade() -> None:
    conn = op.get_bind()
    stats = me_downgrade(conn)
    print("Me 094 downgrade:", stats)
