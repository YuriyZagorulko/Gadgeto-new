"""Celery task: admin email notifications for new website orders."""
from __future__ import annotations

import logging

from app.core.config import settings
from app.core.db_connect import managed_cursor
from app.services.email import send_new_order_admin_email
from app.services.notification_outbox import (
    OUTBOX_COMPLETED,
    OUTBOX_SKIPPED,
    all_recipients_sent,
    enqueue_new_order_notification,
    mark_delivery_failed,
    mark_delivery_sent,
    mark_outbox_terminal,
    try_claim_delivery,
)
from app.services.notification_settings import (
    EVENT_NEW_ORDER,
    is_new_order_notification_enabled,
    read_notification_settings,
)
from app.tasks.celery_app import celery_app

logger = logging.getLogger("tasks.order_notifications")


def _admin_order_url(order_id: int) -> str:
    base = (settings.ADMIN_URL or "http://localhost:3001").strip().rstrip("/")
    if not base:
        base = "http://localhost:3001"
    return f"{base}/orders/{order_id}"


def run_new_order_notifications(order_id: int) -> dict:
    """Load order data and send new-order emails (sync — runs in Celery worker)."""
    with managed_cursor() as cur:
        cfg = read_notification_settings(cur)
        if not is_new_order_notification_enabled(cfg):
            mark_outbox_terminal(order_id, OUTBOX_SKIPPED)
            return {"status": "skipped", "reason": "disabled"}
        recipients = list(cfg.get("recipients") or [])
        if not recipients:
            mark_outbox_terminal(order_id, OUTBOX_SKIPPED)
            return {"status": "skipped", "reason": "no_recipients"}

        cur.execute("SELECT * FROM orders WHERE id = %s", (order_id,))
        order = cur.fetchone()
        if not order:
            return {"status": "skipped", "reason": "order_not_found"}

        cur.execute(
            """
            SELECT product_name, product_sku, qty, price, total
            FROM order_items WHERE order_id = %s ORDER BY id
            """,
            (order_id,),
        )
        items = cur.fetchall()

        if all_recipients_sent(cur, order_id, EVENT_NEW_ORDER, recipients):
            mark_outbox_terminal(order_id, OUTBOX_COMPLETED)
            return {"status": "ok", "sent": 0, "reason": "already_complete"}

    admin_url = _admin_order_url(order_id)
    sent = 0
    skipped_claim = 0
    pending_failures = 0

    for recipient in recipients:
        with managed_cursor() as cur:
            if not try_claim_delivery(cur, order_id, EVENT_NEW_ORDER, recipient):
                skipped_claim += 1
                continue

        ok = send_new_order_admin_email(
            to_email=recipient,
            order=dict(order),
            items=[dict(i) for i in items],
            admin_order_url=admin_url,
        )
        with managed_cursor() as cur:
            if ok:
                mark_delivery_sent(cur, order_id, EVENT_NEW_ORDER, recipient)
                sent += 1
            else:
                mark_delivery_failed(cur, order_id, EVENT_NEW_ORDER, recipient)
                pending_failures += 1

    with managed_cursor() as cur:
        if pending_failures == 0 and all_recipients_sent(
            cur, order_id, EVENT_NEW_ORDER, recipients
        ):
            mark_outbox_terminal(order_id, OUTBOX_COMPLETED)

    if pending_failures:
        raise RuntimeError(
            f"new order notification partially failed for order {order_id} "
            f"({pending_failures} recipient(s))"
        )
    return {"status": "ok", "sent": sent, "skipped_claim": skipped_claim}


@celery_app.task(
    bind=True,
    name="app.tasks.order_notifications.send_new_order_notifications",
    max_retries=3,
    default_retry_delay=60,
)
def send_new_order_notifications(self, order_id: int) -> dict:
    try:
        return run_new_order_notifications(order_id)
    except Exception as exc:
        logger.exception("New order notification task failed for order %s", order_id)
        raise self.retry(exc=exc)


@celery_app.task(
    name="app.tasks.order_notifications.reconcile_pending_order_notifications",
)
def reconcile_pending_order_notifications() -> dict:
    from app.services.notification_outbox import reconcile_pending_outbox

    return reconcile_pending_outbox()


__all__ = [
    "send_new_order_notifications",
    "run_new_order_notifications",
    "reconcile_pending_order_notifications",
]
