"""097: Configurable variant option attribute on product variation groups.

Adds ``option_attribute_id`` (nullable FK → ``attributes.id``). When NULL,
storefront keeps legacy behaviour (label from length attribute 179).
"""

from alembic import op
import sqlalchemy as sa

revision = "097_product_variation_group_option_attribute"
down_revision = "096_me_rozetka_excel_attributes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "product_variation_groups",
        sa.Column("option_attribute_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        "fk_product_variation_groups_option_attribute_id",
        "product_variation_groups",
        "attributes",
        ["option_attribute_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_product_variation_groups_option_attribute_id",
        "product_variation_groups",
        ["option_attribute_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_product_variation_groups_option_attribute_id",
        table_name="product_variation_groups",
    )
    op.drop_constraint(
        "fk_product_variation_groups_option_attribute_id",
        "product_variation_groups",
        type_="foreignkey",
    )
    op.drop_column("product_variation_groups", "option_attribute_id")
