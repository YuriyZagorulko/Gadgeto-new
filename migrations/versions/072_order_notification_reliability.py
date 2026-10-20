"""072: Durable outbox and delivery claims for order notifications.

Adds ``order_notification_outbox`` so a new-order notification survives a
failed Celery enqueue (e.g. Redis down). Extends
``order_notification_deliveries`` with ``status`` and lease timestamps for
atomic per-recipient claims.

Prepared only — NOT applied to staging/production without explicit approval.
"""

import json

from alembic import op

revision = "072_order_notification_reliability"
down_revision = "071_order_notification_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS order_notification_outbox (
            id SERIAL PRIMARY KEY,
            order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
            event_type VARCHAR(50) NOT NULL,
            status VARCHAR(20) NOT NULL DEFAULT 'pending',
            next_attempt_at TIMESTAMP NOT NULL DEFAULT NOW(),
            attempt_count INTEGER NOT NULL DEFAULT 0,
            last_error TEXT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMP NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_order_notification_outbox UNIQUE (order_id, event_type)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_order_notification_outbox_pending
            ON order_notification_outbox (status, next_attempt_at)
            WHERE status = 'pending'
        """
    )
    op.execute(
        """
        ALTER TABLE order_notification_deliveries
            ADD COLUMN IF NOT EXISTS status VARCHAR(20) NOT NULL DEFAULT 'sent'
        """
    )
    op.execute(
        """
        ALTER TABLE order_notification_deliveries
            ADD COLUMN IF NOT EXISTS claimed_at TIMESTAMP NULL
        """
    )
    op.execute(
        """
        ALTER TABLE order_notification_deliveries
            ADD COLUMN IF NOT EXISTS lease_expires_at TIMESTAMP NULL
        """
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE order_notification_deliveries DROP COLUMN IF EXISTS lease_expires_at"
    )
    op.execute(
        "ALTER TABLE order_notification_deliveries DROP COLUMN IF EXISTS claimed_at"
    )
    op.execute(
        "ALTER TABLE order_notification_deliveries DROP COLUMN IF EXISTS status"
    )
    op.execute("DROP INDEX IF EXISTS ix_order_notification_outbox_pending")
    op.execute("DROP TABLE IF EXISTS order_notification_outbox")
