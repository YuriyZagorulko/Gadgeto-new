"""Yug semantic mapping: identity, scope, and the safety rails around it.

These tests encode the rules that make the mapping trustworthy:

* a parameter that was not individually reviewed is NEVER mapped, however
  suggestive its name is;
* ``Тип`` ids that mean different things stay unmapped rather than being forced
  onto one internal attribute;
* packaging weight/dimensions are not the product's own, and stay unmapped;
* a reviewed rejection always carries a reason;
* generated slugs are unique, and a taken slug is disambiguated instead of
  hijacking another attribute (the bug that collapsed 34 mappings onto one
  attribute);
* applying is idempotent, supplier-scoped, and creates no internal mappings for
  rejected parameters.

No Yug credentials and no network access.
"""

import pytest

from app.imports.yugcontract_mapping import (
    CREATE,
    LEGACY_EXTERNAL_IDS,
    LEGACY_NOTES,
    MAP,
    REUSE,
    UNMAPPED,
    _slug,
    apply_value_unit,
    apply_mappings,
    decide_all,
    ensure_internal_attribute,
    is_malformed_measurement,
    normalize_value_for_mapping,
    resolve,
)


class TestDecisionTables:
    def test_every_map_concept_exists(self):
        unknown = {k: v[0] for k, v in MAP.items()
                   if v[0] not in REUSE and v[0] not in CREATE}
        assert unknown == {}

    def test_map_and_unmapped_do_not_overlap(self):
        assert set(MAP) & set(UNMAPPED) == set()

    def test_every_rejection_has_a_reason(self):
        for pid, (_code, reason) in UNMAPPED.items():
            assert reason.strip(), f"parameter {pid} rejected without a reason"

    def test_every_mapping_has_a_confidence_and_reason(self):
        for pid, (concept, confidence, reason) in MAP.items():
            assert concept and confidence and reason.strip(), pid

    def test_legacy_six_are_all_audited(self):
        assert set(LEGACY_EXTERNAL_IDS) == {"warranty", "country", "weight",
                                            "volume", "line", "type"}
        assert set(LEGACY_NOTES) == set(LEGACY_EXTERNAL_IDS)


class TestUnreviewedIsNeverMapped:
    """The core guard: a name is never enough."""

    def test_unknown_id_is_not_mapped(self):
        d = resolve("999999", "Тип", usage=500)
        assert d.action == "UNMAPPED"
        assert "not individually reviewed" in d.reason

    def test_known_name_without_a_decision_stays_unmapped(self):
        """A plausible name with no reviewed decision must not be auto-mapped."""
        assert resolve("888888", "Колір", usage=400).action == "UNMAPPED"


class TestAmbiguousAndWrongSemanticRejected:
    @pytest.mark.parametrize("pid,code", [
        ("42258", "ambiguous-name"),   # 'Тип' over toys
        ("1225", "ambiguous-name"),    # 'Тип' over textiles
        ("42684", "ambiguous-name"),   # 'Вид' mixing battery + frames
        ("41407", "wrong-semantic"),   # PACKAGING weight
        ("41419", "wrong-semantic"),   # PACKAGING dimensions
        ("36536", "modelling-gap"),    # millilitres vs litres
        ("42688", "free-text"),        # 786 prose blobs
    ])
    def test_rejections_carry_their_code(self, pid, code):
        d = resolve(pid, "X", usage=10)
        assert d.action == "UNMAPPED"
        assert d.reason.startswith(f"[{code}]")

    def test_ml_volume_is_not_folded_into_litres(self):
        """'Об'єм, мл' must not join the litre attribute's value dictionary."""
        assert "36536" in UNMAPPED and "36536" not in MAP
        assert resolve("36536").concept is None

    def test_packaging_weight_does_not_map_to_product_weight(self):
        assert "41407" in UNMAPPED
        assert resolve("41407").internal_attribute_id is None


