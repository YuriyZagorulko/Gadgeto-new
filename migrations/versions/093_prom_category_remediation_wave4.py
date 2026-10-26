"""093: Prom category remediation wave 4 (denylist bucket fixes).

Payload: ``migrations/data/prom/category_remediation_093.json``
"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import op

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prom.apply_093 import downgrade as prom_downgrade  # noqa: E402
from prom.apply_093 import upgrade as prom_upgrade  # noqa: E402

revision: str = "093_prom_category_remediation_wave4"
down_revision: str = "092_prom_category_remediation_wave3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    stats = prom_upgrade(conn)
    print("Prom 093 category remediation wave 4:", stats)


def downgrade() -> None:
    conn = op.get_bind()
    stats = prom_downgrade(conn)
    print("Prom 093 remediation downgrade:", stats)
