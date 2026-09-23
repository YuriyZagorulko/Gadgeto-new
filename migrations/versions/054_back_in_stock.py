"""054: Create back_in_stock_subscriptions table for notification requests."""

from alembic import op
import sqlalchemy as sa

revision: str = "054_back_in_stock"
down_revision: str = "053_yugcontract_supplier"
branch_labels = None
depends_on = None


UPGRADE_SQL = """
CREATE TABLE IF NOT EXISTS back_in_stock_subscriptions (
    id SERIAL PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    email VARCHAR(255) NOT NULL,
    product_name VARCHAR(500),
    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    notified_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMP NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_back_in_stock_product_id
    ON back_in_stock_subscriptions(product_id);
CREATE INDEX IF NOT EXISTS ix_back_in_stock_notified_at
    ON back_in_stock_subscriptions(notified_at)
    WHERE notified_at IS NULL;
"""

DOWNGRADE_SQL = """
DROP TABLE IF EXISTS back_in_stock_subscriptions;
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)
