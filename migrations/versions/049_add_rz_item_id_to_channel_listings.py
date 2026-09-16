"""049: Add rz_item_id column to channel_listings.

Stores the Rozetka marketplace-side identifier (rz_item_id) separately
from the generic external_id so that commercial operations (price/stock
update via PUT /items/mass-update which requires rz_item_id) can use it
even when external_id still holds the original item_id.

Existing records get rz_item_id = NULL; it is gradually populated by
resolve_external_ref() during normal exports — no backfill required.
"""
from alembic import op
import sqlalchemy as sa

revision: str = "049_add_rz_item_id_to_channel_listings"
down_revision: str = "048_remove_internal_is_global"


def upgrade() -> None:
    op.add_column(
        "channel_listings",
        sa.Column("rz_item_id", sa.String(length=255), nullable=True),
    )
    # No separate index: rz_item_id is always looked up through the listing
    # row (via channel_id + product_id or external_id), never queried in
    # isolation.  The existing ix_channel_listings_external_id index and
    # the uq_channel_listing unique constraint already cover all access
    # patterns.


def downgrade() -> None:
    op.drop_column("channel_listings", "rz_item_id")