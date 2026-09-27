"""Product slug generation at import time.

Regressions guarded:

1. **A re-import must not change a product's URL.** The old
   ``_unique_slug`` asked ``SELECT 1 FROM products WHERE slug = %s`` without
   excluding the row being updated, so a renamed product matched *itself*,
   was pushed to ``base-2``, moved back to ``base`` on the next import, and
   minted a 301 alias each time. Live damage: 14,651 of 23,110 products (63%)
   carry a ``-N`` suffix, 14,616 of them with a *free* base, plus 13,772 rows
   of ``url_aliases`` churn.
2. **One mechanism.** Imports and admin creation must both go through
   ``services.product_slug`` → ``utils.slugify``; the admin copy kept Cyrillic
   in the output outright.
3. **Determinism and shape** — lowercase, ASCII, no leading/trailing/duplicated
   hyphens, stable base for the same input.
4. **A usable SKU must never be replaced by an opaque id** such as
   ``product-12345``.

Unit tests: no database required. A fake cursor stands in for the existence
check; the real ``ix_products_slug`` UNIQUE index is the backstop under
concurrency.
"""

import re

import pytest

from app.services.product_slug import (
    PRODUCT_SLUG_MAX_LENGTH,
    generate_product_slug,
    product_slug_base,
    resolve_product_slug_for_import,
    stable_fallback_slug,
    unique_product_slug,
)

SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class FakeCursor:
    """Stands in for the ``SELECT 1 FROM products WHERE slug = ...`` check."""

    def __init__(self, taken=(), rows=()):
        self.taken = set(taken)
        self.rows = {r["id"]: r for r in rows}
        self.queries = []

    def execute(self, sql, params=None):
        self.queries.append((" ".join(sql.split()), params))

    def fetchone(self):
        sql, params = self.queries[-1]
        if "id <> %s" in sql:
            slug, exclude = params
            for row in self.rows.values():
                if row["slug"] == slug and row["id"] != exclude:
                    return {"exists": 1}
            return None
        return {"exists": 1} if params[0] in self.taken else None


def assert_wellformed(slug):
    assert SLUG_RE.fullmatch(slug), f"malformed slug: {slug!r}"
    assert slug == slug.lower()
    assert not slug.startswith("-") and not slug.endswith("-")
    assert "--" not in slug
    assert slug.isascii()
    assert len(slug) <= PRODUCT_SLUG_MAX_LENGTH


# ===========================================================================
# 1. Shape of a generated slug
# ===========================================================================


class TestSlugShape:
    def test_ukrainian_name(self):
        assert product_slug_base("Смартфон Xiaomi Redmi Note 14 Pro") == (
            "smartfon-xiaomi-redmi-note-14-pro"
        )

    def test_second_required_example(self):
        assert product_slug_base("Навушники JBL Tune 520BT") == "navushnyky-jbl-tune-520bt"

    def test_third_required_example_digits_and_latin(self):
        assert product_slug_base("2E KT100") == "2e-kt100"

    def test_english_name(self):
        assert product_slug_base("Wireless Mouse Logitech M330") == (
            "wireless-mouse-logitech-m330"
        )

    def test_mixed_ukrainian_latin_digits(self):
        assert product_slug_base("Телефон Samsung Galaxy S23 Ultra 512GB") == (
            "telefon-samsung-galaxy-s23-ultra-512gb"
        )

    def test_punctuation_is_normalised_not_kept(self):
        base = product_slug_base('Ноутбук Lenovo IdeaPad 15 (2023) "Pro" / 15.6"')
        assert_wellformed(base)
        assert "(" not in base and '"' not in base and "/" not in base

    def test_repeated_whitespace_and_hyphens_collapse(self):
        assert product_slug_base("  multiple   spaces  and---dashes  ") == (
            "multiple-spaces-and-dashes"
        )

    def test_ukrainian_specific_letters_transliterate(self):
        # є, ї, і, ґ, щ must all survive as Latin, never vanish.
        base = product_slug_base("Щастя і їжак єдність ґанок")
        assert_wellformed(base)
        for missing in ("shch", "yi", "ye", "h", "i"):
            assert missing in base, f"{missing!r} missing from {base!r}"

    def test_no_cyrillic_survives(self):
        for name in ("Смартфон", "Навушники", "Ноутбук", "Кабель", "Телефон"):
            base = product_slug_base(name)
            assert base.isascii()
            assert not re.search(r"[а-яА-ЯіїєґІЇЄҐ]", base)

    def test_apostrophe_does_not_split_a_word(self):
        assert product_slug_base("Краса та здоров'я") == "krasa-ta-zdorovya"

    def test_deterministic_for_identical_input(self):
        name = "Смартфон Xiaomi Redmi Note 14 Pro"
        assert product_slug_base(name) == product_slug_base(name)

    def test_long_name_is_capped_on_a_boundary(self):
        long_name = "Навушники " + " ".join(["Смартфон"] * 60)
        base = product_slug_base(long_name)
        assert len(base) <= PRODUCT_SLUG_MAX_LENGTH
        assert not base.endswith("-")
        assert_wellformed(base)


