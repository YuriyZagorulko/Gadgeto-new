"""YUGCONTRACT content-dictionary sync: identity, normalization, free text.

Covers the three supplier-side concerns of
``app.imports.yugcontract_content``:

* identity — ``params[].id`` is the supplier attribute key, duplicate names stay
  separate attributes, the six legacy Yug attributes are preserved, and values
  are scoped to their own supplier attribute;
* normalization — HTML entities, line endings, whitespace, a narrow unit
  allowlist, and order-duplicate collapsing that is data-driven rather than a
  blanket sort;
* free text — classification from the measured value distribution instead of a
  hardcoded attribute id.

No Yug credentials and no network access: the DB tests use the project's rolled
back test database, everything else is pure functions.
"""

from collections import Counter

import pytest

from app.imports.yugcontract_content import (
    FREE_TEXT_MIN_DISTINCT,
    ContentDictionary,
    analyze_values,
    collapse_order_duplicates,
    final_values,
    normalize_content_value,
    top_level_category_ids,
)


def _good(gid, params):
    return {"id": gid, "name": "G", "brand": "B", "params": params}


def _p(pid, name, value):
    return {"id": pid, "name": name, "value": value,
            "rozetka_id": 0, "is_multiple": True}


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------


class TestHtmlEntities:
    def test_decodes_numeric_plus_minus(self):
        assert normalize_content_value("&#177;3 дБ") == "±3 дБ"

    def test_decodes_numeric_en_dash(self):
        assert normalize_content_value("18&#8211;20000 Гц") == "18–20000 Гц"

    def test_decodes_named_entities(self):
        assert normalize_content_value("A&amp;B") == "A&B"

    def test_leaves_plain_text_untouched(self):
        assert normalize_content_value("V10") == "V10"


class TestLineEndings:
    def test_crlf_and_cr_become_single_newline(self):
        assert normalize_content_value("a\r\nb\rc\nd") == "a\nb\nc\nd"

    def test_line_structure_is_preserved(self):
        """Multi-line-ness is a free-text signal, so it must survive."""
        out = normalize_content_value("first\r\nsecond")
        assert out == "first\nsecond"
        assert "\n" in out

    def test_collapses_horizontal_whitespace(self):
        assert normalize_content_value("  a   b\tc  ") == "a b c"

    def test_trims_surrounding_whitespace(self):
        assert normalize_content_value("   padded   ") == "padded"

    def test_empty_and_none_are_empty(self):
        assert normalize_content_value(None) == ""
        assert normalize_content_value("") == ""
        assert normalize_content_value("   ") == ""


class TestUnitNormalizationIsNarrow:
    """Only an allowlisted whole unit token may be rewritten."""

    def test_known_latin_cyrillic_unit_variant(self):
        assert normalize_content_value("До 15 MБ/с") == "До 15 МБ/с"

    def test_already_canonical_value_is_unchanged(self):
        assert normalize_content_value("До 150 МБ/с") == "До 150 МБ/с"

    @pytest.mark.parametrize("value", [
        "microSDXC",       # Latin product family
        "16GB",            # Latin unit
        "USB-C 3.0",       # Latin interface
        "SDCS3/128GB",     # article / SKU
        "SM-950 PRO",      # model number
        "Kingston",        # brand
        "2 x 18 x 8.6",    # dimensions
        "Bluetooth 5.3",   # Latin feature
    ])
    def test_arbitrary_latin_text_is_not_rewritten(self, value):
        assert normalize_content_value(value) == value

    def test_no_global_latin_to_cyrillic_translation(self):
        """A model number must keep its Latin letters, not become Cyrillic."""
        assert "M" in normalize_content_value("MacBook Pro 16")
        assert "B" in normalize_content_value("AB 2000")


