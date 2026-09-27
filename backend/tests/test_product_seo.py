"""Deterministic product SEO metadata generator.

Covers the rules the generator exists to enforce: brand is never duplicated,
identity is never cut mid-word, body text is never reused as a snippet, and
nothing invents an identifier. Pure and database-free.
"""

import pytest

from app.services.product_seo import (
    DESCRIPTION_TARGET,
    MAX_ATTRIBUTE_VALUE_LEN,
    TITLE_TARGET,
    build_description,
    build_identity,
    build_title,
    generate_product_metadata,
    is_usable_attribute,
    select_attributes,
    shorten_identity,
)

pytestmark = pytest.mark.unit


# ── 1. normal branded product ──────────────────────────────────────────────
def test_branded_product_keeps_brand_once():
    title = build_title("ThinkPad T14 Gen 2", "Lenovo")
    assert title == "Lenovo ThinkPad T14 Gen 2 | Gadgeto"
    assert title.count("Lenovo") == 1


# ── 2. product without brand ───────────────────────────────────────────────
def test_product_without_brand_gets_no_placeholder():
    for bad_brand in ("", "   ", None):
        title = build_title("Кабель HDMI 2 м", bad_brand)
        assert title == "Кабель HDMI 2 м | Gadgeto"
    for marker in ("Без бренда", "Unknown", "N/A", "none", "null"):
        assert marker.lower() not in build_title("Кабель HDMI 2 м", "").lower()


# ── 3. name already containing the brand ───────────────────────────────────
def test_brand_inside_the_name_is_not_prepended_again():
    # The audit found 17,866 of 18,092 branded products already contain the
    # brand somewhere in the name, so this is the dominant case.
    assert build_title("Samsung Galaxy S25", "Samsung") == "Samsung Galaxy S25 | Gadgeto"


def test_brand_repeated_twice_in_the_name_is_still_not_added_a_third_time():
    title = build_title("Картридж ColorWay (ColorWay-S4100M) для Samsung ML-1510", "ColorWay")
    assert title.count("ColorWay") == 2  # as written in the name, not 3
    assert not title.startswith("ColorWay ColorWay")


def test_brand_is_added_only_when_absent_from_the_name():
    assert build_title("GD3300 Термопринтер", "Zebra") == "Zebra GD3300 Термопринтер | Gadgeto"


def test_short_brand_does_not_match_inside_a_longer_word():
    # "HP" must not be considered present because of "Headphones".
    assert build_identity("Headphones Pro X", "HP") == "HP Headphones Pro X"


# ── 4/5. long name, model and capacity at the end ──────────────────────────
LONG_LAPTOP = (
    'Ноутбук Lenovo ThinkPad P1 G2 Carbon / 15.6" (3840x2160) IPS Touch / '
    'Xeon E-2276M / 16GB / 512GB SSD / nVidia Quadro T2000, 4GB / Win11Pro / Backlight'
)


def test_long_name_keeps_model_and_capacity():
    title = build_title(LONG_LAPTOP, "Lenovo")
    for keep in ("ThinkPad", "P1 G2", '15.6"', "Xeon E-2276M", "16GB", "512GB SSD"):
        assert keep in title, f"{keep!r} was dropped"


def test_long_name_is_never_cut_mid_word():
    """Every surviving token must exist as a WHOLE token in the source name."""
    title = build_title(LONG_LAPTOP, "Lenovo")
    core = title.rsplit(" | Gadgeto", 1)[0]
    source_tokens = set(LONG_LAPTOP.replace("/", " / ").split())
    for token in core.split():
        assert token in source_tokens, f"token {token!r} is not a whole source word"


def test_capacity_at_the_end_of_a_long_name_survives():
    name = (
        "Бездротовий Bluetooth 5.3 USB адаптер STLab міні, радіус дії до 20 м, чорний, "
        "з акумулятором 20000 mAh і швидка зарядка 22.5W, підтримка QC 3.0 для смартфонів"
    )
    assert "20000 mAh" in build_title(name, "STLab")


def test_filler_words_are_the_only_thing_removed():
    # "пристрій"/"персональний" are filler; the specs must all remain.
    title = build_title("Персональний комп'ютер Epson, для дому, з процессором Ryzen 7", "Epson")
    assert "Ryzen 7" in title
    assert title.count("Персональний") == 1  # kept: it is the product type here


def test_shorten_identity_returns_input_unchanged_when_already_short():
    assert shorten_identity("Samsung Galaxy S25") == "Samsung Galaxy S25"


