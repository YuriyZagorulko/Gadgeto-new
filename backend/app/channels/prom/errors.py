"""Prom.ua channel error types."""
from __future__ import annotations

PROM_NOT_CONFIGURED_MESSAGE = "Prom.ua integration is not configured."


class PromNotConfiguredError(LookupError):
    """Raised when a Prom.ua operation is attempted while the integration is
    not configured (disabled or missing credentials)."""
    def __init__(self, message: str = PROM_NOT_CONFIGURED_MESSAGE):
        super().__init__(message)


class PromApiError(Exception):
    """Generic Prom.ua API error."""


class PromApiAuthError(PromApiError):
    """Raised when authentication fails (wrong / revoked token)."""


class PromApiRateLimitError(PromApiError):
    """Raised on HTTP 429 from Prom.ua."""


class PromApiTimeoutError(PromApiError):
    """Raised when a Prom.ua request or import-status poll times out."""


__all__ = [
    "PROM_NOT_CONFIGURED_MESSAGE",
    "PromNotConfiguredError",
    "PromApiError",
    "PromApiAuthError",
    "PromApiRateLimitError",
    "PromApiTimeoutError",
]
