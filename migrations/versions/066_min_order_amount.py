"""066: Seed the min_order_amount shop setting.

Adds the key-value row ``min_order_amount`` (UAH, string) to the existing
``settings`` table. The default ``'0'`` disables the restriction, so no
behaviour changes until an admin sets a value. No schema changes.

Prepared only — NOT applied to any database by this change.
"""

from alembic import op

revision = "066_min_order_amount"
down_revision = "065_product_image_storage"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ON CONFLICT keeps the migration idempotent for databases where the row
    # was already created manually. created_at/updated_at are NOT NULL without
    # a server default (see 006_carts_imports), so they are supplied explicitly
    # — same pattern as app/imports/pricing_service.py and app/tasks/state.py.
    op.execute(
        "INSERT INTO settings (key, value, is_secret, created_at, updated_at)"
        " VALUES ('min_order_amount', '0', FALSE, NOW(), NOW())"
        " ON CONFLICT (key) DO NOTHING"
    )


def downgrade() -> None:
    op.execute("DELETE FROM settings WHERE key = 'min_order_amount'")