class TestReviewedMappings:
    def test_color_params_reuse_the_colour_attribute(self):
        for pid in ("628", "24922", "36533", "28339", "28603"):
            d = resolve(pid, "Колір", 100)
            assert d.action == "MAP"
            assert d.internal_attribute_id == REUSE["color"][0]

    def test_memory_capacity_is_not_package_volume(self):
        assert resolve("24383", "Об'єм пам'яті", 91).internal_attribute_id == \
            REUSE["memory_capacity"][0]
        assert resolve("36506", "Об'єм, л", 236).create_name == "Об'єм, л"

    def test_reuse_and_create_targets_are_different(self):
        assert resolve("628").internal_attribute_id != \
            resolve("35048").internal_attribute_id

    def test_created_attribute_reason_states_the_catalog_gap(self):
        d = resolve("35048", "Форма", 415)
        assert d.action == "MAP" and d.create_name
        assert "Форм-фактор" in d.reason

    def test_decide_all_marks_reviewed_and_carries_categories(self):
        rows = [{"id": "628", "name": "Колір", "usage": 10,
                 "top_categories": [{"yug_cat": 51, "internal": "Карти пам'яті"}]},
                {"id": "999999", "name": "Тип", "usage": 5,
                 "top_categories": []}]
        ds = {d.param_id: d for d in decide_all(rows)}
        assert ds["628"].reviewed and ds["628"].yug_categories == ["51"]
        assert not ds["999999"].reviewed


class TestValueSemantics:
    """Value handling is driven by the attribute review, never by the string."""

    def test_yes_no_synonyms_collapse_to_one_fact(self):
        for raw in ("Є", "так", "Yes"):
            assert normalize_value_for_mapping("X", raw) == "Так"
        for raw in ("Немає", "ні", "No"):
            assert normalize_value_for_mapping("X", raw) == "Ні"

    def test_ordinary_values_are_untouched(self):
        for raw in ("microSDXC", "128 ГБ", "Black", "UHS-I (U1), 10"):
            assert normalize_value_for_mapping("X", raw) == raw


class TestHtmlEntityDecoding:
    """The YUGCONTRACT feed leaks numeric HTML entities into values.

    Without decoding, raw entity text was persisted into ``attribute_values``
    and later leaked into marketplace exports (only the Google channel decodes
    entities).  The internal catalog stores decoded Unicode.
    """

    def test_multiplication_sign(self):
        assert normalize_value_for_mapping(
            "X", "39.2 &#215; 14.4") == "39.2 × 14.4"

    def test_ellipsis(self):
        assert normalize_value_for_mapping(
            "X", "2200 (1170&#8230;2950)") == "2200 (1170…2950)"

    def test_en_dash(self):
        assert normalize_value_for_mapping("X", "foo &#8211; bar") == "foo – bar"

    def test_fullwidth_tilde(self):
        """&#65374; is U+FF5E FULLWIDTH TILDE, not a colon."""
        assert normalize_value_for_mapping("X", "20&#65374;20") == "20\uff5e20"

    def test_named_and_mixed_entities(self):
        assert normalize_value_for_mapping(
            "X", "10&nbsp;ГБ") == "10\xa0ГБ"
        assert normalize_value_for_mapping(
            "X", "2200 (1170&#8230;.2950)") == "2200 (1170….2950)"

    def test_decoding_happens_before_yes_no_check(self):
        """An encoded synonym still collapses to the single internal spelling."""
        assert normalize_value_for_mapping("X", "&#1058;&#1072;&#1082;") == "Так"
        assert normalize_value_for_mapping("X", "&#1053;&#1110;") == "Ні"

    def test_values_without_entities_are_unchanged(self):
        for raw in ("microSDXC", "128 ГБ", "Black", "UHS-I (U1), 10", "LiFePO4"):
            assert normalize_value_for_mapping("X", raw) == raw

    def test_idempotent(self):
        once = normalize_value_for_mapping("X", "39.2 &#215; 14.4")
        assert normalize_value_for_mapping("X", once) == once

    def test_yes_no_synonyms_still_collapse(self):
        for raw in ("Є", "так", "Yes", "yes", "ТАК"):
            assert normalize_value_for_mapping("X", raw) == "Так"
        for raw in ("Немає", "ні", "No", "no", "НІ"):
            assert normalize_value_for_mapping("X", raw) == "Ні"

    def test_empty_and_none_handling_preserved(self):
        assert normalize_value_for_mapping("X", "") == ""
        assert normalize_value_for_mapping("X", None) == ""
        assert normalize_value_for_mapping("X", "   ") == ""
        # &#8203; decodes to a zero-width space: non-empty, preserved verbatim
        assert normalize_value_for_mapping("X", "&#8203;") == "\u200b"

    def test_whitespace_behavior_preserved(self):
        """Only the outer strip is applied; inner spacing is left alone."""
        assert normalize_value_for_mapping("X", "  spaced  ") == "spaced"
        assert normalize_value_for_mapping("X", "a  b") == "a  b"


