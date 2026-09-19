"""051: Merge Alembic heads into a single deployable head.

The repository had three concurrent branch heads created by parallel feature
work:

  * ``033_channel_export``            — branch off 032 (``ALTER TYPE syncruntype
                                       ADD VALUE 'EXPORT'``)
  * ``050_supplier_snapshot_overrides`` — tip of the 034 -> 050 main feature chain
  * ``028_product_reviews_moderation``  — branch off 041 (review moderation columns)

Alembic refuses ``alembic upgrade head`` when more than one head exists, so a
fresh/production database could not be upgraded deterministically.  This merge
revision depends on all three heads and becomes the sole ``head``, which makes
``alembic upgrade head`` unambiguous again.

This is a **no-op** migration: it adds no schema and changes no data.  It only
joins the heads so every prior migration is applied exactly once on a clean
database.  All three constituent branches are confirmed present and applied in
the existing database (see docs/MIGRATION_VERIFICATION.md and the Alembic audit
reports); this change is purely a topology fix for safe, deterministic deploys.
"""

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "051_merge_heads"
down_revision: Union[str, Sequence[str], None] = (
    "050_supplier_snapshot_overrides",
    "033_channel_export",
    "028_product_reviews_moderation",
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """No-op merge: unifies the three heads into a single upgrade path."""
    # Intentionally empty.  All schema work lives in the three heads above.
    op.get_bind()
    return


def downgrade() -> None:
    """No-op merge downgrade: branches remain individually downgradable."""
    return