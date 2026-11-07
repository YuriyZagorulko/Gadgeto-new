"""099: Storefront search events for the admin search report.

Creates an empty append-only table. No catalog rows are read or written.
The storefront inserts one row per executed search; nothing else writes it.
CREATE TABLE takes a brief lock on the catalog only long enough to register
the new relation, so it does not need the import/export pipeline to be idle.

Downgrade drops the table and every collected search event.
"""

from alembic import op
import sqlalchemy as sa

revision = "099_search_events"
down_revision = "098_supplier_purchase_cost_usd"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "search_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("query_text", sa.String(length=200), nullable=False),
        sa.Column("query_normalized", sa.String(length=200), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_search_events_created_at",
        "search_events",
        ["created_at"],
    )
    op.create_index(
        "ix_search_events_normalized_created",
        "search_events",
        ["query_normalized", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_search_events_normalized_created", table_name="search_events")
    op.drop_index("ix_search_events_created_at", table_name="search_events")
    op.drop_table("search_events")