# ── 6. length policy: target, not a cap ────────────────────────────────────
def test_short_title_is_left_alone():
    assert len(build_title("Xiaomi Redmi Note 13 Pro", "Xiaomi")) <= TITLE_TARGET + len(" | Gadgeto")


def test_title_may_exceed_the_target_rather_than_lose_identity():
    name = "Чорнило WWM EPSON Universal Electra для Epson серій Stylus C/CX, T/TX, S/SX, Stylus Office B/BX, T/TX, Stylus Photo R/RX"
    title = build_title(name, "Epson")
    assert "Stylus" in title, "compatibility identity must survive"
    assert "EPSON" in title


def test_generation_is_deterministic_across_repeated_calls():
    args = dict(name=LONG_LAPTOP, brand="Lenovo", category_path="Ноутбуки / Ноутбуки",
                attributes=(("Оперативна пам'ять", "16 GB"),), in_stock=True)
    first = generate_product_metadata(**args)
    for _ in range(5):
        assert generate_product_metadata(**args) == first


# ── 7. colour / variant / connector identity ───────────────────────────────
@pytest.mark.parametrize("variant", ["чорний", "білий", "синій", "128GB", "256GB",
                                     "USB-C", "HDMI 2.1", "Gen 2"])
def test_variants_do_not_collapse_onto_one_title(variant):
    a = build_title(f"Телефон Xiaomi Redmi Note 13 Pro 256GB {variant}", "Xiaomi")
    b = build_title("Телефон Xiaomi Redmi Note 13 Pro 256GB чорний", "Xiaomi")
    if variant != "чорний":
        assert a != b, f"{variant} variant collapsed onto another product"


def test_connector_and_size_specs_survive_shortening():
    name = "Адаптер STLab Mini DisplayPort (Thunderbolt) Male - HDMI Female, 1080P для Apple Mac, білий"
    title = build_title(name, "STLab")
    for keep in ("DisplayPort", "HDMI", "1080P", "STLab"):
        assert keep in title


# ── 8. duplicate names ─────────────────────────────────────────────────────
def test_identical_source_data_yields_identical_metadata():
    a = generate_product_metadata(name="Кабель USB-C 1 м", brand="Ugreen")
    b = generate_product_metadata(name="Кабель USB-C 1 м", brand="Ugreen")
    assert a == b
    # and no random discriminator was invented
    assert "0" not in a["seo_title"]


def test_attributes_can_distinguish_products_with_the_same_name():
    args = dict(name="Картридж сумісний HP 59A", brand="Noname")
    a = generate_product_metadata(**args, attributes=(("Колір", "Чорний"),))
    b = generate_product_metadata(**args, attributes=(("Колір", "Білий"),))
    assert a["meta_description"] != b["meta_description"]


# ── 9/10. attributes ───────────────────────────────────────────────────────
def test_missing_attributes_still_produce_a_description():
    d = build_description("Кабель HDMI 2 м", "Ugreen", "Кабелі")
    assert "Кабель HDMI 2 м" in d
    assert d.endswith(".")


def test_long_attribute_value_is_rejected():
    assert not is_usable_attribute("Опис", "x" * (MAX_ATTRIBUTE_VALUE_LEN + 1))


def test_url_attribute_value_is_rejected():
    assert not is_usable_attribute("Посилання", "https://example.com/p")
    assert not is_usable_attribute("Сайт", "www.example.com")


def test_boilerplate_attribute_value_is_rejected():
    assert not is_usable_attribute("Гарантія", "Висока якість, швидка доставка по Україні")


def test_empty_and_paragraph_values_are_rejected():
    assert not is_usable_attribute("Колір", "")
    assert not is_usable_attribute("", "Чорний")
    assert not is_usable_attribute("Опис", "це дуже довгий опис товару з багатьма словами")


def test_duplicate_attribute_values_are_rejected():
    chosen = select_attributes([("Колір", "Чорний"), ("Корпус", "Чорний")])
    assert len(chosen) == 1


def test_attribute_count_is_capped():
    many = tuple((f"Поле {i}", f"значення {i}") for i in range(10))
    assert len(select_attributes(many)) == 3


def test_useful_short_attribute_is_accepted():
    assert is_usable_attribute("Оперативна пам'ять", "16 GB")
    assert is_usable_attribute("Колір", "Чорний")


# ── 11. body description is never used ─────────────────────────────────────
def test_body_description_is_not_used_even_when_supplied():
    """generate_product_metadata has no body-description parameter at all."""
    import inspect
    params = set(inspect.signature(generate_product_metadata).parameters)
    assert "description" not in params
    assert "body" not in params
    assert "short_description" not in params


