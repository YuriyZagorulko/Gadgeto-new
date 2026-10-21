"""075: Ensure Royal Toys supplier row exists (idempotent, code-first).

Migration 073 seeds ``code = 'royaltoys'`` with ``id = 6`` when the slot is free.
074 requires that supplier row for catalog mappings. This revision is a safe
deploy guard: it creates the row only when missing and never overwrites an
existing supplier's name, enabled flag, or id.

If ``royaltoys`` is absent but ``id = 6`` is occupied by another supplier, upgrade
**aborts** — it must not create Royal Toys under a different id (that would
split 074 data still keyed to supplier_id 6).

Integration code MUST resolve Royal Toys by ``code``, not by numeric id alone.
"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import op

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from royaltoys.ensure_supplier_075 import upgrade as ensure_upgrade  # noqa: E402

revision: str = "075_royaltoys_supplier_ensure"
down_revision: str = "074_royaltoys_catalog_mappings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inserted = ensure_upgrade(conn)
    if inserted:
        print("075: inserted Royal Toys supplier (id=6, enabled=false)")
    else:
        print("075: Royal Toys supplier already present (no-op)")


def downgrade() -> None:
    # No-op: row may have been created by 073; do not delete shared system data.
    pass
