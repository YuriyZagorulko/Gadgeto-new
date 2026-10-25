"""080: Royal Toys Rozetka outbound attribute and value mappings.

Payload: ``migrations/data/royaltoys/channel_mappings_080.json``
Built via ``migrations/data/royaltoys/build_channel_080_payload.py``.

Scope: categories accepted in migration 079 only. Exact name / enum matches on
Royal Toys product data; does not modify other suppliers or Prom.ua attrs
(Prom external attribute taxonomy is not loaded in this project).
"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import op

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from royaltoys.apply_080 import downgrade as rt_downgrade  # noqa: E402
from royaltoys.apply_080 import upgrade as rt_upgrade  # noqa: E402

revision: str = "080_royaltoys_channel_attr_values"
down_revision: str = "079_royaltoys_channel_mappings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    stats = rt_upgrade(conn)
    print("Royal Toys 080 channel attr/val:", stats)


def downgrade() -> None:
    conn = op.get_bind()
    stats = rt_downgrade(conn)
    print("Royal Toys 080 downgrade:", stats)
