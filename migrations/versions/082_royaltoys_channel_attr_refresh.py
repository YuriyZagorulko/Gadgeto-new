"""082: Refresh Rozetka attr/value mappings for expanded RT category set.

Re-runs ``apply_080`` with updated ``channel_mappings_080.json`` (079+081
categories). Idempotent upsert; adds rows for newly mapped categories only.
"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import op

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from royaltoys.apply_080 import upgrade as attr_upgrade  # noqa: E402

revision: str = "082_royaltoys_channel_attr_refresh"
down_revision: str = "081_royaltoys_channel_mappings_supplement"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    print("Royal Toys 082 attr refresh:", attr_upgrade(conn))


def downgrade() -> None:
    pass  # 080 downgrade handles rt080_* removal if needed
