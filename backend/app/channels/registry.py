"""Single source of truth for what each export channel is CAPABLE of.

Gadgeto has two fundamentally different kinds of export channel and they need
different plumbing:

* **Push channels** (``rozetka``) — the store calls the marketplace's HTTP
  Seller API per product.  They implement
  :class:`~app.channels.base.ChannelAdapter`.
* **Feed channels** (``prom``, ``google``) — the store writes a file into the
  public static dir and the marketplace fetches it.  There is nothing to push
  and nothing to un-push, so they deliberately have NO adapter.

Why this module exists
----------------------
The export pipeline used to answer "may this channel sync?" with a single
question — ``get_adapter(code)`` — and report the answer as ``has_adapter``.
That made every FEED channel invisible even when its ``channels.is_enabled``
flag was TRUE, because a feed channel has no adapter by design:

* ``state.resolve_enabled_channels()`` filtered on ``has_adapter``, so the
  catalog-sync export phase silently skipped feed channels;
* the admin automation API filtered on the same flag, so a feed channel could
  not even be toggled on.

The capability question is therefore split into two honest questions:

* :func:`is_feed_channel` / :func:`is_push_channel` — *what kind* is it
* :func:`has_sync_capability` — *may it participate* in an export at all

and dispatch lives in :func:`get_feed_generator` / :func:`get_taxonomy_runner`.

No fake ``GoogleMerchantAdapter`` with a dozen ``NotImplementedError`` methods
was created: an adapter models push transport, and Google has none.  Adapters
stay strictly about transport (see :mod:`app.channels.base`).
"""

from __future__ import annotations

from typing import Any, Callable, Optional

#: Channels whose export is "write a feed file", not "call a marketplace API".
FEED_CHANNEL_CODES: frozenset[str] = frozenset({"prom", "google"})

#: Channels whose export pushes products to a marketplace HTTP API.
PUSH_CHANNEL_CODES: frozenset[str] = frozenset({"rozetka"})


def normalize_code(code: Optional[str]) -> str:
    return (code or "").strip().lower()


def is_feed_channel(code: Optional[str]) -> bool:
    """True when this channel exports by publishing a feed file."""
    return normalize_code(code) in FEED_CHANNEL_CODES


def is_push_channel(code: Optional[str]) -> bool:
    """True when this channel exports through a ``ChannelAdapter``."""
    code_n = normalize_code(code)
    if code_n in PUSH_CHANNEL_CODES:
        return True
    if is_feed_channel(code_n):
        return False
    # Unknown code: fall back to "does an adapter exist?".  A channel outside
    # both registries may still be syncable if a concrete adapter is present.
    from app.channels.base import get_adapter

    try:
        get_adapter(code_n)
    except Exception:
        return False
    return True


def has_sync_capability(code: Optional[str]) -> bool:
    """May this channel participate in an export at all?

    True for a feed channel (it has a generator) and for a push channel (it
    has an adapter).  This — not ``has_adapter`` — is what the export
    scheduler and the admin automation API must filter on.
    """
    if is_feed_channel(code):
        return True
    from app.channels.base import get_adapter

    try:
        get_adapter(normalize_code(code))
    except Exception:
        return False
    return True


def get_feed_generator(code: Optional[str]) -> Optional[Callable[..., dict]]:
    """Return the ``generate_feed`` callable for a feed channel.

    Imported lazily so a broken/absent channel package can never break the
    import of the pipeline itself.  Returns ``None`` for a non-feed channel or
    an unknown code, so callers can fail loudly instead of silently no-op'ing.
    """
    code_n = normalize_code(code)
    if code_n == "prom":
        from app.channels.prom.feed import generate_feed

        return generate_feed
    if code_n == "google":
        from app.channels.google.feed import generate_feed

        return generate_feed
    return None


def get_taxonomy_runner(code: Optional[str]) -> Optional[Callable[..., dict]]:
    """Return the taxonomy-refresh runner for a channel, or ``None``."""
    code_n = normalize_code(code)
    if code_n == "rozetka":
        from app.channels.rozetka.taxonomy_run import run_taxonomy_refresh

        return run_taxonomy_refresh
    if code_n == "prom":
        from app.channels.prom.taxonomy_run import run_prom_taxonomy_refresh

        return run_prom_taxonomy_refresh
    if code_n == "google":
        from app.channels.google.taxonomy import run_google_taxonomy_refresh

        return run_google_taxonomy_refresh
    return None


def channel_kind(code: Optional[str]) -> str:
    """``"feed"`` | ``"push"`` | ``"unknown"`` — for admin UIs and diagnostics."""
    if is_feed_channel(code):
        return "feed"
    if is_push_channel(code):
        return "push"
    return "unknown"


def describe_channels(channels: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Annotate channel rows with ``has_sync`` / ``channel_kind``.

    The admin API and the scheduler both consume the rows produced by
    ``state.list_channels()``; keeping the annotation here means they cannot
    drift apart again.
    """
    out: list[dict[str, Any]] = []
    for ch in channels:
        code = ch.get("code")
        out.append(
            {
                **ch,
                "has_sync": has_sync_capability(code),
                "channel_kind": channel_kind(code),
            }
        )
    return out


__all__ = [
    "FEED_CHANNEL_CODES",
    "PUSH_CHANNEL_CODES",
    "channel_kind",
    "describe_channels",
    "get_feed_generator",
    "get_taxonomy_runner",
    "has_sync_capability",
    "is_feed_channel",
    "is_push_channel",
    "normalize_code",
]
