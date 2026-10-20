"""Durable outbox + delivery claims for new-order admin notifications."""
from __future__ import annotations

import logging
from typing import Any

from app.services.notification_settings import EVENT_NEW_ORDER
from app.core.db_connect import managed_cursor

logger = logging.getLogger(__name__)

OUTBOX_PENDING = "pending"
OUTBOX_COMPLETED = "completed"
OUTBOX_SKIPPED = "skipped"

DELIVERY_SENT = "sent"
DELIVERY_PENDING = "pending"
DELIVERY_FAILED = "failed"

DEFAULT_LEASE_SECONDS = 900
MIN_RETRY_SECONDS = 300
MAX_RETRY_SECONDS = 3600
MAX_OUTBOX_ATTEMPTS = 200


def register_new_order_outbox(cur, order_id: int) -> None:
    """Persist intent to notify after the order row exists (autocommit-safe)."""
    cur.execute(
        """
        INSERT INTO order_notification_outbox
            (order_id, event_type, status, next_attempt_at, attempt_count,
             created_at, updated_at)
        VALUES (%s, %s, %s, NOW(), 0, NOW(), NOW())
        ON CONFLICT (order_id, event_type) DO NOTHING
        """,
        (order_id, EVENT_NEW_ORDER, OUTBOX_PENDING),
    )


def _schedule_outbox_retry(order_id: int, error: str, delay_seconds: int | None = None) -> None:
    with managed_cursor() as cur:
        cur.execute(
            """
            SELECT attempt_count FROM order_notification_outbox
            WHERE order_id = %s AND event_type = %s AND status = %s
            """,
            (order_id, EVENT_NEW_ORDER, OUTBOX_PENDING),
        )
        row = cur.fetchone()
        if not row:
            return
        attempts = int(row["attempt_count"]) + 1
        if delay_seconds is None:
            delay_seconds = min(
                MAX_RETRY_SECONDS,
                max(MIN_RETRY_SECONDS, MIN_RETRY_SECONDS * (2 ** min(attempts, 6))),
            )
        if attempts >= MAX_OUTBOX_ATTEMPTS:
            logger.error(
                "Order notification outbox for order %s exceeded %s attempts; "
                "backing off 24h. Last error: %s",
                order_id,
                MAX_OUTBOX_ATTEMPTS,
                error,
            )
            delay_seconds = 86400
        cur.execute(
            """
            UPDATE order_notification_outbox
            SET next_attempt_at = NOW() + (%s || ' seconds')::interval,
                attempt_count = %s,
                last_error = %s,
                updated_at = NOW()
            WHERE order_id = %s AND event_type = %s AND status = %s
            """,
            (delay_seconds, attempts, error[:2000], order_id, EVENT_NEW_ORDER, OUTBOX_PENDING),
        )


def enqueue_new_order_notification(order_id: int) -> bool:
    """Best-effort Celery enqueue; outbox stays pending on failure."""
    try:
        from app.tasks.order_notifications import send_new_order_notifications

        send_new_order_notifications.delay(order_id)
        return True
    except Exception as exc:
        logger.exception("Failed to enqueue new-order notification for order %s", order_id)
        _schedule_outbox_retry(order_id, str(exc))
        return False


def mark_outbox_terminal(order_id: int, status: str) -> None:
    with managed_cursor() as cur:
        cur.execute(
            """
            UPDATE order_notification_outbox
            SET status = %s, updated_at = NOW(), last_error = NULL
            WHERE order_id = %s AND event_type = %s
            """,
            (status, order_id, EVENT_NEW_ORDER),
        )


def try_claim_delivery(
    cur,
    order_id: int,
    event_type: str,
    recipient: str,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
) -> bool:
    """Atomically acquire send rights for one recipient (no HTTP inside)."""
    cur.execute(
        """
        INSERT INTO order_notification_deliveries
            (order_id, event_type, recipient_email, status,
             claimed_at, lease_expires_at, created_at, updated_at)
        VALUES (%s, %s, %s, %s, NOW(),
                NOW() + (%s || ' seconds')::interval, NOW(), NOW())
        ON CONFLICT (order_id, event_type, recipient_email) DO NOTHING
        RETURNING id
        """,
        (order_id, event_type, recipient, DELIVERY_PENDING, lease_seconds),
    )
    if cur.fetchone():
        return True

    cur.execute(
        """
        SELECT status, lease_expires_at FROM order_notification_deliveries
        WHERE order_id = %s AND event_type = %s AND recipient_email = %s
        """,
        (order_id, event_type, recipient),
    )
    row = cur.fetchone()
    if not row or row["status"] == DELIVERY_SENT:
        return False

    cur.execute(
        """
        UPDATE order_notification_deliveries
        SET status = %s,
            claimed_at = NOW(),
            lease_expires_at = NOW() + (%s || ' seconds')::interval,
            updated_at = NOW()
        WHERE order_id = %s AND event_type = %s AND recipient_email = %s
          AND status <> %s
          AND (
                status = %s
                OR lease_expires_at IS NULL
                OR lease_expires_at < NOW()
              )
        RETURNING id
        """,
        (
            DELIVERY_PENDING,
            lease_seconds,
            order_id,
            event_type,
            recipient,
            DELIVERY_SENT,
            DELIVERY_FAILED,
        ),
    )
    return cur.fetchone() is not None


def mark_delivery_sent(cur, order_id: int, event_type: str, recipient: str) -> None:
    cur.execute(
        """
        UPDATE order_notification_deliveries
        SET status = %s,
            lease_expires_at = NULL,
            updated_at = NOW()
        WHERE order_id = %s AND event_type = %s AND recipient_email = %s
        """,
        (DELIVERY_SENT, order_id, event_type, recipient),
    )


def mark_delivery_failed(cur, order_id: int, event_type: str, recipient: str) -> None:
    cur.execute(
        """
        UPDATE order_notification_deliveries
        SET status = %s,
            lease_expires_at = NULL,
            updated_at = NOW()
        WHERE order_id = %s AND event_type = %s AND recipient_email = %s
        """,
        (DELIVERY_FAILED, order_id, event_type, recipient),
    )


def all_recipients_sent(cur, order_id: int, event_type: str, recipients: list[str]) -> bool:
    if not recipients:
        return True
    cur.execute(
        """
        SELECT recipient_email FROM order_notification_deliveries
        WHERE order_id = %s AND event_type = %s AND status = %s
        """,
        (order_id, event_type, DELIVERY_SENT),
    )
    sent = {r["recipient_email"] for r in cur.fetchall()}
    return all(email in sent for email in recipients)


def reconcile_pending_outbox(limit: int = 50) -> dict[str, Any]:
    """Beat entry: re-enqueue or nudge stuck pending outbox rows."""
    with managed_cursor() as cur:
        cur.execute(
            """
            SELECT order_id, attempt_count FROM order_notification_outbox
            WHERE status = %s AND next_attempt_at <= NOW()
            ORDER BY next_attempt_at ASC
            LIMIT %s
            """,
            (OUTBOX_PENDING, limit),
        )
        rows = cur.fetchall()

    enqueued = 0
    for row in rows:
        order_id = row["order_id"]
        if enqueue_new_order_notification(order_id):
            enqueued += 1
    return {"scanned": len(rows), "enqueued": enqueued}
