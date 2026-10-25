"""085: Royal Toys — confirmed Rozetka mapping for bath/swim baby toys.

Payload: ``migrations/data/royaltoys/channel_mappings_085.json``
Single tier-A category: ``rt-іграшки-для-ванної-та-купання-малюків`` → Roz ``4631200``.
"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import op

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from royaltoys.apply_085 import downgrade as rt_downgrade  # noqa: E402
from royaltoys.apply_085 import upgrade as rt_upgrade  # noqa: E402

revision: str = "085_royaltoys_bath_toys_rozetka"
down_revision: str = "084_royaltoys_channel_attr_refresh"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    print("Royal Toys 085:", rt_upgrade(conn))


def downgrade() -> None:
    conn = op.get_bind()
    print("Royal Toys 085 downgrade:", rt_downgrade(conn))
