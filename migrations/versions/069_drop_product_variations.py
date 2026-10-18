"""069: Drop legacy product_variations table.

The WooCommerce-style ``product_variations`` table is replaced by product
variation groups (068). Apply only when the table is empty.
"""

from alembic import op

revision = "069_drop_product_variations"
down_revision = "068_product_variation_groups"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DROP TABLE IF EXISTS product_variations CASCADE")


def downgrade() -> None:
    op.execute(
        """
        CREATE TABLE product_variations (
            id SERIAL PRIMARY KEY,
            product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
            sku VARCHAR(255) NULL,
            attrs_json TEXT NOT NULL DEFAULT '{}',
            price INTEGER NULL,
            sale_price INTEGER NULL,
            stock_qty INTEGER NOT NULL DEFAULT 0,
            stock_status VARCHAR(50) NOT NULL DEFAULT 'in_stock',
            image_url VARCHAR(1000) NULL,
            barcode VARCHAR(64) NULL,
            supplier_sku VARCHAR(255) NULL,
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMP NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMP NOT NULL DEFAULT NOW()
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_product_variations_product "
        "ON product_variations(product_id)"
    )