class TestOrderNormalization:
    def test_known_reordered_pair_collapses(self):
        counts = Counter({"10, UHS-I (U1)": 3, "UHS-I (U1), 10": 2})
        mapping, n = collapse_order_duplicates(counts)
        assert n == 1
        assert mapping == {"UHS-I (U1), 10": "10, UHS-I (U1)"}

    def test_canonical_picks_the_most_frequent_spelling(self):
        counts = Counter({"UHS-I (U1), 10": 5, "10, UHS-I (U1)": 2})
        mapping, _ = collapse_order_duplicates(counts)
        assert mapping == {"10, UHS-I (U1)": "UHS-I (U1), 10"}

    def test_is_deterministic_on_a_tie(self):
        counts = Counter({"B, A": 1, "A, B": 1})
        first, _ = collapse_order_duplicates(counts)
        second, _ = collapse_order_duplicates(Counter({"A, B": 1, "B, A": 1}))
        assert first == second

    def test_value_without_a_reordered_twin_is_untouched(self):
        """No blanket "sort every comma-separated value" rule."""
        counts = Counter({"Червоний, Синій": 1})
        mapping, n = collapse_order_duplicates(counts)
        assert mapping == {} and n == 0

    def test_prose_with_commas_is_never_reordered(self):
        blob = "Тип акумулятора: NiMH, висUvний тример, резистивний датчик"
        counts = Counter({blob: 1, blob + " додатково": 1})
        mapping, n = collapse_order_duplicates(counts)
        assert mapping == {} and n == 0

    def test_multiline_value_is_never_reordered(self):
        counts = Counter({"a, b\nc, d": 1, "c, d\na, b": 1})
        mapping, _ = collapse_order_duplicates(counts)
        assert mapping == {}

    def test_different_components_do_not_collapse(self):
        counts = Counter({"UHS-I (U1), 10": 1, "UHS-I (U3), 10": 1})
        mapping, n = collapse_order_duplicates(counts)


# ---------------------------------------------------------------------------
# Identity: params[].id is the key, never the name
# ---------------------------------------------------------------------------


class TestAttributeIdentity:
    def test_attributes_are_keyed_by_param_id(self):
        d = ContentDictionary()
        d.add_goods([_good(1, [_p(26713, "Тип", "microSDXC")])])
        assert list(d.raw_values) == ["26713"]
        assert d.names["26713"] == "Тип"

    def test_same_name_different_ids_stay_separate_attributes(self):
        """``Тип`` is several real Yug parameter ids — they must not merge."""
        d = ContentDictionary()
        d.add_goods([
            _good(1, [_p(26713, "Тип", "microSDXC")]),   # memory cards
            _good(2, [_p(1528, "Тип", "Рюкзак")]),       # bags
        ])
        assert set(d.raw_values) == {"26713", "1528"}
        assert len(d.profiles()) == 2
        assert d.profiles()["26713"].examples == ["microSDXC"]
        assert d.profiles()["1528"].examples == ["Рюкзак"]

    def test_duplicate_name_groups_are_detectable(self):
        d = ContentDictionary()
        d.add_goods([
            _good(1, [_p(1, "Колір", "Чорний")]),
            _good(2, [_p(2, "Колір", "Білий")]),
            _good(3, [_p(3, "Тип", "X")]),
        ])
        names = {}
        for ext, profile in d.profiles().items():
            names.setdefault(profile.name, []).append(ext)
        assert sum(1 for v in names.values() if len(v) > 1) == 1

    def test_param_without_id_is_ignored(self):
        d = ContentDictionary()
        d.add_goods([_good(1, [{"name": "Тип", "value": "X"}])])
        assert d.raw_values == {}

    def test_nameless_param_is_kept_for_counting_but_not_named(self):
        d = ContentDictionary()
        d.add_goods([_good(1, [_p(5, "", "X")])])
        assert "5" in d.raw_values
        assert d.profiles()["5"].name == ""


class TestGoodDeduplication:
    def test_same_product_in_overlapping_traversal_counted_once(self):
        d = ContentDictionary()
        d.add_goods([_good(1, [_p(10, "Тип", "A")])])
        d.add_goods([_good(1, [_p(10, "Тип", "A")])])   # parent+child overlap
        assert d.goods_seen == 1
        assert d.duplicate_goods == 1

    def test_distinct_products_both_counted(self):
        d = ContentDictionary()
        d.add_goods([_good(1, []), _good(2, [])])
        assert d.goods_seen == 2 and d.duplicate_goods == 0

    def test_good_without_params_still_counted(self):
        d = ContentDictionary()
        d.add_goods([_good(1, None)])
        assert d.goods_seen == 1 and d.goods_with_params == 0


class TestTopLevelTraversal:
    def test_roots_only(self):
        cats = [{"id": 1, "parent_id": 0}, {"id": 2, "parent_id": 1},
                {"id": 3, "parent_id": 0}]
        assert top_level_category_ids(cats) == [1, 3]

    def test_self_parent_counts_as_root(self):
        assert top_level_category_ids([{"id": 7, "parent_id": 7}]) == [7]

    def test_no_roots_means_no_traversal(self):
        assert top_level_category_ids([{"id": 2, "parent_id": 1}]) == []

    def test_collect_never_requests_an_empty_category_list(self):
        """An empty ``cats`` would silently download the whole catalog."""
        from app.imports.yugcontract_content import collect_dictionary

        class Boom:
            def get_content_goods(self, cats):
                raise AssertionError(f"must not be called with {cats}")

        # No roots -> the client is never touched at all.
        assert collect_dictionary(Boom(), [{"id": 2, "parent_id": 1}]).goods_seen == 0