# ===========================================================================
# 2. Collision handling
# ===========================================================================


class TestCollisions:
    def test_free_base_is_used_as_is(self):
        cur = FakeCursor()
        assert unique_product_slug(cur, "smartfon") == "smartfon"

    def test_taken_base_gets_dash_two(self):
        cur = FakeCursor(taken={"smartfon"})
        assert unique_product_slug(cur, "smartfon") == "smartfon-2"

    def test_taken_base_walks_to_dash_three_then_four(self):
        cur = FakeCursor(taken={"smartfon", "smartfon-2", "smartfon-3"})
        assert unique_product_slug(cur, "smartfon") == "smartfon-4"

    def test_two_different_products_with_the_same_name(self):
        a = unique_product_slug(FakeCursor(), "navushnyky-jbl")
        b = unique_product_slug(FakeCursor(taken={a}), "navushnyky-jbl")
        assert a == "navushnyky-jbl"
        assert b == "navushnyky-jbl-2"
        assert a != b

    def test_own_slug_is_not_treated_as_taken(self):
        """The core fix: a product must never block itself."""
        cur = FakeCursor(taken={"foo-bar"}, rows=[{"id": 7, "slug": "foo-bar"}])
        assert unique_product_slug(cur, "foo-bar", exclude_product_id=7) == "foo-bar"

    def test_another_product_is_still_blocked_while_self_is_ignored(self):
        # Product 7 is being re-slugged and currently holds "foo-bar-2";
        # product 9 genuinely owns "foo-bar". The base is blocked by *9*, but
        # "foo-bar-2" is free because its only owner is the product being
        # resolved (id 7, excluded).
        cur = FakeCursor(
            taken={"foo-bar"},
            rows=[{"id": 7, "slug": "foo-bar-2"}, {"id": 9, "slug": "foo-bar"}],
        )
        assert unique_product_slug(cur, "foo-bar", exclude_product_id=7) == "foo-bar-2"

    def test_a_genuine_collision_with_another_product_is_still_suffixed(self):
        cur = FakeCursor(
            rows=[{"id": 7, "slug": "stale"}, {"id": 9, "slug": "foo-bar"}],
        )
        assert unique_product_slug(cur, "foo-bar", exclude_product_id=7) == "foo-bar-2"

    def test_collision_resolution_is_deterministic(self):
        taken = {"slug-a", "slug-a-2"}
        first = unique_product_slug(FakeCursor(taken), "slug-a")
        second = unique_product_slug(FakeCursor(taken), "slug-a")
        assert first == second == "slug-a-3"


# ===========================================================================
# 3. Fallback when the name yields nothing
# ===========================================================================


