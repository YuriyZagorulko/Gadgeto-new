"""Marketplace ORDER sync Celery task.

Registered for manual / programmatic dispatch only.  This module is
deliberately NOT referenced from ``build_beat_schedule()``: an order sync is a
pull of marketplace data, not part of the catalogue import/export cycle, and
``.cline/skills/automation-pipeline`` forbids adding per-channel crons.  The
future admin "Оновити статистику" action is the intended trigger.

The engine itself lives in ``app.channels.orders_run`` and is also callable
directly (``sync_channel_orders``) from an admin endpoint via
``run_in_executor`` -- this task is a thin, optional wrapper.
"""

from __future__ import annotations

import logging

from app.tasks.celery_app import celery_app

logger = logging.getLogger("tasks.channel_orders")


@celery_app.task(bind=True, name="app.tasks.channel_orders.sync_marketplace_orders",
                 max_retries=2, default_retry_delay=60)
def task_sync_marketplace_orders(self, channel_code: str, user_id: int = 0) -> dict:
    """Sync orders for ONE marketplace channel.

    Retries only when the run could not be finalised at all; a run that ended
    FAILED or PARTIAL is a real, recorded outcome and is returned as-is rather
    than retried, so a persistently broken credential does not loop.
    """
    from app.channels.orders_run import OrderSyncRunBusy, sync_channel_orders

    try:
        result = sync_channel_orders(channel_code, user_id or None)
    except OrderSyncRunBusy as exc:
        # Another run holds the channel; that is a normal, expected outcome.
        return {"channel": channel_code, "status": "SKIPPED", "reason": str(exc)}
    except Exception as exc:  # noqa: BLE001 - transient infra failure may be retried
        logger.exception("Order sync task failed for %s", channel_code)
        raise self.retry(exc=exc)
    logger.info("Marketplace order sync finished: %s", result.get("status"))
    return result


__all__ = ["task_sync_marketplace_orders"]