def test_cobra_boilerplate_cannot_reach_a_description():
    cobra = (
        "COBRA поєднує в собі високу продуктивність, потужність і сучасні технології. "
        "Топові процесори. Старша лінійка процесорів - верх продуктивності."
    )
    d = build_description("Ноутбук COBRA NB-15", "COBRA", "Комп'ютери")
    assert cobra[:40] not in d
    assert "верх продуктивності" not in d


# ── 12. description policy ─────────────────────────────────────────────────
def test_description_fits_the_target_band():
    d = build_description(
        "Ноутбук Lenovo ThinkPad T14 Gen 2", "Lenovo", "Ноутбуки",
        attributes=(("Процесор", "Intel Core i7-1355U"), ("Оперативна пам'ять", "16 GB"),
                    ("Накопичувач", "SSD 512 GB")),
    )
    assert DESCRIPTION_TARGET >= len(d) >= 30
    assert d.count("Lenovo") == 1


def test_description_never_exceeds_the_target_after_attribute_shedding():
    d = build_description(
        "Ноутбук Lenovo ThinkPad T14 Gen 2", "Lenovo", "Ноутбуки",
        attributes=tuple((f"Поле {i}", f"значення {i}") for i in range(3)),
    )
    assert len(d) <= DESCRIPTION_TARGET


def test_description_is_plain_text_without_html():
    d = build_description("Ноутбук <b>Lenovo</b> X", "Lenovo", "Ноутбуки")
    assert "<" not in d and ">" not in d


def test_description_is_never_empty_for_a_named_product():
    assert build_description("Щось", "", "", ()) != ""


def test_description_is_empty_when_there_is_no_identity_at_all():
    assert build_description("", "", "", ()) == ""


def test_nameless_product_never_gets_fabricated_content():
    # A product with a brand but no name can only be described by that brand;
    # nothing else may be invented to pad it.
    d = build_description("", "Canon", "Фотоприлад")
    assert set(d.replace(".", "").split()) <= {"Canon", "Фотоплад"} | set("Фотоприлад".split())


def test_in_stock_claim_only_when_actually_in_stock():
    assert "В наявності" in build_description("Кабель HDMI", "Ugreen", "Кабелі", in_stock=True)
    assert "В наявності" not in build_description("Кабель HDMI", "Ugreen", "Кабелі", in_stock=False)


# ── 13. no invented identifiers ────────────────────────────────────────────
def test_no_fake_gtin_or_mpn_is_produced():
    out = generate_product_metadata(name="Кабель HDMI 2 м", brand="Ugreen")
    blob = " ".join(out.values())
    for forbidden in ("gtin", "mpn", "ean", "barcode"):
        assert forbidden.lower() not in blob.lower()


def test_sku_is_never_used_as_a_model_or_gtin():
    out = generate_product_metadata(name="Кабель HDMI 2 м", brand="Ugreen")
    assert "ABC-12345" not in out["seo_title"]
    assert "ABC-12345" not in out["meta_description"]


def test_no_random_or_sequential_identifier_is_appended():
    first = build_title("Кабель HDMI 2 м", "Ugreen")
    second = build_title("Кабель HDMI 2 м", "Ugreen")
    assert first == second, "the same input must not gain a discriminator"
    assert first == "Ugreen Кабель HDMI 2 м | Gadgeto"
    assert not first.endswith((" 1", "-1", "#1", "-a"))


def test_supplier_name_is_not_injected():
    # The generator has no supplier parameter at all.
    import inspect
    assert "supplier" not in set(inspect.signature(generate_product_metadata).parameters)


# ── 14. Gadgeto suffix contract ────────────────────────────────────────────
def test_stored_title_ends_with_a_single_gadgeto_suffix():
    assert build_title("Кабель HDMI 2 м", "Ugreen").count("Gadgeto") == 1


def test_rendered_title_has_exactly_one_gadgeto_after_the_frontend_contract():
    """Mirrors the storefront: stripBrandSuffix() then the layout template."""
    import re as _re

    def strip_brand_suffix(title, brand="Gadgeto"):
        escaped = _re.escape(brand)
        rx = _re.compile(rf"\s*[|–—-]\s*{escaped}\s*$", _re.IGNORECASE)
        out = title.strip()
        for _ in range(5):
            nxt = rx.sub("", out).strip()
            if nxt == out:
                break
            out = nxt
        return out

    for name, brand in [
        ("ThinkPad T14 Gen 2", "Lenovo"),
        ("Samsung Galaxy S25", "Samsung"),
        (LONG_LAPTOP, "Lenovo"),
        ("Кабель HDMI 2 м", ""),
    ]:
        stored = build_title(name, brand)
        rendered = f"{strip_brand_suffix(stored) or name} | Gadgeto"
        assert rendered.count("| Gadgeto") == 1, rendered
        assert "| Gadgeto | Gadgeto" not in rendered