class TestDecodeHelperIsShared:
    """``normalize_content_value`` must reuse the same unescape step."""

    def test_content_normalizer_still_decodes(self):
        from app.imports.yugcontract_content import (
            decode_html_entities,
            normalize_content_value,
        )

        assert decode_html_entities("39.2 &#215; 14.4") == "39.2 × 14.4"
        assert decode_html_entities("") == ""
        assert normalize_content_value("20 Гц &#8211; 20 кГц") == "20 Гц – 20 кГц"

    def test_content_normalizer_keeps_its_own_semantics(self):
        """Whitespace collapse / unit repair belong to content, not to mapping."""
        from app.imports.yugcontract_content import normalize_content_value

        assert normalize_content_value("a  b") == "a b"
        assert normalize_content_value("1 Mб/с") == "1 МБ/с"
        # ...but the mapping path must NOT inherit them.
        assert normalize_value_for_mapping("X", "a  b") == "a  b"
        assert normalize_value_for_mapping("X", "1 Mб/с") == "1 Mб/с"


    def test_kg_parameter_gets_an_explicit_unit(self):
        # #354 already stores "0.002 кг"; a bare "5" would be a second notation
        assert apply_value_unit("20528", "5") == "5 кг"
        assert apply_value_unit("20528", "26.4") == "26.4 кг"

    def test_gram_parameter_is_converted_to_the_attribute_unit(self):
        assert apply_value_unit("30614", "127") == "0.127 кг"
        assert apply_value_unit("30614", "1") == "0.001 кг"

    def test_value_that_already_carries_a_unit_is_left_alone(self):
        assert apply_value_unit("456", "4 г") == "4 г"
        assert apply_value_unit("456", "50.0 г") == "50.0 г"

    def test_watt_parameter_gets_an_explicit_unit(self):
        assert apply_value_unit("42553", "2000") == "2000 Вт"
        assert apply_value_unit("42553", "53.00") == "53 Вт"

    def test_non_numeric_values_are_never_treated_as_measurements(self):
        for bad in ("24 х 40 х 18", "26 духова шафа + 10.3 варильна",
                    "omni station 7.42, robot 4.56"):
            assert apply_value_unit("20528", bad) == bad
            assert is_malformed_measurement("20528", bad) is True

    def test_multi_part_values_are_flagged_as_malformed(self):
        assert is_malformed_measurement("30614",
                                        "Мікрофон: 247 г; приймач: 54 г")

    def test_plain_measurement_values_are_not_malformed(self):
        for good in ("5", "26.4", "5 кг", "10 г", "2000 Вт"):
            assert is_malformed_measurement("20528", good) is False

    def test_non_measured_parameters_are_never_flagged(self):
        """Colour/series/dimensions are not measurements."""
        for value in ("Black", "Aero", "24 х 40 х 18", "Підковдра 200x230"):
            assert is_malformed_measurement("628", value) is False

    def test_empty_value_is_malformed_for_measured_parameters(self):
        assert is_malformed_measurement("20528", "   ") is True

    def test_high_usage_batch_rejects_ambiguous_type_ids(self):
        """The batch's headline 'Тип' rejections must stay rejected."""
        for pid in ("42258", "1225", "1528", "36534", "22646", "13798"):
            assert resolve(pid, "Тип").action == "UNMAPPED"

    def test_packaging_dimensions_stay_unmapped(self):
        assert "43605" in UNMAPPED
        assert resolve("43605").internal_attribute_id is None

    def test_ram_capacity_does_not_reuse_the_composite_memory_attribute(self):
        """Deliberate rejection: #193 holds dclink composites like '128 ГБ | HDD 1 ТБ'."""
        d = resolve("42481", "Обсяг оперативної пам'яті", 111)
        assert d.action == "MAP"
        assert d.create_name == "Обсяг оперативної пам'яті"
        assert d.internal_attribute_id is None


