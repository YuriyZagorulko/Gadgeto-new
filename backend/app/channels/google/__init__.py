"""Google Merchant Center export channel.

A PULL/feed channel: Gadgeto writes an RSS 2.0 document with Google's ``g:``
namespace and Merchant Center fetches it on a schedule.  There is no push API,
so this package deliberately has NO :class:`~app.channels.base.ChannelAdapter`
— see :mod:`app.channels.registry` for why the capability question is split
from "has an adapter".

Module map:

* :mod:`app.channels.google.text`      — HTML flattening, XML hygiene, GTIN checks
* :mod:`app.channels.google.model`     — Google's field vocabulary (pure)
* :mod:`app.channels.google.validation` — item validation in the shared issue shape
* :mod:`app.channels.google.export`    — batched reads from the current catalogue
* :mod:`app.channels.google.feed`      — RSS 2.0 writer + atomic publish
* :mod:`app.channels.google.taxonomy`  — static Google Product Taxonomy import
"""

from app.channels.google.feed import (
    FEED_FILENAME,
    FEED_PATH,
    FEED_URL_PATH,
    generate_feed,
)
from app.channels.google.model import (
    GOOGLE_CONTENT_NS,
    GOOGLE_NS,
    availability_for,
    build_item,
    price_text,
)
from app.channels.google.validation import validate_item

__all__ = [
    "FEED_FILENAME",
    "FEED_PATH",
    "FEED_URL_PATH",
    "GOOGLE_CONTENT_NS",
    "GOOGLE_NS",
    "availability_for",
    "build_item",
    "generate_feed",
    "price_text",
    "validate_item",
]
