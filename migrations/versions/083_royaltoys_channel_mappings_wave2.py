"""083: Royal Toys outbound categories wave 2 + legacy Roz category remediation.

Payload: ``migrations/data/royaltoys/channel_mappings_083.json``
Remediates orphan Roz ids (e.g. legacy ``80249`` on puzzles/coloring).
"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import op

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from royaltoys.apply_083 import downgrade as rt_downgrade  # noqa: E402
from royaltoys.apply_083 import upgrade as rt_upgrade  # noqa: E402

revision: str = "083_royaltoys_channel_mappings_wave2"
down_revision: str = "082_royaltoys_channel_attr_refresh"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    print("Royal Toys 083 wave2:", rt_upgrade(conn))


def downgrade() -> None:
    conn = op.get_bind()
    print("Royal Toys 083 downgrade:", rt_downgrade(conn))
