"""076: Royal Toys inbound mapping supplement (packaging dims, weight param, deferred categories).

Adds supplier-scoped attribute/category mappings on top of migration 074.
Does not enable the supplier or run import.

Payload: ``migrations/data/royaltoys/supplement_076.json``
"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import op

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from royaltoys.apply_076 import downgrade as rt_downgrade  # noqa: E402
from royaltoys.apply_076 import upgrade as rt_upgrade  # noqa: E402

revision: str = "076_royaltoys_mapping_supplement"
down_revision: str = "075_royaltoys_supplier_ensure"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    stats = rt_upgrade(conn)
    print("Royal Toys 076 upgrade:", stats)


def downgrade() -> None:
    conn = op.get_bind()
    stats = rt_downgrade(conn)
    print("Royal Toys 076 downgrade:", stats)
