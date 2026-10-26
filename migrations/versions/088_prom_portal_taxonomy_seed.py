"""088: Seed Prom.ua marketplace portal categories (YML categoryId targets).

Payload: ``migrations/data/prom/portal_categories_seed.json``

Does not import seller cabinet groups (see ``PromTaxonomyService`` +
``taxonomy_kind = seller_group``).
"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import op

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prom.apply_088 import downgrade as prom_downgrade  # noqa: E402
from prom.apply_088 import upgrade as prom_upgrade  # noqa: E402

revision: str = "088_prom_portal_taxonomy_seed"
down_revision: str = "087_prom_external_category_kind"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    stats = prom_upgrade(conn)
    print("Prom 088 portal taxonomy seed:", stats)


def downgrade() -> None:
    conn = op.get_bind()
    stats = prom_downgrade(conn)
    print("Prom 088 portal seed downgrade:", stats)
