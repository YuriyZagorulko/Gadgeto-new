"""086: Prom.ua category mapping remediation (high-confidence leaf targets only).

Payload: ``migrations/data/prom/category_remediation_086.json``

Does not refresh Prom taxonomy, change export gates, or overwrite accepted
``manual`` mappings to a different external category.
"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import op

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prom.apply_086 import downgrade as prom_downgrade  # noqa: E402
from prom.apply_086 import upgrade as prom_upgrade  # noqa: E402

revision: str = "086_prom_category_remediation"
down_revision: str = "085_royaltoys_bath_toys_rozetka"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    stats = prom_upgrade(conn)
    print("Prom 086 category remediation:", stats)


def downgrade() -> None:
    conn = op.get_bind()
    stats = prom_downgrade(conn)
    print("Prom 086 downgrade:", stats)
