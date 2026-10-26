"""087: Distinguish Prom marketplace portal categories from seller cabinet groups.

``channel_external_categories.taxonomy_kind``:
  * ``marketplace`` — YML ``categoryId`` / portal_category_id
  * ``seller_group`` — Public API ``GET /groups/list`` (cabinet groups)
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "087_prom_external_category_kind"
down_revision: str = "086_prom_category_remediation"
branch_labels = None
depends_on = None

PROM_CHANNEL_ID = 2


def upgrade() -> None:
    op.add_column(
        "channel_external_categories",
        sa.Column(
            "taxonomy_kind",
            sa.String(length=32),
            nullable=False,
            server_default="marketplace",
        ),
    )
    op.create_index(
        "ix_channel_ext_cat_taxonomy_kind",
        "channel_external_categories",
        ["channel_id", "taxonomy_kind"],
        unique=False,
    )
    conn = op.get_bind()
    # Seller cabinet groups from Public API (157597xxx) and the cabinet root.
    conn.execute(
        sa.text(
            """
            UPDATE channel_external_categories
               SET taxonomy_kind = 'seller_group'
             WHERE channel_id = :ch
               AND (
                    external_id LIKE '157597%'
                 OR external_id = '144117055'
               )
            """
        ),
        {"ch": PROM_CHANNEL_ID},
    )


def downgrade() -> None:
    op.drop_index("ix_channel_ext_cat_taxonomy_kind", table_name="channel_external_categories")
    op.drop_column("channel_external_categories", "taxonomy_kind")
