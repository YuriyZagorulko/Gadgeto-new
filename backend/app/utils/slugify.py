"""
Single source of truth for URL slug generation.

Why this module exists
----------------------
The project previously had ten independent ``slugify`` implementations spread
across ``app/imports/``, ``app/api/admin/`` and one-off ``scripts/``. They
disagreed with each other, and two of them were outright broken:

    scripts/ins_child.py, scripts/insert_all_children.py
        re.sub(r"[^a-z0-9а-я\\s-]", "", s)

``а-я`` is the code-point range U+0430..U+044F, which does **not** contain the
Ukrainian letters ``і`` (U+0456), ``ї`` (U+0457), ``є`` (U+0454) or ``ґ``
(U+0491), nor capital ``І`` (U+0406). Those characters were therefore silently
*deleted* instead of transliterated, producing unreadable slugs such as
``аксесуари-до-навушникв`` — a character-level corruption that reached the live
sitemap.

All slug generation must go through this module so that the same input always
produces the same output, project-wide.

Transliteration convention
--------------------------
Ukrainian romanisation:

    а→a  б→b  в→v  г→h  ґ→g  д→d  е→e  є→ye  ж→zh  з→z
    и→y  і→i  ї→yi  й→y  к→k  л→l  м→m  н→n  о→o  п→p
    р→r  с→s  т→t  у→u  ф→f  х→kh  ц→ts  ч→ch  ш→sh  щ→shch
    ь→""  ъ→""  ю→yu  я→ya

The Russian letters ``ё``/``ы``/``э``/``ъ`` are included so mixed
Russian/Ukrainian supplier names degrade gracefully rather than losing
characters. Characters outside the table become word separators (collapsed to
a single hyphen), never silently dropped — except apostrophes and the soft
sign, which are removed without introducing a hyphen
(``Краса та здоров'я`` → ``krasa-ta-zdorovya``, one word, not ``zdorov-ya``).

Note: ``python-slugify`` is a project dependency but is deliberately NOT used
here. It transliterates ``и→i``/``я→ia`` (``smartfoni``, ``periferiia``), which
contradicts the convention above and would make category URLs inconsistent with
each other.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Callable, Iterable

#: Ordered Cyrillic → Latin mapping. The order is irrelevant for correctness
#: (keys are single characters) but the table is written in natural alphabet
#: order so it is easy to audit.
CYRILLIC_TRANSLIT: dict[str, str] = {
    # Ukrainian + Russian lowercase
    "а": "a",  "б": "b",  "в": "v",  "г": "h",  "ґ": "g",  "д": "d",
    "е": "e",  "є": "ye", "ж": "zh", "з": "z",  "и": "y",  "і": "i",
    "ї": "yi", "й": "y",  "к": "k",  "л": "l",  "м": "m",  "н": "n",
    "о": "o",  "п": "p",  "р": "r",  "с": "s",  "т": "t",  "у": "u",
    "ф": "f",  "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ь": "",   "ъ": "",   "ю": "yu", "я": "ya",
    "ё": "e",  "ы": "y",  "э": "e",
    # Uppercase forms mapped explicitly so the table is total over the
    # Cyrillic block, independent of Unicode case-mapping rules.
    "А": "a",  "Б": "b",  "В": "v",  "Г": "h",  "Ґ": "g",  "Д": "d",
    "Е": "e",  "Є": "ye", "Ж": "zh", "З": "z",  "И": "y",  "І": "i",
    "Ї": "yi", "Й": "y",  "К": "k",  "Л": "l",  "М": "m",  "Н": "n",
    "О": "o",  "П": "p",  "Р": "r",  "С": "s",  "Т": "t",  "У": "u",
    "Ф": "f",  "Х": "kh", "Ц": "ts", "Ч": "ch", "Ш": "sh", "Щ": "shch",
    "Ь": "",   "Ъ": "",   "Ю": "yu", "Я": "ya",
    "Ё": "e",  "Ы": "y",  "Э": "e",
}

#: Characters that vanish without leaving a word break, e.g. ``здоров'я``.
_APOSTROPHES = "'’‘ʼ`´"

#: Precomputed single-character transliteration for the hot path.
_TRANSLIT_TABLE: dict[int, str | None] = {
    ord(ch): rep for ch, rep in CYRILLIC_TRANSLIT.items()
}
for _apos in _APOSTROPHES:
    _TRANSLIT_TABLE[ord(_apos)] = ""


def transliterate(text: str) -> str:
    """Transliterate Cyrillic to Latin and lower-case, keeping other characters.

    Characters that are neither Cyrillic nor alphanumerics are preserved here;
    they become word separators later in :func:`slugify`.
    """
    if not text:
        return ""

    # NFKC folds compatibility forms and typographic look-alikes, so e.g. a
    # full-width character or a decomposed "й" behaves like the plain letter.
    normalized = unicodedata.normalize("NFKC", text).lower()

    out: list[str] = []
    for ch in normalized:
        replacement = _TRANSLIT_TABLE.get(ord(ch))
        out.append(replacement if replacement is not None else ch)
    return "".join(out)


def slugify(text: str, *, max_length: int | None = None, fallback: str = "item") -> str:
    """Deterministically build a URL slug from a human-readable name.

    Pipeline: NFKC → lower-case → transliterate → apostrophes dropped →
    every remaining non-``[a-z0-9]`` character becomes ``-`` → collapse
    repeated ``-`` → trim ``-``.

    :param max_length: Optional hard limit, applied on a hyphen boundary so the
        result never ends mid-word. Left unset by default: silently truncating
        a slug can change its meaning, so callers that need a limit must opt in
        explicitly.
    :param fallback: Returned when the input has no slug-safe characters at all
        (for example a name made entirely of punctuation).
    """
    transliterated = transliterate(text)

    # Drop apostrophes before the separator pass so "здоров'я" stays one word.
    for apos in _APOSTROPHES:
        transliterated = transliterated.replace(apos, "")

    slug = _SEPARATOR_RE.sub("-", transliterated)
    slug = _REPEATED_SEPARATORS_RE.sub("-", slug).strip("-")

    if max_length is not None and len(slug) > max_length:
        slug = _truncate_on_boundary(slug, max_length)

    return slug or fallback


def _truncate_on_boundary(slug: str, max_length: int) -> str:
    """Cut ``slug`` to ``max_length`` on the last hyphen, then re-trim."""
    if max_length <= 0:
        return ""
    cut = slug[:max_length]
    boundary = cut.rfind("-")
    if boundary > 0:
        cut = cut[:boundary]
    return cut.strip("-")


def unique_slug(
    base: str,
    is_taken: Callable[[str], bool],
    *,
    fallback: str = "item",
) -> str:
    """Return ``base``, or the first free ``base-N`` variant.

    ``is_taken`` reports whether a candidate slug is already in use. Numeric
    suffixes are used rather than random or id-based ones: ``adaptor-2`` is
    stable across re-runs and readable in a URL and in a sitemap, whereas
    ``adaptor-a3f9c1`` is neither.

    Given the same set of taken slugs the result is deterministic, so a re-run
    over unchanged data produces an identical mapping.
    """
    if not base:
        base = fallback
    if not is_taken(base):
        return base

    index = 2
    while True:
        candidate = f"{base}-{index}"
        if not is_taken(candidate):
            return candidate
        index += 1
        if index > 10_000:  # pragma: no cover - safety valve
            raise RuntimeError(
                f"unable to find a free slug for base {base!r} after 10000 attempts"
            )


def is_ascii_slug(slug: str) -> bool:
    """True when ``slug`` is already a well-formed, ASCII-only slug.

    Lets migration tooling tell "already correct" apart from "needs
    regeneration" without regenerating and diffing strings.
    """
    if not slug:
        return False
    if slug != slug.lower():
        return False
    if slug.startswith("-") or slug.endswith("-"):
        return False
    if "--" in slug:
        return False
    return _VALID_SLUG_RE.fullmatch(slug) is not None


def dedupe(values: Iterable[str]) -> list[str]:
    """Order-preserving de-duplication (small helper for mapping reports)."""
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        out.append(value)
    return out

_SEPARATOR_RE = re.compile(r"[^a-z0-9]+")
_REPEATED_SEPARATORS_RE = re.compile(r"-{2,}")
_VALID_SLUG_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