class TestFallback:
    def test_punctuation_only_name_falls_back_to_sku(self):
        assert product_slug_base("***", sku="DCL-TL-SG1024D") == "dcl-tl-sg1024d"

    def test_punctuation_only_name_without_sku_uses_external_id(self):
        assert product_slug_base("***", external_id="ART-99") == "art-99"

    def test_all_sources_unusable_returns_empty_base(self):
        assert product_slug_base("***", sku="###", external_id="!!!") == ""

    def test_stable_fallback_is_deterministic_and_unique(self):
        a = stable_fallback_slug("7:SKU-1")
        b = stable_fallback_slug("7:SKU-1")
        c = stable_fallback_slug("7:SKU-2")
        assert a == b, "same key must give the same slug"
        assert a != c, "different keys must not collide"
        assert_wellformed(a)
        assert a.startswith("product-")

    def test_sku_is_preferred_over_an_opaque_id(self):
        """A readable name must never be replaced by product-12345."""
        slug = generate_product_slug(
            FakeCursor(), name="***", sku="DCL-TL-SG1024D", stable_key="1:X"
        )
        assert slug == "dcl-tl-sg1024d"
        assert not slug.startswith("product-")

    def test_name_is_preferred_over_sku(self):
        slug = generate_product_slug(
            FakeCursor(), name="Смартфон Xiaomi", sku="ART-1", stable_key="1:X"
        )
        assert slug == "smartfon-xiaomi"

    def test_hashed_fallback_used_only_when_nothing_else_works(self):
        slug = generate_product_slug(
            FakeCursor(), name="***", sku="###", external_id="!!!", stable_key="7:X"
        )
        assert slug == stable_fallback_slug("7:X")
        assert_wellformed(slug)


# ===========================================================================
# 4. THE headline rule: CREATE generates, UPDATE preserves
# ===========================================================================


class TestCreateVersusUpdate:
    def test_create_generates_from_the_name(self):
        cur = FakeCursor()
        slug = resolve_product_slug_for_import(
            cur, None, name="Навушники JBL Tune 520BT"
        )
        assert slug == "navushnyky-jbl-tune-520bt"

    def test_update_preserves_the_stored_slug_after_a_rename(self):
        """import -> slug X; supplier renames; re-import -> slug MUST stay X."""
        stored = {"id": 42, "slug": "staryy-nazvanie"}
        cur = FakeCursor(rows=[{"id": 42, "slug": "staryy-nazvanie"}])
        slug = resolve_product_slug_for_import(
            cur, stored, name="Novoe nazvanie tovaru"
        )
        assert slug == "staryy-nazvanie"
        # No existence probe at all: nothing was generated, so nothing collides.
        assert cur.queries == []

    def test_repeated_import_of_the_same_product_is_idempotent(self):
        row = {"id": 42, "slug": "stale-imya"}
        cur = FakeCursor(rows=[{"id": 42, "slug": "stale-imya"}])
        first = resolve_product_slug_for_import(cur, row, name="Ime izmenilos")
        second = resolve_product_slug_for_import(cur, row, name="Ime izmenilos")
        assert first == second == "stale-imya"

    def test_update_does_not_oscillate_between_base_and_base_2(self):
        """The exact loop that produced 14,651 suffixed slugs."""
        slug = "foo-bar"
        seen = []
        for _ in range(4):
            # Each import: supplier has since renamed the product.
            resolved = resolve_product_slug_for_import(
                FakeCursor(rows=[{"id": 1, "slug": slug}]),
                {"id": 1, "slug": slug},
                name="Foo Bar",
            )
            seen.append(resolved)
            slug = resolved
        assert set(seen) == {"foo-bar"}, f"slug oscillated: {seen}"

    def test_existing_product_with_empty_slug_gets_one_generated(self):
        cur = FakeCursor(rows=[{"id": 5, "slug": ""}])
        slug = resolve_product_slug_for_import(
            cur, {"id": 5, "slug": ""}, name="Новий товар"
        )
        assert slug == "novyy-tovar"

    def test_existing_product_with_null_slug_gets_one_generated(self):
        cur = FakeCursor(rows=[{"id": 5, "slug": None}])
        slug = resolve_product_slug_for_import(
            cur, {"id": 5, "slug": None}, name="Новий товар"
        )
        assert slug == "novyy-tovar"

    def test_blank_slug_generation_still_respects_own_row(self):
        cur = FakeCursor(taken={"novyy-tovar"}, rows=[{"id": 5, "slug": ""}])
        slug = resolve_product_slug_for_import(
            cur, {"id": 5, "slug": ""}, name="Новий товар"
        )
        # Its own (empty) row must not block it, but a *different* product's
        # slug must.
        assert slug == "novyy-tovar"

    def test_existing_without_id_is_treated_as_create(self):
        cur = FakeCursor()
        slug = resolve_product_slug_for_import(cur, {"slug": "ignored"}, name="Товар")
        assert slug == "tovar"


