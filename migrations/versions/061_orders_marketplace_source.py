"""061: Marketplace order source + idempotency + lifecycle timestamps.

Adds to ``orders``:

  channel_code       enum(orderchannel) NOT NULL DEFAULT 'website'
                    -- the canonical order-source discriminator.  Replaces the
                       implicit "GDT-*/PROM-*" number-prefix convention.
  external_order_id  varchar(100) NULL
                    -- the marketplace's own order id.  NULL for website orders
                       (the site is the only system of record for them).
  paid_at            timestamp NULL
  delivered_at       timestamp NULL
                    -- set ONLY when the marketplace actually exposes those
                       instants.  Never inferred from a status name.

Idempotency: a PARTIAL unique index on (channel_code, external_order_id)
WHERE external_order_id IS NOT NULL.  Marketplace rows therefore upsert onto
themselves, while website rows (NULL external id) are untouched and
unconstrained -- ``orders_number_key`` already guarantees their uniqueness.

``ALTER TYPE ... ADD VALUE`` is used for the new ``syncruntype`` value
following the exact precedent of migration 033 (no-op downgrade: PostgreSQL
cannot cheaply drop an enum value).

Backfill: the new column carries ``server_default='website'``, so every one of
the 18 pre-existing rows is backfilled to 'website' by PostgreSQL itself.  No
business state (status, totals, timestamps) is modified.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "061_orders_marketplace_source"
down_revision: str = "060_decode_yug_html_entities"
branch_labels = None
depends_on = None


#: Values mirror ``channels.code`` for the marketplace channels; 'website' is
#: the site itself and is intentionally NOT a row in ``channels``.
ORDER_CHANNEL_VALUES = ("website", "prom", "rozetka")

_orderchannel = postgresql.ENUM(
    *ORDER_CHANNEL_VALUES, name="orderchannel", create_type=False
)


def upgrade() -> None:
    _orderchannel.create(op.get_bind(), checkfirst=True)

    op.add_column(
        "orders",
        sa.Column(
            "channel_code",
            _orderchannel,
            nullable=False,
            server_default="website",
        ),
    )
    op.add_column(
        "orders", sa.Column("external_order_id", sa.String(length=100), nullable=True)
    )
    op.add_column("orders", sa.Column("paid_at", sa.DateTime(), nullable=True))
    op.add_column("orders", sa.Column("delivered_at", sa.DateTime(), nullable=True))

    # Idempotency for marketplace syncs.  NULL external_order_id (every website
    # order) is excluded by the predicate, so this constrains nothing there.
    op.create_index(
        "uq_orders_channel_external",
        "orders",
        ["channel_code", "external_order_id"],
        unique=True,
        postgresql_where=sa.text("external_order_id IS NOT NULL"),
    )

    # Analytics access pattern: filter by channel + sale status, then bucket by
    # time.  Serving a future dashboard means reading this index, not seq-scans.
    op.create_index(
        "ix_orders_channel_status_created",
        "orders",
        ["channel_code", "status", "created_at"],
        unique=False,
    )

    # Keep the marketplace's own product/listing id on the line so an unmapped
    # item is still auditable (and remappable later without re-syncing).
    op.add_column(
        "order_items",
        sa.Column("external_product_id", sa.String(length=255), nullable=True),
    )
    # No index: external_product_id is only ever read together with its
    # order_items row (like channel_listings.rz_item_id in migration 049), never
    # queried in isolation.

    # A marketplace order sync is a pull job, tracked exactly like a taxonomy or
    # export run.  NOT scheduled by Celery Beat (see .cline/skills/
    # automation-pipeline): it is triggered on demand.
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE syncruntype ADD VALUE IF NOT EXISTS 'ORDERS'")


def downgrade() -> None:
    op.drop_index("ix_orders_channel_status_created", table_name="orders")
    op.drop_index("uq_orders_channel_external", table_name="orders")
    op.drop_column("order_items", "external_product_id")
    op.drop_column("orders", "delivered_at")
    op.drop_column("orders", "paid_at")
    op.drop_column("orders", "external_order_id")
    op.drop_column("orders", "channel_code")
    # The orderchannel type and the syncruntype 'ORDERS' value are intentionally
    # left in place: dropping an enum type/value requires a table rewrite and
    # PostgreSQL cannot remove an enum value at all.
