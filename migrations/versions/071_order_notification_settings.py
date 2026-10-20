"""071: Order admin notification settings and delivery idempotency.

Seeds ``notification_settings`` in the existing ``settings`` table (JSON:
event toggles + recipient list). Adds ``order_notification_deliveries`` so
Celery retries do not send duplicate emails to the same recipient for the
same order/event.

Prepared only — NOT applied to staging/production without explicit approval.
"""

import json

from alembic import op

revision = "071_order_notification_settings"
down_revision = "070_orders_city_name"
branch_labels = None
depends_on = None

_DEFAULT_JSON = json.dumps(
    {"events": {"new_order": {"enabled": False}}, "recipients": []},
    ensure_ascii=False,
)

UPGRADE_SQL = """
CREATE TABLE IF NOT EXISTS order_notification_deliveries (
    id SERIAL PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    event_type VARCHAR(50) NOT NULL,
    recipient_email VARCHAR(255) NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMP NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_order_notification_delivery
        UNIQUE (order_id, event_type, recipient_email)
);

CREATE INDEX IF NOT EXISTS ix_order_notification_deliveries_order_id
    ON order_notification_deliveries (order_id);
"""

DOWNGRADE_SQL = """
DROP INDEX IF EXISTS ix_order_notification_deliveries_order_id;
DROP TABLE IF EXISTS order_notification_deliveries;
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)
    escaped = _DEFAULT_JSON.replace("'", "''")
    op.execute(
        f"INSERT INTO settings (key, value, is_secret, created_at, updated_at)"
        f" VALUES ('notification_settings', '{escaped}', FALSE, NOW(), NOW())"
        f" ON CONFLICT (key) DO NOTHING"
    )


def downgrade() -> None:
    op.execute("DELETE FROM settings WHERE key = 'notification_settings'")
    op.execute(DOWNGRADE_SQL)
