"""090: Prom category remediation to official cabinet portal category ids.

Payload: ``migrations/data/prom/category_remediation_090.json``
(generated via ``backend/scripts/prom_category_remediation_propose.py``).

Requires migration 089 (full cabinet taxonomy). Does not overwrite accepted
``manual`` mappings to a different external category.
"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import op

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prom.apply_090 import downgrade as prom_downgrade  # noqa: E402
from prom.apply_090 import upgrade as prom_upgrade  # noqa: E402

revision: str = "090_prom_category_remediation_cabinet"
down_revision: str = "089_prom_cabinet_taxonomy_seed"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    stats = prom_upgrade(conn)
    print("Prom 090 category remediation:", stats)


def downgrade() -> None:
    conn = op.get_bind()
    stats = prom_downgrade(conn)
    print("Prom 090 remediation downgrade:", stats)