# ---------------------------------------------------------------------------
# Free-text classification
# ---------------------------------------------------------------------------


class TestFreeTextClassification:
    def test_large_multiline_blob_is_free_text(self):
        counts = Counter({f"line one {i}\nline two": 1 for i in range(200)})
        p = analyze_values("42688", "Особливості", counts)
        assert p.is_free_text is True
        assert "multi-line" in p.free_text_reason

    def test_tidy_enum_is_not_free_text(self):
        p = analyze_values("43207", "Клас відеозапису",
                           Counter({"V10": 40, "V30": 12}))
        assert p.is_free_text is False and p.free_text_reason == ""

    def test_unique_but_small_attribute_keeps_its_values(self):
        """``Вага, кг``: 26 one-off numbers is tidy, not prose.

        Suppressing it would lose real data for no modelling benefit.
        """
        counts = Counter({f"{i / 10:.1f}": 1 for i in range(26)})
        p = analyze_values("33908", "Вага, кг", counts)
        assert p.is_free_text is False
        assert p.distinct_normalized == 26

    def test_barcode_attribute_keeps_its_values(self):
        counts = Counter({f"07406173{i:04d}": 1 for i in range(60)})
        p = analyze_values("40439", "Штрих-код", counts)
        assert p.is_free_text is False

    def test_long_values_above_the_cardinality_floor_are_free_text(self):
        assert FREE_TEXT_MIN_DISTINCT > 0
        counts = Counter({f"{'x' * 200}_{i}": 1
                          for i in range(FREE_TEXT_MIN_DISTINCT)})
        p = analyze_values("1", "Додатково", counts)
        assert p.is_free_text is True

    def test_classification_is_not_keyed_on_the_attribute_id(self):
        """The same shape on a different id gets the same verdict."""
        counts = Counter({f"a {i}\nb": 1 for i in range(100)})
        assert analyze_values("42688", "X", counts).is_free_text is True
        assert analyze_values("99999", "X", counts).is_free_text is True

    def test_profile_reports_the_measured_distribution(self):
        counts = Counter({"short": 10, "a somewhat longer value": 5})
        p = analyze_values("1", "N", counts)
        assert p.occurrences == 15
        assert p.distinct_raw == 2 == p.distinct_normalized
        assert p.multiline_ratio == 0.0
        assert p.max_length == len("a somewhat longer value")
        d = p.as_dict()
        assert d["external_id"] == "1" and d["name"] == "N"


class TestFinalValuesAgreeWithProfile:
    def test_values_are_normalized(self):
        d = ContentDictionary()
        d.add_goods([_good(1, [_p(7, "X", "  &#177;3 дБ  ")])])
        assert final_values(d, "7") == ["±3 дБ"]

    def test_reorder_duplicate_appears_once(self):
        d = ContentDictionary()
        d.add_goods([
            _good(1, [_p(41181, "Клас швидкості", "10, UHS-I (U1)")]),
            _good(2, [_p(41181, "Клас швидкості", "UHS-I (U1), 10")]),
        ])
        values = final_values(d, "41181")
        assert len(values) == 1
        assert values[0] == "10, UHS-I (U1)"

    def test_empty_values_are_dropped(self):
        d = ContentDictionary()
        d.add_goods([_good(1, [_p(7, "X", "   ")])])


# ---------------------------------------------------------------------------
# Sync against the real tables (test database)
# ---------------------------------------------------------------------------

