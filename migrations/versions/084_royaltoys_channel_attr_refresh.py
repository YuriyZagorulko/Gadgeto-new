"""084: Refresh Rozetka attr/value mappings after 083 category wave."""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import op

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from royaltoys.apply_080 import upgrade as attr_upgrade  # noqa: E402

revision: str = "084_royaltoys_channel_attr_refresh"
down_revision: str = "083_royaltoys_channel_mappings_wave2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    print("Royal Toys 084 attr refresh:", attr_upgrade(conn))


def downgrade() -> None:
    pass