class TestSlugGeneration:
    @pytest.mark.parametrize("name", [
        "Об'єм, л", "Форма", "Стать", "Матеріал леза", "Чутливість, дБ",
        "Щільність", "Кількість конфорок", "Розмір фото, см",
    ])
    def test_cyrillic_names_do_not_collapse(self, name):
        """Regression: naive ascii-ignore made every Ukrainian name 'attr'."""
        assert _slug(name) not in ("", "attr")

    def test_slugs_are_distinct_for_distinct_names(self):
        names = ["Об'єм, л", "Форма", "Стать", "Щільність", "Опір",
                 "Матеріал леза", "Матеріал руків'я"]
        assert len({_slug(n) for n in names}) == len(names)

    def test_ukrainian_spellings_are_kept_apart(self):
        assert _slug("Матеріал леза") != _slug("Матеріал руків'я")


# ---------------------------------------------------------------------------
# Database behaviour
# ---------------------------------------------------------------------------

@pytest.fixture
def yug_mapping_env(monkeypatch, test_settings):
    """A throwaway Yug supplier in the TEST database, removed on teardown."""
    import psycopg2
    import psycopg2.extras

    from app.core import db_connect
    from app.imports import supplier_dict_sync

    dsn = test_settings.replace("+asyncpg", "")
    monkeypatch.setattr(db_connect, "DB", dsn)
    monkeypatch.setattr(supplier_dict_sync, "DB", dsn)

    conn = psycopg2.connect(dsn)
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        cur.execute("INSERT INTO suppliers (code, name, enabled, created_at,"
                    " updated_at) VALUES ('yugcontract', 'YUGCONTRACT', TRUE,"
                    " NOW(), NOW()) RETURNING id")
        supplier_id = cur.fetchone()["id"]
        conn.commit()
    finally:
        cur.close()
        conn.close()

    yield supplier_id

    conn = psycopg2.connect(dsn)
    cur = conn.cursor()
    try:
        for sql in (
            "DELETE FROM attribute_mappings m USING supplier_attributes sa "
            "  WHERE m.supplier_attribute_id=sa.id AND sa.supplier_id=%s",
            "DELETE FROM supplier_attributes WHERE supplier_id=%s",
            "DELETE FROM suppliers WHERE id=%s",
        ):
            cur.execute(sql, (supplier_id,))
        conn.commit()
    finally:
        cur.close()
        conn.close()


def _test_cursor(dsn):
    import psycopg2
    import psycopg2.extras

    conn = psycopg2.connect(dsn)
    return conn, conn.cursor(
        cursor_factory=psycopg2.extras.RealDictCursor)


def _insert_attribute(cur, slug, name):
    """Insert an attribute, adapting to the ``is_global`` column."""
    cur.execute(
        "SELECT 1 AS present FROM information_schema.columns"
        " WHERE table_name='attributes' AND column_name='is_global'")
    has = cur.fetchone() is not None
    cur.execute(
        "INSERT INTO attributes (slug, name, type, is_filterable, sort_order,"
        f" created_at, updated_at{', is_global' if has else ''})"
        f" VALUES (%s, %s, 'text', TRUE, 0, NOW(), NOW()"
        f"{', FALSE' if has else ''}) RETURNING id", (slug, name))
    return cur.fetchone()["id"]