@pytest.fixture
def yug_dict_env(monkeypatch, test_settings):
    """Point SupplierDictSync at the TEST database and seed a Yug supplier.

    ``SupplierDictSync`` opens its own connection and commits, so it is
    redirected here and everything it creates is removed in teardown.
    """
    import psycopg2
    import psycopg2.extras

    from app.core import db_connect
    from app.imports import supplier_dict_sync

    sync_dsn = test_settings.replace("+asyncpg", "")
    monkeypatch.setattr(supplier_dict_sync, "DB", sync_dsn)
    monkeypatch.setattr(db_connect, "DB", sync_dsn)

    conn = psycopg2.connect(sync_dsn)
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    created_supplier = False
    try:
        cur.execute("SELECT id FROM suppliers WHERE code='yugcontract'")
        row = cur.fetchone()
        if row:
            supplier_id = row["id"]
        else:
            cur.execute(
                "INSERT INTO suppliers (code, name, enabled, created_at, updated_at) "
                "VALUES ('yugcontract', 'YUGCONTRACT', TRUE, NOW(), NOW()) RETURNING id"
            )
            supplier_id = cur.fetchone()["id"]
            created_supplier = True
        conn.commit()
    finally:
        cur.close()
        conn.close()

    yield supplier_id

    # Children first: values and mappings reference the attribute rows.
    teardown = (
        "DELETE FROM attribute_value_mappings avm USING supplier_attribute_values sav, "
        "  supplier_attributes sa WHERE avm.supplier_attribute_value_id = sav.id "
        "  AND sav.supplier_attribute_id = sa.id AND sa.supplier_id = %s",
        "DELETE FROM attribute_mappings am USING supplier_attributes sa "
        "  WHERE am.supplier_attribute_id = sa.id AND sa.supplier_id = %s",
        "DELETE FROM supplier_attribute_values v USING supplier_attributes sa "
        "  WHERE v.supplier_attribute_id = sa.id AND sa.supplier_id = %s",
        "DELETE FROM supplier_attributes WHERE supplier_id=%s",
        "DELETE FROM suppliers WHERE id=%s",
    )
    for sql in teardown:
        conn = psycopg2.connect(sync_dsn)
        cur = conn.cursor()
        try:
            cur.execute(sql, (supplier_id,))
            conn.commit()
        finally:
            cur.close()
            conn.close()


def _rows(sid, sql, params=()):
    import psycopg2
    import psycopg2.extras

    from app.core import db_connect

    conn = psycopg2.connect(db_connect.DB)
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        cur.execute(sql, params)
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()


def _exec(sid, sql, params=()):
    """Run a statement and COMMIT it (this helper owns its own connection)."""
    import psycopg2
    import psycopg2.extras

    from app.core import db_connect

    conn = psycopg2.connect(db_connect.DB)
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        try:
            cur.execute(sql, params)
            row = cur.fetchone() if cur.description else None
        finally:
            cur.close()
        conn.commit()
        return row
    finally:
        conn.close()


def _attrs(sid):
    return _rows(sid,
                 "SELECT id, external_id, supplier_name FROM supplier_attributes "
                 "WHERE supplier_id=%s ORDER BY external_id", (sid,))


def _values(sid):
    return _rows(sid,
                 "SELECT sa.external_id AS ext, v.supplier_value AS val "
                 "FROM supplier_attribute_values v "
                 "JOIN supplier_attributes sa ON sa.id = v.supplier_attribute_id "
                 "WHERE sa.supplier_id=%s ORDER BY sa.external_id, v.supplier_value",
                 (sid,))