def test_return_keys_match_the_legacy_generator_contract():
    assert set(generate_product_metadata(name="X", brand="Y")) == {
        "seo_title", "meta_description", "focus_keyphrase"
    }


# ===========================================================================
# Redundant-brand rule (the one behaviour change of this phase)
# ===========================================================================
#
# The quality review found two different duplication shapes. Only one is safe
# to act on:
#
#   A. the GENERATOR prepended a brand although the name already contained it
#      under a different separator spelling ("Cooler Master" / "CoolerMaster")
#      -> fixed, by not prepending a second copy;
#   B. the brand repeats INSIDE the supplier's own name
#      ("Samsung ... Samsung Galaxy S7 Edge") -> deliberately untouched, because
#      the second token is usually the compatibility target, not redundancy.


# --- 1. brand already correctly present once -> unchanged --------------------
def test_brand_present_once_is_not_duplicated():
    for name, brand in [
        ("Samsung Galaxy S25", "Samsung"),
        ("Чохол-книжка Samsung Galaxy S7 Edge", "Samsung"),
        ("Lenovo ThinkPad T14 Gen 2", "Lenovo"),
        ("Xiaomi Redmi Note 13 Pro 256GB", "Xiaomi"),
    ]:
        title = build_title(name, brand)
        assert title.count(brand) == 1, title
        assert title == f"{name} | Gadgeto"


def test_identity_is_returned_verbatim_when_brand_is_present():
    assert build_identity("Samsung Galaxy S25", "Samsung") == "Samsung Galaxy S25"
    assert build_identity("Redmi Note 13 Pro 256GB", "Xiaomi") == \
        "Xiaomi Redmi Note 13 Pro 256GB"


# --- 2. redundant brand occurrence -> safely cleaned ------------------------
def test_generator_does_not_prepend_a_brand_spelled_together_in_the_name():
    assert build_identity("Корпус CoolerMaster Elite 302 Black", "Cooler Master") == \
        "Корпус CoolerMaster Elite 302 Black"
    assert build_title("Корпус CoolerMaster Elite 302 Black", "Cooler Master").count("CoolerMaster") == 1


@pytest.mark.parametrize("name,brand", [
    ("Корпус CoolerMaster Elite 302 Black", "Cooler Master"),
    ("Блок живлення Deepcool GAMER STORM PN-D 850W", "GamerStorm"),
    ("Вентилятор PC COOLER FX-120-3 корпусу 120x120x25мм", "PcCOOLER"),
    ("Адаптер TP Link TL-WR841N", "TP-Link"),
    ("Кабель Ugreen USB-C 1 м", "U-GREEN"),
])
def test_brand_separator_variants_are_recognised(name, brand):
    out = build_identity(name, brand)
    assert not out.startswith(brand + " "), f"brand was prepended twice: {out!r}"


def test_redundant_brand_case_no_longer_prepends_a_second_copy():
    long_name = "Корпус CoolerMaster Elite 302 Black (E302-KGNN-S00)"
    # The stored brand uses a space, the supplier writes it together. Before the
    # fix the generator produced "Cooler Master Корпус CoolerMaster …".
    for spelling in ("Cooler Master", "CoolerMaster", "COOLERMASTER"):
        out = build_identity(long_name, spelling)
        assert out == long_name, out
        assert out.casefold().count("coolermaster") == 1


# --- 3. brand as a substring of another word -> unchanged --------------------
def test_brand_substring_of_another_word_is_not_treated_as_present():
    # "HP" must not be found inside "Headphones", even though h+p == hp.
    assert build_identity("Headphones Pro X", "HP") == "HP Headphones Pro X"
    assert build_identity("Pro X Headphones", "HP") == "HP Pro X Headphones"
    # ...and the pre-existing behaviour (brand absent -> prepend) is unchanged.
    assert build_identity("ThinkPad T14 Gen 2", "Lenovo") == "Lenovo ThinkPad T14 Gen 2"


def test_two_letter_brand_never_matches_by_concatenation():
    # A one-character brand is never matched by the concatenation pass.
    from app.services.product_seo import _brand_in_name
    assert _brand_in_name("A", "Banana") is False
    assert _brand_in_name("AB", "Banana") is False
    assert _brand_in_name("AB", "AB Cooler") is True


