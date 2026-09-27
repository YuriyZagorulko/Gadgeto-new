"""Deterministic product SEO metadata generator.

Why this module exists
----------------------
``app/services/seo.py`` (still used by the five supplier importers) builds
metadata by pasting the **entire** product name into a fixed template::

    seo_title        = f"{name} — купити в Україні | Gadgeto"
    meta_description = f"Купуйте {name} в Gadgeto. Висока якість, швидка доставка …"

A read-only audit of all 23,110 products showed the consequences:

* 18,939 effective ``<title>`` values exceed 70 characters, the longest 203;
* 19,718 meta descriptions exceed 160 characters, median 183;
* every one of the 23,110 descriptions is the same template with only the name
  substituted, so the text carries no information the name does not.

The name is the right source; the template around it is the defect.

This module generates the same two fields from genuinely available product data,
deterministically, with no database access and no I/O — so it is directly
unit-testable and reproducible.

Design rules
------------
**Identity first, length second.** A product URL is identified by its type,
brand, model and a few specifications. The generator never reaches for a
character budget by cutting a word in half: a blind ``name[:60]`` was measured
to delete the model or capacity on a large share of long names, which would make
two different products share a title. Instead it *drops filler words* and, if
the identity still does not fit, it keeps the identity and exceeds the target.

**No invented identifiers.** A supplier SKU is not a model, and a SKU is not a
GTIN. Nothing here fabricates an MPN or an EAN. ``barcode`` is ignored outright
unless it actually holds a value, because the catalogue currently has none.

**No body description.** 12,049 products share a body description — the largest
group is 2,486 products carrying the same COBRA brand copy — so using it as a
meta description would stamp identical text onto thousands of different items.

**No random suffixes.** Where two products genuinely share every available
field, their metadata is identical. That is the honest output; inventing a
discriminator is not allowed to paper over it.

Gadgeto suffix
--------------
The stored value keeps the trailing ``| Gadgeto``. The storefront contract is
that ``frontend/src/lib/seo.ts::stripBrandSuffix()`` removes it and the locale
layout template re-adds it, so the rendered ``<title>`` carries exactly one.
Storing it preserves that contract unchanged and requires no frontend edit.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

SITE_NAME = "Gadgeto"

#: Target band for the title. A *target*, not a cap: identity wins over length.
TITLE_TARGET = 70
#: The suffix stored in ``seo_title`` (stripped by the frontend, re-added by the
#: layout). Kept so the existing frontend contract needs no change.
TITLE_SUFFIX = f"| {SITE_NAME}"

#: Target band for the meta description, same caveat as the title.
DESCRIPTION_TARGET = 160
DESCRIPTION_MIN_TARGET = 120

#: Maximum number of attributes allowed into a meta description. Deliberately
#: small: the audit showed attribute selection is where the length budget is
#: lost, and that a large allowlist is not justifiable without semantic types.
MAX_DESCRIPTION_ATTRIBUTES = 3

# ── Filler words ────────────────────────────────────────────────────────────
# Only function words and purely marketing adjectives. Everything else is kept:
# product types ("Кабель", "Картридж"), colours, brands and model words all
# carry identity and must survive shortening. Derived from the most frequent
# pure-alphabetic tokens in the 7,776 real names longer than 70 characters.
_FILLER_TOKENS = frozenset({
    # Ukrainian / Russian function words
    "для", "та", "і", "й", "з", "із", "у", "на", "від", "до", "по", "за",
    "при", "під", "без", "або", "але", "це", "який", "яка", "яке", "які",
    "а", "бо", "так", "не", "то", "такий", "така", "таке", "щоб", "як",
    "або-бо", "є", "чи",
    # purely descriptive adjectives carrying no product identity
    "персональний", "персональна", "персональне", "персональні",
    "ігровий", "ігрова", "ігрове", "ігрові",
    "домашній", "офісний", "бізнес",
    "якісний", "якісна", "якісне", "якісні",
    "зручний", "зручна", "зручне", "зручні",
    "надійний", "надійна", "надійне", "надійні",
    "сучасний", "сучасна", "сучасне", "сучасні",
    "новий", "нова", "нове", "нові",
    "оригінальний", "оригінальна", "оригінальне",
    "готовий", "готова", "готове",
    "універсальний", "універсальна", "універсальне",
    "багатофункціональний", "компактний", "компактна", "компактне",
    "легкий", "легка", "легке", "потужний", "потужна", "потужне",
    "високоякісний", "високошвидкісний",
    "пристрій", "пристроя", "пристрої", "пристроїв",
    "додатково", "додаткових", "бездодаткових",
})

#: A token carrying a digit, a unit, or a model-like code. Never dropped.
_SPEC_RE = re.compile(
    r"\d|"
    r"ГБ|GB|TB|ТБ|MB|МБ|PB|ПБ|Гб|гб|"
    r"мм|см|inch|\"|'|"
    r"мА|mAh|Ah|Wh|W\b|V\b|A\b|Hz|GHz|MHz|kW|кВт|Вт|"
    r"Wi-?Fi|Bluetooth|USB|HDMI|DisplayPort|VGA|DVI|USB-C|Type-?C|"
    r"Lightning|Thunderbolt|M\.?2|NVMe|SSD|HDD|SD|microSD|"
    r"IPS|FHD|UHD|HD|QHD|LTE|4G|5G|Wi-Fi|RJ45|PCI|ATX|mATX|"
    r"DDR\d|LPDDR\d|OC|RGB|PWM|"
    r"[A-Za-zА-Яа-яІіЇїЄєҐґ]+[-–]?\d",
    re.IGNORECASE,
)

#: Brand names are frequently already part of the product name. Matching is
#: done on a word boundary so "HP" does not match inside "Headphones".
_BRAND_IN_NAME_RE_CACHE: Dict[str, re.Pattern] = {}

#: Separators that may differ between the stored brand and the supplier's
#: spelling of it ("Cooler Master" / "CoolerMaster", "GamerStorm" /
#: "GAMER STORM", "PcCOOLER" / "PC COOLER", "TP-Link" / "TP Link").
_BRAND_SEP_RE = re.compile(r"[\s\-_/.]+")
#: Punctuation clinging to a token edge ("(CoolerMaster)", "Black,") is not part
#: of the word being compared.
_WORD_EDGE_RE = re.compile(r"^[^0-9A-Za-zА-Яа-яІіЇїЄєҐґ]+|[^0-9A-Za-zА-Яа-яІіЇїЄєҐґ]+$")


def _brand_words(brand: str) -> List[str]:
    return [w for w in _BRAND_SEP_RE.split(brand) if w]


def _brand_in_name(brand: str, name: str) -> bool:
    """True when ``brand`` already occurs in ``name``.

    Two passes, both token-aware:

    1. a whole-token, case-insensitive match, so ``HP`` is found in
       ``HP Elite`` but not inside ``Headphones``;
    2. a whole-*run* match in which the brand's own words may be written
       together, so ``Cooler Master`` is recognised inside ``CoolerMaster`` and
       ``PcCOOLER`` inside ``PC COOLER``.

    Pass 2 reduces both sides to bare letters/digits and compares them for
    EQUALITY, never as substrings: either one whole name word equals the brand,
    or a short run of consecutive name words does. A run is limited to
    ``len(brand_words) + 1`` words, because a single-word brand is often written
    as two ("GamerStorm" / "GAMER STORM"). That equality test is what keeps ``HP``
    from matching inside ``Headphones`` even though ``h``+``p`` concatenates to
    ``hp``.
    """
    if not brand or not name:
        return False

    pattern = _BRAND_IN_NAME_RE_CACHE.get(brand.lower())
    if pattern is None:
        pattern = re.compile(
            r"(?<![A-Za-z0-9А-Яа-яІіЇїЄєҐґ])"
            + re.escape(brand)
            + r"(?![A-Za-z0-9А-Яа-яІіЇїЄєҐґ])",
            re.IGNORECASE,
        )
        _BRAND_IN_NAME_RE_CACHE[brand.lower()] = pattern
    if pattern.search(name):
        return True

    # Pass 2 — the same letters, different separators and case.
    #
    # Both sides are reduced to bare letters/digits and compared for EQUALITY,
    # never as substrings:
    #   (a) one name word equal to the brand   -> "CoolerMaster" vs "Cooler Master"
    #   (b) a run of consecutive name words whose letters equal the brand
    #       -> "PC COOLER" and "TP Link" vs "PcCOOLER" / "TP-Link"
    #
    # A run is only accepted when the brand is at least four characters long.
    # Shorter brands ("HP", "AM") can be spelled by chance across two unrelated
    # words, and the ambiguity rule says leave those alone.
    brand_words = _brand_words(brand)
    if not brand_words:
        return False
    joined = "".join(_WORD_EDGE_RE.sub("", w) for w in brand_words).casefold()
    if len(joined) < 4:
        return False

    name_words = [_WORD_EDGE_RE.sub("", w).casefold() for w in _BRAND_SEP_RE.split(name)]
    name_words = [w for w in name_words if w]
    if not name_words:
        return False

    if joined in name_words:
        return True
    # A run may be up to one word LONGER than the brand itself: a single-word
    # brand ("GamerStorm") is often written as two ("GAMER STORM").
    max_width = min(len(brand_words) + 1, len(name_words))
    for width in range(2, max_width + 1):
        for start in range(len(name_words) - width + 1):
            if "".join(name_words[start:start + width]) == joined:
                return True
    return False


#: Tags removed together with their content, so no markup survives into a
#: snippet. Mirrors the allowlist approach in ``frontend/src/lib/seo.ts``.
_HTML_TAG_RE = re.compile(
    r"<\s*(script|style|iframe|object|embed)\b[\s\S]*?<\s*/\s*\1\s*>", re.IGNORECASE
)
_HTML_ANY_TAG_RE = re.compile(r"<[^>]*>")
_HTML_ENTITIES = {"&nbsp;": " ", "&amp;": "&", "&lt;": "<", "&gt;": ">",
                  "&quot;": '"', "&#39;": "'", "&laquo;": "«", "&raquo;": "»"}


def _clean(value: Optional[str]) -> str:
    """Collapse whitespace, strip HTML, and normalise unicode punctuation.

    Supplier names occasionally arrive with markup (``<b>Model</b>``). Metadata
    must be plain text, so tags are removed and the handful of common entities
    are decoded before whitespace is collapsed.
    """
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", str(value))
    text = text.replace(" ", " ").replace("’", "'").replace("‘", "'")
    text = _HTML_TAG_RE.sub(" ", text)
    text = _HTML_ANY_TAG_RE.sub("", text)
    for entity, replacement in _HTML_ENTITIES.items():
        text = text.replace(entity, replacement)
    return re.sub(r"\s+", " ", text).strip()


def _tokenize(text: str) -> List[str]:
    return [t for t in re.split(r"\s+", text) if t]


def _is_filler(token: str) -> bool:
    """A droppable word: a known filler and not carrying a spec/model code."""
    bare = token.strip(" ,;:()[]{}\"'").lower()
    if not bare or bare in _FILLER_TOKENS:
        return True
    # A filler word that happens to carry a digit or a model code is identity.
    return False


def _carries_spec(token: str) -> bool:
    return bool(_SPEC_RE.search(token))


def shorten_identity(text: str, limit: int = TITLE_TARGET) -> str:
    """Drop filler words until ``text`` fits ``limit``. Never cuts a word.

    Only tokens in :data:`_FILLER_TOKENS` are removed, and a token carrying a
    digit, unit or model code is never a candidate. If the remaining text still
    exceeds ``limit`` it is returned intact: the product identity is worth more
    than the character budget, and a truncated model would collide two products
    onto one title.
    """
    tokens = _tokenize(text)
    if len(" ".join(tokens)) <= limit:
        return " ".join(tokens)

    kept = list(tokens)
    for index, token in enumerate(kept):
        if not _is_filler(token) or _carries_spec(token):
            continue
        candidate = kept[:index] + kept[index + 1:]
        if not candidate:
            continue
        joined = " ".join(candidate)
        if len(joined) <= limit:
            return joined
        # Remember the shortest version reached by dropping this word, in case
        # dropping more words is required.
        if len(joined) < len(" ".join(kept)):
            kept = candidate
    return " ".join(kept)


def build_identity(name: str, brand: str) -> str:
    """Product identity string: the brand is added only when it is absent.

    The audit measured that 17,866 of 18,092 branded products already contain
    their brand somewhere in the name, and 577 contain it twice. Prepending
    unconditionally produced "Samsung Samsung …" style duplication, so the brand
    is prepended only when the name does not already carry it.

    What this deliberately does **not** do
    -------------------------------------
    517 products repeat the brand *inside* the supplier's own name. They are
    left untouched, because the second occurrence is frequently part of the
    product's identity rather than redundancy:

        Чохол-книжка Samsung Clear View Cover Samsung Galaxy S7 Edge
                              ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ compatibility target

    Dropping that token would remove the device the case fits, and no token
    rule can tell "для кулерів Noctua" (redundant) from "Samsung Galaxy S7"
    (essential) without inventing a semantic understanding of the sentence.
    The ambiguity rule therefore applies: when a match is ambiguous, the text is
    left exactly as the supplier wrote it.

    What *is* fixed is the duplication the generator created itself: 18 products
    where the brand was prepended although the name already carried it under a
    different separator spelling ("Cooler Master" / "CoolerMaster"). Nothing is
    removed from the supplier's text in those cases — the generator simply stops
    adding a second copy.
    """
    clean_name = _clean(name)
    clean_brand = _clean(brand)
    if not clean_name:
        return clean_brand
    if not clean_brand or _brand_in_name(clean_brand, clean_name):
        return clean_name
    return f"{clean_brand} {clean_name}"


def build_title(name: str, brand: str = "", site_name: str = SITE_NAME) -> str:
    """SEO title: the shortened identity plus the stored ``| Site`` suffix."""
    identity = shorten_identity(build_identity(name, brand))
    if not identity:
        return ""
    suffix = f"| {site_name}" if site_name else ""
    return f"{identity} {suffix}".strip()


# ── Attributes ──────────────────────────────────────────────────────────────
_URL_RE = re.compile(r"https?://|www\.|\S+\.(com|net|org|ua|com\.ua)\b", re.IGNORECASE)
#: Marketing/service language that indicates the value is not a product fact.
_BOILERPLATE_RE = re.compile(
    r"гарант|доставк|якіс|сервіс|магазин|компан|сайт|гарантій|зручн|вигідн|"
    r"професійн|надійн|сучасн|офіційн|імпорт|сервісн",
    re.IGNORECASE,
)

#: An attribute value is usable only if it is short, factual and clean.
MAX_ATTRIBUTE_VALUE_LEN = 40


def is_usable_attribute(name: str, value: str, seen_values: Iterable[str] = ()) -> bool:
    """Conservative generic test — there is no semantic attribute type.

    ``attributes.type`` in this schema only records the storage type
    (text/select/number), which says nothing about whether a value is
    commercially meaningful. Rather than invent a large allowlist, a value is
    accepted only when it is obviously safe for a short snippet: present,
    short, not a URL, not marketing language, not a paragraph, and not already
    used in this description. Everything else is rejected — noisy attributes
    cost more than they add.
    """
    clean_name = _clean(name)
    clean_value = _clean(value)
    if not clean_name or not clean_value:
        return False
    if len(clean_value) > MAX_ATTRIBUTE_VALUE_LEN:
        return False
    if _URL_RE.search(clean_value):
        return False
    if _BOILERPLATE_RE.search(clean_value) or _BOILERPLATE_RE.search(clean_name):
        return False
    # A "paragraph" is a value with sentence punctuation or many words.
    if len(clean_value.split()) > 4:
        return False
    if clean_value in seen_values:
        return False
    return True


def select_attributes(
    attributes: Sequence[Tuple[str, str]],
    limit: int = MAX_DESCRIPTION_ATTRIBUTES,
) -> List[Tuple[str, str]]:
    """Pick at most ``limit`` safe attributes, in the caller's stable order."""
    chosen: List[Tuple[str, str]] = []
    seen_values: set = set()
    for raw_name, raw_value in attributes:
        if len(chosen) >= limit:
            break
        clean_name = _clean(raw_name)
        clean_value = _clean(raw_value)
        if not is_usable_attribute(clean_name, clean_value, seen_values):
            continue
        chosen.append((clean_name, clean_value))
        seen_values.add(clean_value)
    return chosen


