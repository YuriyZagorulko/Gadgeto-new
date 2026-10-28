"""095: Fix Me Rozetka Excel product prices (UAH → kopecks) and catalog visibility for cable groups.

Payload reference: ``migrations/data/me/rozetka_excel_094.json``
Logic: ``migrations/me/apply_095.py``
"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import op

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from me.apply_095 import downgrade as me_downgrade  # noqa: E402
from me.apply_095 import upgrade as me_upgrade  # noqa: E402

revision: str = "095_me_rozetka_price_and_variations"
down_revision: str = "094_me_rozetka_excel_products"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    stats = me_upgrade(conn)
    print("Me 095 price & variation visibility:", stats)


def downgrade() -> None:
    conn = op.get_bind()
    stats = me_downgrade(conn)
    print("Me 095 downgrade:", stats)
