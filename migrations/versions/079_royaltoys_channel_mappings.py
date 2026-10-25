"""079: Royal Toys outbound channel category mappings (Rozetka + Prom.ua).

Payload: ``migrations/data/royaltoys/channel_mappings_079.json``
Generated via ``migrations/data/royaltoys/build_channel_079_payload.py``.

Inbound supplier mappings remain in 074–076. This revision only adds
``channel_category_mappings`` for categories with Royal Toys products where
Rozetka has an exact name match or an approved curated target. Prom mappings
follow only for book buckets, constructors, or categories with an accepted
Rozetka target (Prom taxonomy has coarse leisure/book classes).

Does not enable the supplier or run import.
"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import op

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from royaltoys.apply_079 import downgrade as rt_downgrade  # noqa: E402
from royaltoys.apply_079 import upgrade as rt_upgrade  # noqa: E402

revision: str = "079_royaltoys_channel_mappings"
down_revision: str = "078_me_supplier"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    stats = rt_upgrade(conn)
    print("Royal Toys 079 channel mappings:", stats)


def downgrade() -> None:
    conn = op.get_bind()
    stats = rt_downgrade(conn)
    print("Royal Toys 079 downgrade:", stats)