# ===========================================================================
# 5. The importer actually uses the shared mechanism
# ===========================================================================


class TestImporterWiring:
    def _source(self):
        import pathlib
        return (
            pathlib.Path(__file__).resolve().parents[1]
            / "app" / "imports" / "import_runner.py"
        ).read_text(encoding="utf-8")

    def test_product_upsert_does_not_use_the_legacy_slugify(self):
        """No line may resolve a *product* slug through the legacy helper.

        Scoped to the products table on purpose: the attribute and
        attribute-value calls legitimately keep the legacy path, because their
        slugs are already stored and are matched against on every import.
        """
        legacy_product_calls = [
            line for line in self._source().splitlines()
            if "_unique_slug(" in line and "'products'" in line
        ]
        assert legacy_product_calls == [], (
            "product slugs must not go through the self-colliding legacy path: "
            f"{legacy_product_calls}"
        )

    def test_product_upsert_uses_the_shared_resolver(self):
        assert "resolve_product_slug_for_import(" in self._source()

    def test_attribute_slugify_is_untouched(self):
        """Attributes keep their own table: their slugs are already stored."""
        source = self._source()
        assert "_unique_slug(cur, _slugify(name), 'attributes')" in source
        assert "_unique_slug(cur, _slugify(value), 'attribute_values')" in source

    def test_category_slug_still_uses_the_central_transliterator(self):
        source = self._source()
        assert "def _slugify_category" in source
        assert "slugify(name, fallback='category')" in source

    def test_admin_creation_uses_the_same_mechanism(self):
        import pathlib
        source = (
            pathlib.Path(__file__).resolve().parents[1]
            / "app" / "api" / "admin" / "products.py"
        ).read_text(encoding="utf-8")
        assert "generate_product_slug(" in source
        assert "unique_product_slug(" in source
        # The Cyrillic-preserving local slugify is gone (the string survives
        # only inside the comment that documents its removal).
        assert "def _slugify" not in source
        assert "re.sub(r\"[^a-z0-9" not in source

    def test_no_supplier_module_generates_a_product_slug(self):
        """Architecture: supplier importer -> common upsert -> one slug module."""
        import pathlib
        imports_dir = (
            pathlib.Path(__file__).resolve().parents[1] / "app" / "imports"
        )
        # import_runner is the single common upsert; no supplier module may
        # write products or carry a transliteration table of its own.
        assert "INSERT INTO products" in (
            imports_dir / "import_runner.py"
        ).read_text(encoding="utf-8")
        for path in imports_dir.glob("*.py"):
            if path.name == "import_runner.py":
                continue
            source = path.read_text(encoding="utf-8")
            assert "INSERT INTO products" not in source, (
                f"{path.name} writes products directly; that belongs in import_runner"
            )
            assert "def _slugify" not in source, f"{path.name} defines its own slugify"
            assert "str.maketrans" not in source, (
                f"{path.name} defines its own transliteration table"
            )
