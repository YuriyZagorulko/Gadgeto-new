"""Prom.ua Celery tasks for catalog automation.

Periodic tasks: generate YML feed, sync orders, push stock updates.
"""

import asyncio
import logging

from app.tasks.celery_app import celery_app

logger = logging.getLogger("tasks.prom")


@celery_app.task(bind=True, name="app.tasks.prom.generate_prom_feed",
                 max_retries=2, default_retry_delay=60)
def task_generate_prom_feed(self):
    """Generate the Prom.ua YML feed (synchronous XML generation)."""
    from app.channels.prom.feed import generate_feed
    try:
        result = generate_feed()
        logger.info("Prom.ua feed generated: %s", result)
        return result
    except Exception as exc:
        logger.exception("Prom.ua feed generation failed")
        raise self.retry(exc=exc)


@celery_app.task(bind=True, name="app.tasks.prom.sync_prom_orders",
                 max_retries=2, default_retry_delay=60)
def task_sync_prom_orders(self):
    """Import new orders from Prom.ua (async wrapper)."""
    try:
        result = asyncio.run(_do_sync_orders())
        logger.info("Prom.ua orders synced: %s", result)
        return result
    except Exception as exc:
        logger.exception("Prom.ua order sync failed")
        raise self.retry(exc=exc)


async def _do_sync_orders() -> dict:
    """Internal async runner for order sync."""
    from app.channels.prom.orders import import_orders
    return await import_orders()


@celery_app.task(bind=True, name="app.tasks.prom.push_prom_stock_updates",
                 max_retries=2, default_retry_delay=60)
def task_push_prom_stock_updates_bulk(self):
    """Push changed prices/stock to Prom.ua (async wrapper)."""
    try:
        result = asyncio.run(_do_push_stock())
        logger.info("Prom.ua stock updates pushed: %s", result)
        return result
    except Exception as exc:
        logger.exception("Prom.ua stock push failed")
        raise self.retry(exc=exc)


async def _do_push_stock() -> dict:
    """Internal async runner for stock sync."""
    from app.channels.prom.sync import sync_changed_stock
    return await sync_changed_stock()
