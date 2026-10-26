"""091: Prom category remediation wave 2 (cabinet portal ids, high confidence).

Payload: ``migrations/data/prom/category_remediation_091.json``

Targets legacy short ids (1011/1012/2035/2002/2020) and gapfill parents
with per–internal-category cabinet leaves. Does not overwrite accepted
``manual`` mappings.
"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import op

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prom.apply_091 import downgrade as prom_downgrade  # noqa: E402
from prom.apply_091 import upgrade as prom_upgrade  # noqa: E402

revision: str = "091_prom_category_remediation_wave2"
down_revision: str = "090_prom_category_remediation_cabinet"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    stats = prom_upgrade(conn)
    print("Prom 091 category remediation wave 2:", stats)


def downgrade() -> None:
    conn = op.get_bind()
    stats = prom_downgrade(conn)
    print("Prom 091 remediation downgrade:", stats)
