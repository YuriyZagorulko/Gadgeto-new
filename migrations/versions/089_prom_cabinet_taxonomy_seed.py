"""089: Seed full Prom.ua marketplace categories from cabinet XLS export.

Payload: ``migrations/data/prom/portal_categories_cabinet.json``
(generated via ``backend/scripts/prom_cabinet_taxonomy_export.py``).

Legacy short ids from migration 088 are retained; this revision adds the
official portal leaf ids used in YML ``categoryId``.
"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import op

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prom.apply_089 import downgrade as prom_downgrade  # noqa: E402
from prom.apply_089 import upgrade as prom_upgrade  # noqa: E402

revision: str = "089_prom_cabinet_taxonomy_seed"
down_revision: str = "088_prom_portal_taxonomy_seed"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    stats = prom_upgrade(conn)
    print("Prom 089 cabinet taxonomy seed:", stats)


def downgrade() -> None:
    conn = op.get_bind()
    stats = prom_downgrade(conn)
    print("Prom 089 cabinet seed downgrade:", stats)