def test_multiword_brand_needs_the_same_words_in_order():
    from app.services.product_seo import _brand_in_name
    assert _brand_in_name("Cooler Master", "Master Cooler Elite") is False
    assert _brand_in_name("Cooler Master", "CoolerMaster Elite") is True


# --- 4. case variation -------------------------------------------------------
@pytest.mark.parametrize("spelling", ["cooler master", "COOLERMASTER", "CoolerMaster", "cOoLeR mAsTeR"])
def test_brand_matching_is_case_insensitive(spelling):
    assert build_identity(f"Корпус {spelling} Elite 302", "Cooler Master") == \
        f"Корпус {spelling} Elite 302"


# --- 5. punctuation around the brand -----------------------------------------
@pytest.mark.parametrize("name", [
    "Корпус (CoolerMaster) Elite 302 Black",
    "Корпус CoolerMaster, Elite 302 Black",
    "Корпус [CoolerMaster] Elite 302 Black",
    "CoolerMaster Elite 302 Black",
])
def test_punctuation_around_the_brand_is_handled(name):
    assert not build_identity(name, "Cooler Master").startswith("Cooler Master ")


# --- 6. model / specification containing similar text is not damaged ---------
def test_similar_model_text_is_not_treated_as_the_brand():
    from app.services.product_seo import _brand_in_name
    # "Master" alone must not satisfy brand "Cooler Master".
    assert _brand_in_name("Cooler Master", "Master 302") is False
    # A model code that merely contains the brand is not a whole-word match.
    assert build_identity("Noctua NH-D15CH.BL. 140x140x165мм", "Noctua") == \
        "Noctua NH-D15CH.BL. 140x140x165мм"


def test_specifications_are_never_removed_by_the_brand_rule():
    name = "Корпус CoolerMaster Elite 302 Black 120x120x25мм ATX 600W"
    out = build_identity(name, "Cooler Master")
    for keep in ("302", "120x120x25мм", "ATX", "600W", "Black"):
        assert keep in out, f"{keep!r} was damaged"


# --- 7. long specification-driven title is not aggressively shortened --------
LONG_SPEC = (
    "Охолоджувач проц. Noctua NH-U12A Intel LGA1851/LGA1700/LGA1200/LGA1156/LGA1155 "
    "120x120x37мм 750-1800 об/хв PWM чорний"
)
def test_long_specification_title_is_not_aggressively_shortened():
    out = build_title(LONG_SPEC, "Noctua")
    for keep in ("NH-U12A", "LGA1851", "LGA1700", "LGA1200", "120x120x37мм",
                 "750-1800", "PWM", "чорний"):
        assert keep in out, f"{keep!r} was lost"
    assert len(out) > TITLE_TARGET, "an over-long spec title must be preserved, not cut"


# --- 8. no brand -> no brand-related transformation ---------------------------
@pytest.mark.parametrize("name", ["Кабель HDMI 2 м", "CoolerMaster Elite 302", "PC COOLER FX-120-3"])
def test_no_brand_means_no_brand_transformation(name):
    assert build_identity(name, "") == name
    assert build_identity(name, None) == name
    assert build_identity(name, "   ") == name


# --- 9. duplicate products with identical data stay identical ----------------
def test_duplicates_are_not_differentiated_artificially():
    a = generate_product_metadata(name="Кабель USB-C 1 м", brand="Ugreen")
    b = generate_product_metadata(name="Кабель USB-C 1 м", brand="Ugreen")
    assert a == b
    assert a["seo_title"] == b["seo_title"] == "Ugreen Кабель USB-C 1 м | Gadgeto"


# --- 10. determinism ---------------------------------------------------------
def test_brand_rule_is_deterministic():
    args = ("Корпус CoolerMaster Elite 302 Black (E302-KGNN-S00)", "Cooler Master")
    first = build_identity(*args)
    for _ in range(20):
        assert build_identity(*args) == first
    # ...and order-independent: prepending the same call twice is stable.
    assert build_title(*args) == build_title(*args)


# --- ambiguity rule: the supplier's own repeated brand is left alone ---------
@pytest.mark.parametrize("name,brand", [
    ("Чохол-книжка Samsung Clear View Cover Samsung Galaxy S7 Edge", "Samsung"),
    ("Монтажний комплект Noctua сокет AM5 для кулерів Noctua з 83 отворами", "Noctua"),
])
def test_brand_repeated_inside_the_supplier_name_is_left_untouched(name, brand):
    """Removing the second occurrence could delete a compatibility target."""
    assert build_identity(name, brand) == name
