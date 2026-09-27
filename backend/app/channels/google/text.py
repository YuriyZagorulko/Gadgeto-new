"""Text hygiene for the Google Merchant feed.

Pure functions, no I/O — every rule here is unit-testable and deterministic.

Why this module is separate
---------------------------
Two independent problems have to be solved before a supplier string may go
into an XML feed, and neither is handled by ``xml.etree``:

1. **Supplier HTML.**  ``products.description`` arrives from IT-Link / DC-Link /
   BRAIN / ERC / YUGCONTRACT as HTML fragments (``<p>``, ``<br>``,
   ``<strong>``…).  Google wants plain text.  Shipping the raw markup is how a
   feed gets rejected for "invalid description".

2. **Characters XML 1.0 cannot represent.**  ``ElementTree`` escapes ``&``,
   ``<`` and ``>`` for us, but control characters such as ``\\x0c`` or
   ``\\x08`` are *illegal* in an XML document at any escaping level: they make
   the whole file unparseable, so the feed is rejected wholesale.  Real
   supplier feeds do contain them, so they are stripped explicitly.

GTIN validation lives here too because "only emit a GTIN when the catalogue
really has one" is a text-level contract: a value is only accepted when its
check digit proves it is a genuine EAN/UPC/GTIN and not a supplier SKU.
"""

from __future__ import annotations

import html as _html
import re
from typing import Optional

#: XML 1.0 legal character range.  Tab (0x09), LF (0x0A) and CR (0x0D) are the
#: only control characters a document may contain.
_XML_ILLEGAL = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]")

#: A tag, a comment, a CDATA section, a doctype or a processing instruction.
_HTML_TAG = re.compile(
    r"<!--.*?-->"
    r"|<!\[CDATA\[.*?\]\]>"
    r"|<\?.*?\?>"
    r"|<!DOCTYPE[^>]*>"
    r"|</?[a-zA-Z][^>]*>",
    re.DOTALL,
)

#: Block-level tags that should become a line break so paragraphs survive
#: flattening as separate sentences instead of running together.
_HTML_BREAK = re.compile(
    r"(?i)<\s*br\s*/?\s*>|</\s*(p|div|li|tr|h[1-6]|ul|ol|table|section|article)\s*>"
)

_WS = re.compile(r"\s+")

#: Zero-width / bidirectional / BOM characters that are legal in XML but break
#: Google's field matching.  Replaced with nothing (not a space) so that a
#: value which was only split by them is rejoined correctly.
_INVISIBLE = (
    "\u200b"  # zero width space
    "\u200c"  # zero width non-joiner
    "\u200d"  # zero width joiner
    "\u2060"  # word joiner
    "\ufeff"  # BOM / zero width no-break space
    "\u00ad"  # soft hyphen
    "\u202a\u202b\u202c\u202d\u202e"  # bidi embedding/override
    "\u200e\u200f"  # bidi marks
)


def clean_xml_text(value: Optional[str]) -> str:
    """Make a string safe to place in an XML text node.

    Strips characters XML 1.0 cannot represent and normalises whitespace.
    ``ElementTree`` performs the ``&`` / ``<`` / ``>`` escaping, so nothing
    here escapes anything — double-escaping would corrupt the value.
    """
    if not value:
        return ""
    text = _XML_ILLEGAL.sub("", str(value))
    # Invisible characters survive XML but break Google's field matching.
    # Each is written as an explicit escape on purpose: a literal copy of
    # them in source is easy to lose, and an empty-string replace() silently
    # inserts a space between EVERY character.
    for invisible in _INVISIBLE:
        text = text.replace(invisible, "")
    return _WS.sub(" ", text).strip()


def strip_html(value: Optional[str]) -> str:
    """Flatten an HTML fragment to plain text.

    Block-level tags become a single space, every other tag is removed, HTML
    entities are decoded (``&amp;`` -> ``&``, and so on) and the result is run
    through :func:`clean_xml_text`.  A value that is already plain text is
    returned unchanged apart from whitespace normalisation, so this is safe to
    apply unconditionally.
    """
    if not value:
        return ""
    text = str(value)
    text = _HTML_BREAK.sub(" ", text)
    text = _HTML_TAG.sub("", text)
    text = _html.unescape(text)
    return clean_xml_text(text)


def truncate(value: str, limit: int) -> str:
    """Trim to ``limit`` characters without cutting a word in half."""
    if limit <= 0:
        return ""
    text = value.strip()
    if len(text) <= limit:
        return text
    clipped = text[:limit].rstrip()
    # Drop the trailing partial word, but never return an empty string.
    if " " in clipped:
        head, _, _ = clipped.rpartition(" ")
        if len(head) >= limit * 0.6:
            return head.rstrip(" ,;:-–—")
    return clipped


# ── GTIN ────────────────────────────────────────────────────────────────────

#: EAN-8, UPC-A (12), EAN-13 and GTIN-14.
_GTIN_RE = re.compile(r"^(?:\d{8}|\d{12,14})$")


def normalize_gtin(value: Optional[str]) -> Optional[str]:
    """Return a verified GTIN string, or ``None`` when there is not one.

    A value only survives when it is digits-only, 8/12/13/14 long, AND its
    check digit is correct.  This is the mechanism that keeps the feed honest:
    a supplier SKU, an internal id or an empty column can never be published
    as ``<g:gtin>`` because none of them passes the checksum.  The catalogue
    currently stores no valid barcodes at all, so this returns ``None`` for
    every product and the feed falls back to ``<g:identifier_exists>NO</…>``.
    """
    if not value:
        return None
    digits = re.sub(r"[\s-]+", "", str(value))
    if not digits.isdigit() or not _GTIN_RE.match(digits):
        return None
    return digits if _has_valid_check_digit(digits) else None


def _has_valid_check_digit(digits: str) -> bool:
    """GS1 mod-10 check-digit verification."""
    body, check = digits[:-1], digits[-1]
    total = 0
    # Weights alternate 3,1,3,1... from the rightmost body digit.
    for index, char in enumerate(reversed(body)):
        weight = 3 if index % 2 == 0 else 1
        total += int(char) * weight
    return str((10 - (total % 10)) % 10) == check


__all__ = [
    "clean_xml_text",
    "normalize_gtin",
    "strip_html",
    "truncate",
]
