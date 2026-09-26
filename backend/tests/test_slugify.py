"""
Unit tests for the central slug generator.

Guards the transliteration table itself. The regression that motivated this
module: ``[^a-z0-9а-я\\s-]`` silently *deleted* і/ї/є/ґ/І, producing slugs such
as ``аксесуари-до-навушникв``. Every Ukrainian-specific letter is asserted
individually here so that dropping one fails a test rather than corrupting live
URLs.

Pure unit tests: no database, no network.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.utils.slugify import (  # noqa: E402
    CYRILLIC_TRANSLIT,
    dedupe,
    is_ascii_slug,
    slugify,
    transliterate,
    unique_slug,
)


# ── the required Ukrainian letters ───────────────────────────────────────────
# Each of these was silently dropped by the old buggy range.

@pytest.mark.parametrize(
    "letter,expected",
    [
        ("і", "i"),   # і
        ("ї", "yi"),  # ї
        ("є", "ye"),  # є
        ("ґ", "g"),   # ґ
        ("І", "i"),   # І
        ("Ї", "yi"),  # Ї
        ("Є", "ye"),  # Є
        ("Ґ", "g"),   # Ґ
    ],
)
def test_ukrainian_letters_are_transliterated_not_dropped(letter, expected):
    assert slugify(letter) == expected
    # The letter must survive in some form, never vanish to an empty string.
    assert slugify(letter) != ""


def test_lowercase_ukrainian_letters():
    #          kh + ts + ch + sh + shch + (ь → nothing) + yu + ya
    assert slugify("абвгґдеєжзиіїйклмнопрстуфхцчшщьюя") == (
        "abvhgdeyezhzyiyiyklmnoprstufkhtschshshchyuya"
    )


def test_uppercase_cyrillic_alphabet():
    assert slugify("АБВГҐДЕЄЖЗИІЇЙКЛМНОПРСТУФХЦЧШЩЬЮЯ") == (
        "abvhgdeyezhzyiyiyklmnoprstufkhtschshshchyuya"
    )


def test_uppercase_and_lowercase_agree():
    for upper, lower in zip("АБВГҐДЕЄЖЗИІЇЙКЛМНОПРСТУФХЦЧШЩ", "абвгґдеєжзиіїйклмнопрстуфхцчшщ"):
        assert slugify(upper) == slugify(lower)


def test_russian_letters_do_not_vanish():
    for letter in "ёыэъ":
        assert slugify(letter) != ""


# ── real category names (the ones that were corrupted) ───────────────────────

@pytest.mark.parametrize(
    "name,expected",
    [
        ("Навушники", "navushnyky"),
        ("Навушників", "navushnykiv"),
        ("Аксесуари до навушників", "aksesuary-do-navushnykiv"),
        ("Комплектуючі", "komplektuyuchi"),
        ("Підсвітка", "pidsvitka"),
        ("Ємність", "yemnist"),
        ("Їжа", "yizha"),
        ("Ґаджети", "gadzhety"),
        ("Периферія", "peryferiya"),
        ("Смартфони", "smartfony"),
        ("Планшети", "planshety"),
        ("Навушники та гарнітури", "navushnyky-ta-harnitury"),
        ("Зарядні пристрої", "zaryadni-prystroyi"),
        ("Маршрутизатори та Wi-Fi", "marshrutyzatory-ta-wi-fi"),
        ("Інвертори", "invertory"),
        ("Аудіо, фото, відео", "audio-foto-video"),
        ("USB-світильники", "usb-svitylnyky"),
        ("Action-камери", "action-kamery"),
        ("3D-принтери", "3d-pryntery"),
        ("FM-трансмітери", "fm-transmitery"),
        ("3G / 4G-модеми", "3g-4g-modemy"),
        ("Аксесуари до дрібної техніки для кухні", "aksesuary-do-dribnoyi-tekhniky-dlya-kukhni"),
        ("Краса та здоров'я", "krasa-ta-zdorovya"),
    ],
)
def test_real_ukrainian_category_names(name, expected):
    assert slugify(name) == expected


def test_no_english_translation_is_invented():
    # "Комплектуючі" must be transliterated, never translated to "components".
    assert slugify("Комплектуючі") != "components"
    assert slugify("Навушники") != "headphones"


# ── slug shape invariants ────────────────────────────────────────────────────

REAL_NAMES = [
    "Навушники", "Аксесуари до навушників", "Комплектуючі", "Підсвітка",
    "Ємність", "Їжа", "Ґаджети", "Периферія", "Смартфони", "Планшети",
    "Джерела живлення й альтернативна енергетика", "Аудіо, фото, відео",
    "Краса та здоров'я", "USB-світильники", "3G / 4G-модеми",
]


@pytest.mark.parametrize("name", REAL_NAMES)
def test_slug_is_lowercase_ascii_hyphen_separated(name):
    slug = slugify(name)
    assert slug == slug.lower()
    assert all(ord(ch) < 128 for ch in slug), f"non-ASCII in {slug!r}"
    assert "%D0" not in slug and "%" not in slug, f"percent-encoding leaked into {slug!r}"
    assert "--" not in slug, f"double hyphen in {slug!r}"
    assert not slug.startswith("-"), f"leading hyphen in {slug!r}"
    assert not slug.endswith("-"), f"trailing hyphen in {slug!r}"
    assert is_ascii_slug(slug), f"{slug!r} is not a well-formed slug"


@pytest.mark.parametrize("name", REAL_NAMES)
def test_slugify_is_deterministic(name):
    runs = {slugify(name) for _ in range(5)}
    assert len(runs) == 1, f"non-deterministic: {runs}"


def test_repeated_runs_across_the_whole_set_are_stable():
    first = [slugify(n) for n in REAL_NAMES]
    second = [slugify(n) for n in REAL_NAMES]
    assert first == second


def test_whitespace_and_punctuation_are_normalised():
    assert slugify("  Навушники   та   гарнітури  ") == "navushnyky-ta-harnitury"
    assert slugify("Кабель USB-C / HDMI") == "kabel-usb-c-hdmi"
    assert slugify("Аксесуари (для ПК)") == "aksesuary-dlya-pk"


def test_empty_and_punctuation_only_input_falls_back():
    assert slugify("") == "item"
    assert slugify("!!!", fallback="category") == "category"
    assert slugify("   ", fallback="category") == "category"


def test_max_length_truncates_on_a_word_boundary():
    long_name = "Системи безпеки та розумний дім для дому і офісу"
    truncated = slugify(long_name, max_length=20)
    assert len(truncated) <= 20
    assert not truncated.endswith("-")
    assert "--" not in truncated


def test_max_length_is_not_applied_by_default():
    name = "Джерела живлення й альтернативна енергетика"
    assert len(slugify(name)) > 40
    assert slugify(name) == slugify(name, max_length=None)


# ── transliteration table completeness ───────────────────────────────────────

def test_translit_table_covers_the_whole_cyrillic_block_in_use():
    """Every Cyrillic letter used in the catalogue must have a mapping.

    An unmapped letter would be turned into a word separator and silently split
    a word, so the table is asserted to be total over а-я plus і/ї/є/ґ/Ё.
    """
    # ь is intentionally excluded from the "non-empty" check: the soft sign
    # has no Latin equivalent and is dropped (Краса та здоров'я → zdorovya).
    for ch in "абвгдежзийклмнопрстуфхцчшщьюяіїєґ":
        assert ch in CYRILLIC_TRANSLIT, f"missing {ch!r}"
    for ch in "абвгдежзийклмнопрстуфхцчшщ":
        assert CYRILLIC_TRANSLIT[ch] != "", f"{ch!r} maps to empty"
    for ch in "іїєґ":
        assert CYRILLIC_TRANSLIT[ch] != "", f"{ch!r} must transliterate, not vanish"
    # Soft sign and hard sign are the only intentional empties.
    assert CYRILLIC_TRANSLIT["ь"] == ""
    assert CYRILLIC_TRANSLIT["ъ"] == ""


def test_transliterate_leaves_latin_untouched():
    assert transliterate("DVI HDMI USB-C") == "dvi hdmi usb-c"
    assert transliterate("Powerline") == "powerline"


def test_apostrophe_joins_a_word_instead_of_splitting_it():
    assert slugify("здоров'я") == "zdorovya"
    assert slugify("Краса та здоров’я") == "krasa-ta-zdorovya"


# ── uniqueness / collisions ──────────────────────────────────────────────────

def test_unique_slug_returns_base_when_free():
    assert unique_slug("navushnyky", lambda _s: False) == "navushnyky"


def test_unique_slug_suffixes_numerically_not_randomly():
    taken = {"ventylyatory", "ventylyatory-2"}
    assert unique_slug("ventylyatory", lambda s: s in taken) == "ventylyatory-3"


def test_unique_slug_is_deterministic_given_the_same_taken_set():
    taken = {"a", "a-2"}
    results = {unique_slug("a", lambda s: s in taken) for _ in range(5)}
    assert results == {"a-3"}


def test_unique_slug_never_uses_a_random_or_id_suffix():
    slug = unique_slug("test", lambda s: s in {"test", "test-2", "test-3"})
    assert slug == "test-4"
    assert "-" in slug
    suffix = slug.rsplit("-", 1)[1]
    assert suffix.isdigit(), f"suffix must be numeric, got {suffix!r}"


def test_different_names_can_collide_and_are_disambiguated():
    # Two distinct category names can transliterate to the same slug; the
    # flat /catalog/{slug} architecture has no parent segment to separate them.
    left, right = "Вентилятори", "Вентилятори"
    assert slugify(left) == slugify(right)
    taken = {slugify(left)}
    assert unique_slug(slugify(right), lambda s: s in taken) == "ventylyatory-2"


def test_empty_base_uses_the_fallback():
    assert unique_slug("", lambda _s: False, fallback="category") == "category"


# ── is_ascii_slug ────────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "slug,valid",
    [
        ("navushnyky", True),
        ("navushnyky-ta-harnitury", True),
        ("3d-pryntery", True),
        ("audio-foto-video", True),
        ("komplektuyuchi-2", True),
        ("Навушники", False),
        ("Navushnyky", False),
        ("navushnyky-", False),
        ("-navushnyky", False),
        ("navushnyky--ta", False),
        ("navushnyky ta", False),
        ("", False),
        ("навушникв", False),
    ],
)
def test_is_ascii_slug(slug, valid):
    assert is_ascii_slug(slug) is valid


def test_every_generated_slug_passes_is_ascii_slug():
    for name in REAL_NAMES:
        assert is_ascii_slug(slugify(name))


def test_dedupe_preserves_order():
    assert dedupe(["b", "a", "b", "c", "a"]) == ["b", "a", "c"]