class TestEnsureInternalAttribute:
    @pytest.mark.integration
    def test_taken_slug_of_a_different_attribute_is_not_hijacked(
            self, yug_mapping_env):
        from app.core import db_connect

        conn, cur = _test_cursor(db_connect.DB)
        try:
            other = _insert_attribute(cur, "zz-collision-probe", "Проба Атрибута")
            new_id = ensure_internal_attribute(cur, "Проба Атрибута Другий",
                                               "text")
            assert new_id != other
            cur.execute("SELECT name FROM attributes WHERE id=%s", (new_id,))
            assert cur.fetchone()["name"] == "Проба Атрибута Другий"
            cur.execute("DELETE FROM attributes WHERE id = ANY(%s)",
                        ([other, new_id],))
            conn.commit()
        finally:
            cur.close()
            conn.close()

    @pytest.mark.integration
    def test_same_name_returns_the_same_row(self, yug_mapping_env):
        from app.core import db_connect

        conn, cur = _test_cursor(db_connect.DB)
        try:
            a = ensure_internal_attribute(cur, "Проба Стабільна", "text")
            b = ensure_internal_attribute(cur, "Проба Стабільна", "text")
            assert a == b
            cur.execute("DELETE FROM attributes WHERE id=%s", (a,))
            conn.commit()
        finally:
            cur.close()
            conn.close()


class TestApplyScope:
    @staticmethod
    def _has_category_scope(dsn):
        import psycopg2

        conn = psycopg2.connect(dsn)
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT 1 AS present FROM information_schema.columns"
                " WHERE table_name='attribute_mappings' AND column_name='category_id'")
            return cur.fetchone() is not None
        finally:
            conn.close()

    @pytest.mark.integration
    def test_apply_is_idempotent_and_supplier_scoped(self, yug_mapping_env):
        import psycopg2
        import psycopg2.extras

        from app.core import db_connect

        if not self._has_category_scope(db_connect.DB):
            pytest.skip("attribute_mappings.category_id absent in the test schema "
                        "(migration 058 is applied to the main database only)")

        rows = [{"id": "628", "name": "Колір", "usage": 100,
                 "top_categories": [{"yug_cat": 51, "internal": None}]}]
        conn = psycopg2.connect(db_connect.DB)
        conn.autocommit = True
        try:
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO supplier_attributes (supplier_id, external_id,"
                " supplier_name, is_removed, created_at, updated_at)"
                " VALUES (%s, '628', 'Колір', FALSE, NOW(), NOW())",
                (yug_mapping_env,))
            cur.close()

            first = apply_mappings(decide_all(rows), conn,
                                   yug_supplier_id=yug_mapping_env)
            second = apply_mappings(decide_all(rows), conn,
                                    yug_supplier_id=yug_mapping_env)
            assert first.mappings_created == 1
            assert second.mappings_created == 0
            assert second.mappings_existing == 1

            cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
            cur.execute(
                "SELECT m.category_id, m.attribute_id FROM attribute_mappings m "
                "JOIN supplier_attributes sa ON sa.id=m.supplier_attribute_id "
                "WHERE sa.supplier_id=%s AND sa.external_id='628'",
                (yug_mapping_env,))
            out = cur.fetchall()
            cur.close()
            assert len(out) == 1
            assert out[0]["attribute_id"] == REUSE["color"][0]
            assert out[0]["category_id"] is None, \
                "one concept across categories is supplier-wide"
        finally:
            conn.close()

    @pytest.mark.integration
    def test_rejected_parameter_creates_no_mapping(self, yug_mapping_env):
        import psycopg2
        import psycopg2.extras

        from app.core import db_connect

        rows = [{"id": "42688", "name": "Особливості", "usage": 877,
                 "top_categories": []}]
        conn = psycopg2.connect(db_connect.DB)
        conn.autocommit = True
        try:
            rep = apply_mappings(decide_all(rows), conn)
            assert rep.mappings_created == 0
            cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
            cur.execute(
                "SELECT count(*) AS c FROM attribute_mappings m "
                "JOIN supplier_attributes sa ON sa.id=m.supplier_attribute_id "
                "WHERE sa.supplier_id=%s", (yug_mapping_env,))
            assert cur.fetchone()["c"] == 0
            cur.close()
        finally:
            conn.close()
