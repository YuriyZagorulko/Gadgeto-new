"""096: Product attributes for Me Rozetka Excel import (18 SKUs).

Payload: ``migrations/data/me/rozetka_excel_096_attributes.json``
Logic: ``migrations/me/apply_096.py``

Sources: Excel column ``Стан`` and explicit tokens in ``Назва товару`` only.
"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import op

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from me.apply_096 import downgrade as me_downgrade  # noqa: E402
from me.apply_096 import upgrade as me_upgrade  # noqa: E402

revision: str = "096_me_rozetka_excel_attributes"
down_revision: str = "095_me_rozetka_price_and_variations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    stats = me_upgrade(conn)
    print("Me 096 Rozetka Excel attributes:", stats)


def downgrade() -> None:
    conn = op.get_bind()
    stats = me_downgrade(conn)
    print("Me 096 attributes downgrade:", stats)
