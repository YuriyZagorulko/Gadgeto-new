"""068: Product variation groups.

Adds two tables for grouping product variations:

- ``product_variation_groups`` — a named group with an optional main variant.
- ``product_variation_group_members`` — membership linking products to groups
  with sort order. A product can belong to at most one group
  (UNIQUE on ``product_id``).

``main_variant_id`` is the single source of truth for the main variant;
``is_main`` is not stored in the database and is derived in the API.

Prepared only — NOT applied to any database by this change.
"""

from alembic import op
import sqlalchemy as sa

revision = "068_product_variation_groups"
down_revision = "067_google_auth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "product_variation_groups",
        sa.Column("id", sa.Integer(), nullable=False, autoincrement=True),
        sa.Column("group_name", sa.String(length=255), nullable=False),
        sa.Column("main_variant_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(
            ["main_variant_id"],
            ["products.id"],
            name="fk_product_variation_groups_main_variant_id_products",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_product_variation_groups"),
    )
    op.create_index(
        "ix_product_variation_groups_main_variant_id",
        "product_variation_groups",
        ["main_variant_id"],
    )

    op.create_table(
        "product_variation_group_members",
        sa.Column("id", sa.Integer(), nullable=False, autoincrement=True),
        sa.Column("group_id", sa.Integer(), nullable=False),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["product_variation_groups.id"],
            name="fk_product_variation_group_members_group_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name="fk_product_variation_group_members_product_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_product_variation_group_members"),
        sa.UniqueConstraint(
            "product_id", name="uq_product_variation_group_members_product_id"
        ),
    )
    op.create_index(
        "ix_product_variation_group_members_group_id",
        "product_variation_group_members",
        ["group_id"],
    )
    op.create_index(
        "ix_product_variation_group_members_product_id",
        "product_variation_group_members",
        ["product_id"],
    )


def downgrade() -> None:
    op.drop_table("product_variation_group_members")
    op.drop_table("product_variation_groups")