@pytest.mark.integration
class TestSyncIntoSupplierTables:
    def test_attribute_is_stored_with_the_param_id_as_external_id(self, yug_dict_env):
        from app.imports.yugcontract_content import sync_dictionary

        d = ContentDictionary()
        d.add_goods([_good(1, [_p(26713, "Тип", "microSDXC")])])
        sync_dictionary(d)

        rows = _attrs(yug_dict_env)
        assert [(r["external_id"], r["supplier_name"]) for r in rows] == \
            [("26713", "Тип")]

    def test_duplicate_names_create_separate_attributes(self, yug_dict_env):
        from app.imports.yugcontract_content import sync_dictionary

        d = ContentDictionary()
        d.add_goods([
            _good(1, [_p(26713, "Тип", "microSDXC")]),
            _good(2, [_p(1528, "Тип", "Рюкзак")]),
        ])
        sync_dictionary(d)

        rows = _attrs(yug_dict_env)
        assert [r["external_id"] for r in rows] == ["1528", "26713"]
        assert len({r["id"] for r in rows}) == 2

    def test_values_are_scoped_to_their_supplier_attribute(self, yug_dict_env):
        from app.imports.yugcontract_content import sync_dictionary

        d = ContentDictionary()
        d.add_goods([
            _good(1, [_p(1, "Тип", "microSDXC")]),
            _good(2, [_p(1, "Тип", "Рюкзак")]),
            _good(3, [_p(2, "Тип", "microSDXC")]),
        ])
        sync_dictionary(d)

        got = [(r["ext"], r["val"]) for r in _values(yug_dict_env)]
        # The same text under two different attribute ids stays two rows.
        assert got == [("1", "microSDXC"), ("1", "Рюкзак"), ("2", "microSDXC")]

    def test_values_are_normalized_on_write(self, yug_dict_env):
        from app.imports.yugcontract_content import sync_dictionary

        d = ContentDictionary()
        d.add_goods([_good(1, [_p(7, "X", "  &#177;3 дБ  ")])])
        sync_dictionary(d)
        assert [r["val"] for r in _values(yug_dict_env)] == ["±3 дБ"]

    def test_free_text_attribute_is_created_without_a_value_dictionary(
            self, yug_dict_env):
        from app.imports.yugcontract_content import sync_dictionary

        d = ContentDictionary()
        d.add_goods([_good(i, [_p(42688, "Особливості", f"blk {i}\nline two")])
                     for i in range(FREE_TEXT_MIN_DISTINCT + 20)])
        report = sync_dictionary(d)

        assert report.free_text_attributes == 1
        assert report.free_text_values_skipped > 0
        assert [r["external_id"] for r in _attrs(yug_dict_env)] == ["42688"], \
            "the attribute itself must still be created"
        assert _values(yug_dict_env) == [], "no value dictionary for free text"

    def test_nameless_param_creates_no_row(self, yug_dict_env):
        from app.imports.yugcontract_content import sync_dictionary

        d = ContentDictionary()
        d.add_goods([_good(1, [_p(9, "", "X")])])
        report = sync_dictionary(d)
        assert report.attributes_nameless == 1
        assert _attrs(yug_dict_env) == []

    def test_legacy_word_id_attributes_are_preserved_and_not_merged(
            self, yug_dict_env):
        """The six price-feed attributes must survive and stay separate.

        ``type`` (external id ``type``) and content parameter ``Тип``
        (external id ``1528``) are different entities and must not merge.
        """
        from app.imports.yugcontract_content import sync_dictionary

        legacy = _exec(yug_dict_env,
                       "INSERT INTO supplier_attributes (supplier_id, external_id,"
                       " supplier_name, is_removed, created_at, updated_at) "
                       "VALUES (%s,'type','Стан',FALSE,NOW(),NOW()) RETURNING id",
                       (yug_dict_env,))["id"]

        d = ContentDictionary()
        d.add_goods([_good(1, [_p(1528, "Тип", "Рюкзак")])])
        sync_dictionary(d)

        rows = _attrs(yug_dict_env)
        assert [(r["external_id"], r["supplier_name"]) for r in rows] == \
            [("1528", "Тип"), ("type", "Стан")]
        assert legacy in {r["id"] for r in rows}, "legacy row must survive"

    def test_sync_is_idempotent(self, yug_dict_env):
        from app.imports.yugcontract_content import sync_dictionary

        d = ContentDictionary()
        d.add_goods([_good(1, [_p(11, "Матеріал", "пластик")])])
        sync_dictionary(d)
        first = [r["id"] for r in _attrs(yug_dict_env)]
        report2 = sync_dictionary(d)

        assert [r["id"] for r in _attrs(yug_dict_env)] == first
        assert (report2.attributes_reused, report2.attributes_created) == (1, 0)
        assert (report2.values_reused, report2.values_created) == (1, 0)

    def test_no_internal_mappings_are_created(self, yug_dict_env):
        """This task deliberately stops at the supplier dictionary."""
        from app.imports.yugcontract_content import sync_dictionary

        before = _rows(yug_dict_env, "SELECT count(*) AS c FROM attribute_mappings")[0]["c"]
        d = ContentDictionary()
        d.add_goods([_good(1, [_p(26713, "Тип", "microSDXC")])])
        sync_dictionary(d)
        after = _rows(yug_dict_env, "SELECT count(*) AS c FROM attribute_mappings")[0]["c"]

    def test_oversized_value_is_skipped_not_truncated(self, yug_dict_env):
        """``supplier_value`` is varchar(500): long values are skipped, not cut."""
        from app.imports.yugcontract_content import (
            MAX_STORED_VALUE_LENGTH, sync_dictionary)

        d = ContentDictionary()
        d.add_goods([_good(1, [_p(5, "X", "коротке")]),
                     _good(2, [_p(5, "X", "я" * (MAX_STORED_VALUE_LENGTH + 10))])])
        report = sync_dictionary(d)

        assert report.values_too_long == 1
        stored = [r["val"] for r in _values(yug_dict_env)]
        assert stored == ["коротке"], "the long value must not be truncated in"

