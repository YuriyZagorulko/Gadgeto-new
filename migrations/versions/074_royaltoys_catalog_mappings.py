"""074: Royal Toys Tier-1 catalog — dictionaries, internal taxonomy, inbound mappings.

Payload (stable keys, no local XML paths): ``migrations/data/royaltoys/*.json``
Built from finalized ``reports/royaltoys-mapping-audit/MIGRATION_DATA_MANIFEST.json``.

Includes:
  - stage-0 supplier dictionaries (386 categories, 175 attributes)
  - new internal categories + 346 category mappings (category_plan_validated_v3)
  - 26 new global attributes, 47 attribute mappings, value + normalization bundles

Does NOT run product import. Supplier row remains from 073 (enabled=FALSE).
Cross-attribute value «кругла» (Конструкція→Форма) is excluded — not supported by resolver.

Idempotent where unique constraints allow; conflicting existing targets abort with
``MigrationConflictError``.
"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import op

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from royaltoys.apply_074 import downgrade as rt_downgrade  # noqa: E402
from royaltoys.apply_074 import upgrade as rt_upgrade  # noqa: E402

revision: str = "074_royaltoys_catalog_mappings"
down_revision: str = "073_royaltoys_supplier"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    counts = rt_upgrade(conn)
    print("Royal Toys 074 upgrade:", counts)


def downgrade() -> None:
    conn = op.get_bind()
    rt_downgrade(conn)
    print("Royal Toys 074 downgrade complete (supplier row from 073 preserved)")
