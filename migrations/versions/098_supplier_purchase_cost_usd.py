"""098: Supplier purchase cost in USD + append-only history.

Per supplier_products row (not products.purchase_cost): normalized USD cost,
feed source amount/currency, FX rate snapshot at import time, and history
without duplicate rows when nothing changed.
"""

from alembic import op
import sqlalchemy as sa

revision = "098_supplier_purchase_cost_usd"
down_revision = "097_product_variation_group_option_attribute"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "supplier_products",
        sa.Column("purchase_cost_usd", sa.Numeric(14, 4), nullable=True),
    )
    op.add_column(
        "supplier_products",
        sa.Column("source_purchase_amount", sa.Numeric(14, 4), nullable=True),
    )
    op.add_column(
        "supplier_products",
        sa.Column("source_purchase_currency", sa.String(3), nullable=True),
    )
    op.add_column(
        "supplier_products",
        sa.Column("purchase_usd_rate", sa.Numeric(14, 6), nullable=True),
    )
    op.add_column(
        "supplier_products",
        sa.Column(
            "purchase_cost_recorded_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )
    op.add_column(
        "supplier_products",
        sa.Column("purchase_cost_status", sa.String(20), nullable=True),
    )
    op.add_column(
        "supplier_products",
        sa.Column("purchase_cost_source", sa.String(64), nullable=True),
    )
    op.add_column(
        "supplier_products",
        sa.Column("purchase_cost_unconfirmed_reason", sa.String(64), nullable=True),
    )

    op.create_table(
        "supplier_product_purchase_cost_history",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "supplier_product_id",
            sa.Integer(),
            sa.ForeignKey("supplier_products.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("import_job_id", sa.Integer(), nullable=True),
        sa.Column("purchase_cost_usd", sa.Numeric(14, 4), nullable=True),
        sa.Column("source_purchase_amount", sa.Numeric(14, 4), nullable=True),
        sa.Column("source_purchase_currency", sa.String(3), nullable=True),
        sa.Column("purchase_usd_rate", sa.Numeric(14, 6), nullable=True),
        sa.Column("purchase_cost_status", sa.String(20), nullable=False),
        sa.Column("change_reason", sa.String(32), nullable=False),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_sp_purchase_cost_hist_supplier_product_id",
        "supplier_product_purchase_cost_history",
        ["supplier_product_id"],
    )
    op.create_index(
        "ix_sp_purchase_cost_hist_recorded_at",
        "supplier_product_purchase_cost_history",
        ["recorded_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_sp_purchase_cost_hist_recorded_at",
        table_name="supplier_product_purchase_cost_history",
    )
    op.drop_index(
        "ix_sp_purchase_cost_hist_supplier_product_id",
        table_name="supplier_product_purchase_cost_history",
    )
    op.drop_table("supplier_product_purchase_cost_history")
    op.drop_column("supplier_products", "purchase_cost_unconfirmed_reason")
    op.drop_column("supplier_products", "purchase_cost_source")
    op.drop_column("supplier_products", "purchase_cost_status")
    op.drop_column("supplier_products", "purchase_cost_recorded_at")
    op.drop_column("supplier_products", "purchase_usd_rate")
    op.drop_column("supplier_products", "source_purchase_currency")
    op.drop_column("supplier_products", "source_purchase_amount")
    op.drop_column("supplier_products", "purchase_cost_usd")