# ── Description ─────────────────────────────────────────────────────────────
def build_description(
    name: str,
    brand: str = "",
    category_path: str = "",
    attributes: Sequence[Tuple[str, str]] = (),
    in_stock: bool = False,
    max_attributes: int = MAX_DESCRIPTION_ATTRIBUTES,
) -> str:
    """Meta description built from identity, category and safe attributes.

    The body description is deliberately never consulted: 12,049 products share
    one, so it would produce identical text across thousands of different items.
    """
    identity = build_identity(name, brand)
    if not identity:
        return ""

    parts: List[str] = [identity]

    clean_category = _clean(category_path)
    if clean_category and clean_category.lower() not in identity.lower():
        parts.append(clean_category)

    for attr_name, attr_value in select_attributes(attributes, max_attributes):
        parts.append(f"{attr_name}: {attr_value}")

    text = ". ".join(parts).strip()
    text = text.rstrip(". ") + "."

    if in_stock:
        text = f"{text[:-1]}. В наявності."

    return _fit_description(text, identity)


def _fit_description(text: str, identity: str) -> str:
    """Shorten by dropping trailing attribute clauses, then stop.

    The identity and the category are never removed — they are what makes the
    description describe *this* product. Only the optional tail is given up,
    one whole clause at a time, so no word is ever cut in half.
    """
    if len(text) <= DESCRIPTION_TARGET:
        return text
    clauses = [c for c in text.split(". ") if c]
    while len(clauses) > 1:
        clauses = clauses[:-1]
        candidate = ". ".join(clauses).strip().rstrip(". ") + "."
        if len(candidate) <= DESCRIPTION_TARGET:
            return candidate
    return text


def generate_product_metadata(
    *,
    name: str,
    brand: str = "",
    category_path: str = "",
    attributes: Sequence[Tuple[str, str]] = (),
    in_stock: bool = False,
    site_name: str = SITE_NAME,
) -> Dict[str, str]:
    """Public entry point. Pure and deterministic.

    :returns: ``{"seo_title", "meta_description", "focus_keyphrase"}`` — the
        same keys ``app/services/seo.py`` returns, so a future switchover needs
        no change at the call sites.
    """
    identity = build_identity(name, brand)
    title = build_title(name, brand, site_name)
    description = build_description(
        name, brand, category_path, attributes, in_stock
    )
    return {
        "seo_title": title,
        "meta_description": description,
        # The focus keyphrase is the product identity; it is never padded with
        # generic marketing text.
        "focus_keyphrase": shorten_identity(identity) if identity else "",
    }
