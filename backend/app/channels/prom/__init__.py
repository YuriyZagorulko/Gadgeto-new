"""Prom.ua marketplace adapter package."""

from app.channels.prom.client import (
    PROM_API_BASE,
    PromApiClient,
    PromApiError,
    PromApiAuthError,
    _CHUNK_SIZE,
    is_prom_configured,
    is_prom_enabled,
)
from app.channels.prom.errors import (
    PROM_NOT_CONFIGURED_MESSAGE,
    PromNotConfiguredError,
)
from app.channels.prom.feed import generate_feed, FEED_PATH, FEED_URL_PATH
from app.channels.prom.sync import sync_changed_stock
from app.channels.prom.orders import import_orders
from app.channels.prom.taxonomy import PromTaxonomyService
from app.channels.prom.category_matcher import run_auto_match

__all__ = [
    "PROM_API_BASE",
    "PromApiClient",
    "PromApiError",
    "PromApiAuthError",
    "_CHUNK_SIZE",
    "is_prom_configured",
    "is_prom_enabled",
    "PROM_NOT_CONFIGURED_MESSAGE",
    "PromNotConfiguredError",
    "generate_feed",
    "FEED_PATH",
    "FEED_URL_PATH",
    "sync_changed_stock",
    "import_orders",
]
