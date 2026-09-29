"""Migration 060: decode HTML entities in YUGCONTRACT attribute values.

Runs the REAL ``upgrade()`` / ``downgrade()`` of
``migrations/versions/060_decode_yug_html_entities.py`` against the disposable
test database, seeded with exactly the audited 105-row population:

* 51 duplicate ``attribute_values`` rows (entity-encoded),
* their 51 already-decoded keep rows,
* 54 safe rows,
* the 51 ``attribute_value_mappings`` rows pointing at the duplicates.

The migration embeds its dataset, so the fixture seeds those same records from
the module itself rather than re-running a broad discovery query.  Every test
runs inside one transaction that is always rolled back.
"""

import html
import importlib.util
import os
from pathlib import Path

import pytest
import sqlalchemy as sa

from app.imports.yugcontract_mapping import _slug

pytestmark = pytest.mark.unit

_MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations" / "versions"
_MIGRATION = "060_decode_yug_html_entities"


def _load_migration():
    spec = importlib.util.spec_from_file_location(
        _MIGRATION, _MIGRATIONS / f"{_MIGRATION}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


M = _load_migration()

# Derived fixtures, computed from the migration's own dataset.
ATTR_IDS = sorted({c[4] for c in M.COLLISIONS} | {s[1] for s in M.SAFE_UPDATES})
DUP_IDS = [c[0] for c in M.COLLISIONS]
KEEP_IDS = [c[3] for c in M.COLLISIONS]
SAFE_IDS = [s[0] for s in M.SAFE_UPDATES]

# keep_id -> (decoded value, canonical slug)
KEEP_ROWS = {
    c[3]: (html.unescape(c[1]), _slug(html.unescape(c[1]))) for c in M.COLLISIONS
}
# mapping row id -> (duplicate id, keep id)
MAP_DUP = {m[0]: m[1] for m in M.MAPPING_SNAPSHOTS}
MAP_KEEP = {m[0]: m[2] for m in M.MAPPING_SNAPSHOTS}
SAV_IDS = sorted({m[3] for m in M.MAPPING_SNAPSHOTS})


@pytest.fixture()
def db():
    dsn = os.environ["TEST_DATABASE_URL"].replace("+asyncpg", "")
    engine = sa.create_engine(dsn)
    conn = engine.connect()
    trans = conn.begin()
    try:
        yield conn
    finally:
        trans.rollback()
        conn.close()
        engine.dispose()


def _seed(conn):
    for aid in ATTR_IDS:
        conn.execute(sa.text(
            "INSERT INTO attributes (id, name, slug, is_global, is_filterable, "
            "sort_order, created_at, updated_at) "
            "VALUES (:i, :n, :s, FALSE, FALSE, 0, NOW(), NOW())"),
            {"i": aid, "n": f"attr-{aid}", "s": f"attr-{aid}"})

    conn.execute(sa.text(
        "INSERT INTO supplier_attributes (id, supplier_name, is_removed, "
        "created_at, updated_at) VALUES (1, 'yugcontract', FALSE, NOW(), NOW())"))
    for sav in SAV_IDS:
        conn.execute(sa.text(
            "INSERT INTO supplier_attribute_values (id, supplier_attribute_id, "
            "supplier_value, is_removed, created_at, updated_at) "
            "VALUES (:i, 1, :v, FALSE, NOW(), NOW())"),
            {"i": sav, "v": f"supplier-value-{sav}"})

    rows = []
    for (dup_id, value, slug, _k, attribute_id, is_active, sort) in M.COLLISIONS:
        rows.append({"i": dup_id, "a": attribute_id, "v": value, "s": slug,
                     "so": sort, "ac": is_active})
    for (vid, attribute_id, orig, _d, slug, _n) in M.SAFE_UPDATES:
        rows.append({"i": vid, "a": attribute_id, "v": orig, "s": slug,
                     "so": 0, "ac": True})
    for (dup_id, _v, _s, keep_id, attribute_id, _ac, _so) in M.COLLISIONS:
        kv, ks = KEEP_ROWS[keep_id]
        rows.append({"i": keep_id, "a": attribute_id, "v": kv, "s": ks,
                     "so": 0, "ac": True})
    for r in rows:
        conn.execute(sa.text(
            "INSERT INTO attribute_values (id, attribute_id, value, slug, sort, "
            "is_active, created_at, updated_at) "
            "VALUES (:i, :a, :v, :s, :so, :ac, NOW(), NOW())"), r)

    for (mid, _dup, _keep, sav, is_active, created_by) in M.MAPPING_SNAPSHOTS:
        conn.execute(sa.text(
            "INSERT INTO attribute_value_mappings (id, supplier_attribute_value_id, "
            "attribute_value_id, is_active, created_by_user_id, created_at, updated_at) "
            "VALUES (:i, :sav, :av, :ac, :cb, NOW(), NOW())"),
            {"i": mid, "sav": sav, "av": MAP_DUP[mid], "ac": is_active,
             "cb": created_by})


def _run(fn, conn):
    """Invoke upgrade()/downgrade() with alembic's op bound to our connection."""
    import alembic.op as alembic_op
    original = alembic_op.get_bind
    alembic_op.get_bind = lambda: conn
    try:
        getattr(M, fn)()
    finally:
        alembic_op.get_bind = original


def _scalar(conn, sql, **params):
    return conn.execute(sa.text(sql), params).scalar()


@pytest.fixture()
def seeded(db):
    _seed(db)
    return db


# ─────────────────────── embedded dataset integrity ───────────────────────────

class TestEmbeddedDataset:
    def test_record_counts_match_the_audit(self):
        assert len(M.COLLISIONS) == 51
        assert len(M.SAFE_UPDATES) == 54
        assert len(M.MAPPING_SNAPSHOTS) == 51
        assert len(DUP_IDS) + len(SAFE_IDS) == 105
        assert len(ATTR_IDS) == 32

    def test_ids_are_disjoint(self):
        assert not set(DUP_IDS) & set(SAFE_IDS)
        assert not set(DUP_IDS) & set(KEEP_IDS)
        assert len(set(DUP_IDS)) == 51
        assert len(set(SAFE_IDS)) == 54

    def test_decoded_values_match_python_html_unescape(self):
        for (_i, _a, orig, decoded, _os, _ns) in M.SAFE_UPDATES:
            assert decoded == html.unescape(orig)
        for (_i, orig, _s, _k, _a, _ac, _so) in M.COLLISIONS:
            assert "&" in orig

    def test_regenerated_slugs_come_from_the_canonical_function(self):
        for (_i, _a, _o, decoded, orig_slug, new_slug) in M.SAFE_UPDATES:
            assert new_slug == _slug(decoded)
            assert new_slug != orig_slug


# ─────────────────────────────── upgrade ─────────────────────────────────────

class TestUpgrade:
    def test_upgrade_clears_all_html_entities(self, seeded):
        assert _scalar(seeded, "SELECT count(*) FROM attribute_values "
                              "WHERE value ~ '&[#0-9a-zA-Z]+;'") == 105
        _run("upgrade", seeded)
        assert _scalar(seeded, "SELECT count(*) FROM attribute_values "
                              "WHERE value ~ '&[#0-9a-zA-Z]+;'") == 0

    def test_54_safe_values_are_decoded_with_new_slugs(self, seeded):
        _run("upgrade", seeded)
        for (vid, _a, orig, decoded, orig_slug, new_slug) in M.SAFE_UPDATES:
            row = seeded.execute(sa.text(
                "SELECT value, slug FROM attribute_values WHERE id=:i"),
                {"i": vid}).mappings().one()
            assert row["value"] == decoded
            assert row["slug"] == new_slug
            assert row["value"] != orig

    def test_51_duplicates_are_removed(self, seeded):
        before = _scalar(seeded, "SELECT count(*) FROM attribute_values")
        _run("upgrade", seeded)
        assert _scalar(seeded, "SELECT count(*) FROM attribute_values") == before - 51
        assert _scalar(seeded, "SELECT count(*) FROM attribute_values "
                               "WHERE id = ANY(:ids)", ids=DUP_IDS) == 0

    def test_51_mapping_rows_now_point_at_keep_ids(self, seeded):
        _run("upgrade", seeded)
        for mid, keep in MAP_KEEP.items():
            got = _scalar(seeded, "SELECT attribute_value_id FROM "
                                  "attribute_value_mappings WHERE id=:i", i=mid)
            assert got == keep
        assert _scalar(seeded, "SELECT count(*) FROM attribute_value_mappings "
                               "WHERE attribute_value_id = ANY(:ids)",
                       ids=DUP_IDS) == 0

    def test_mapping_count_is_unchanged(self, seeded):
        before = _scalar(seeded, "SELECT count(*) FROM attribute_value_mappings")
        _run("upgrade", seeded)
        assert _scalar(seeded, "SELECT count(*) FROM attribute_value_mappings") == before

    def test_keep_rows_are_untouched(self, seeded):
        before = {kid: tuple(seeded.execute(sa.text(
            "SELECT value, slug, sort, is_active FROM attribute_values WHERE id=:i"),
            {"i": kid}).mappings().one()) for kid in KEEP_IDS}
        _run("upgrade", seeded)
        for kid, snapshot in before.items():
            row = seeded.execute(sa.text(
                "SELECT value, slug, sort, is_active FROM attribute_values WHERE id=:i"),
                {"i": kid}).mappings().one()
            assert tuple(row) == snapshot
            assert row["value"] == KEEP_ROWS[kid][0]

    def test_no_other_fk_tables_were_touched(self, seeded):
        snap = {t: _scalar(seeded, f"SELECT count(*) FROM {t}")
                for t in ("product_attributes", "channel_value_mappings",
                          "category_attribute_values")}
        _run("upgrade", seeded)
        for t, n in snap.items():
            assert _scalar(seeded, f"SELECT count(*) FROM {t}") == n

    def test_uniqueness_constraint_still_valid(self, seeded):
        _run("upgrade", seeded)
        dupes = _scalar(seeded, "SELECT count(*) FROM ("
                               "SELECT attribute_id, lower(TRIM(BOTH FROM value)) k "
                               "FROM attribute_values GROUP BY 1,2 "
                               "HAVING count(*)>1) t")
        assert dupes == 0


# ────────────────────────────── downgrade ────────────────────────────────────

class TestDowngrade:
    def test_downgrade_restores_every_row_and_value(self, seeded):
        ids = DUP_IDS + SAFE_IDS + KEEP_IDS
        before = {vid: tuple(seeded.execute(sa.text(
            "SELECT value, slug FROM attribute_values WHERE id=:i"),
            {"i": vid}).mappings().one()) for vid in ids}
        before_count = _scalar(seeded, "SELECT count(*) FROM attribute_values")

        _run("upgrade", seeded)
        _run("downgrade", seeded)

        assert _scalar(seeded, "SELECT count(*) FROM attribute_values") == before_count
        for vid, snapshot in before.items():
            row = seeded.execute(sa.text(
                "SELECT value, slug FROM attribute_values WHERE id=:i"),
                {"i": vid}).mappings().one()
            assert tuple(row) == snapshot

    def test_downgrade_restores_html_entities(self, seeded):
        _run("upgrade", seeded)
        _run("downgrade", seeded)
        assert _scalar(seeded, "SELECT count(*) FROM attribute_values "
                               "WHERE value ~ '&[#0-9a-zA-Z]+;'") == 105

    def test_downgrade_repoints_mappings_to_duplicates(self, seeded):
        _run("upgrade", seeded)
        _run("downgrade", seeded)
        for mid, dup in MAP_DUP.items():
            assert _scalar(seeded, "SELECT attribute_value_id FROM "
                                   "attribute_value_mappings WHERE id=:i",
                           i=mid) == dup
        assert _scalar(seeded, "SELECT count(*) FROM attribute_value_mappings "
                               "WHERE attribute_value_id = ANY(:ids)",
                       ids=KEEP_IDS) == 0

    def test_downgrade_keeps_rows_unchanged(self, seeded):
        before = {kid: tuple(seeded.execute(sa.text(
            "SELECT value, slug FROM attribute_values WHERE id=:i"),
            {"i": kid}).mappings().one()) for kid in KEEP_IDS}
        _run("upgrade", seeded)
        _run("downgrade", seeded)
        for kid, snapshot in before.items():
            assert tuple(seeded.execute(sa.text(
                "SELECT value, slug FROM attribute_values WHERE id=:i"),
                {"i": kid}).mappings().one()) == snapshot

    def test_downgrade_restores_is_active_and_sort(self, seeded):
        before = {d: tuple(seeded.execute(sa.text(
            "SELECT is_active, sort FROM attribute_values WHERE id=:i"),
            {"i": d}).mappings().one()) for d in DUP_IDS}
        _run("upgrade", seeded)
        _run("downgrade", seeded)
        for d, snapshot in before.items():
            assert tuple(seeded.execute(sa.text(
                "SELECT is_active, sort FROM attribute_values WHERE id=:i"),
                {"i": d}).mappings().one()) == snapshot

    def test_downgrade_restores_mapping_snapshot_columns(self, seeded):
        before = {mid: tuple(seeded.execute(sa.text(
            "SELECT supplier_attribute_value_id, is_active, created_by_user_id "
            "FROM attribute_value_mappings WHERE id=:i"),
            {"i": mid}).mappings().one()) for mid in MAP_DUP}
        _run("upgrade", seeded)
        _run("downgrade", seeded)
        for mid, snapshot in before.items():
            assert tuple(seeded.execute(sa.text(
                "SELECT supplier_attribute_value_id, is_active, created_by_user_id "
                "FROM attribute_value_mappings WHERE id=:i"),
                {"i": mid}).mappings().one()) == snapshot


# ─────────────────────────── safety assertions ───────────────────────────────

class TestSafetyAssertions:
    def test_upgrade_aborts_when_a_value_changed(self, seeded):
        seeded.execute(sa.text("UPDATE attribute_values SET value='tampered' "
                               "WHERE id=:i"), {"i": SAFE_IDS[0]})
        with pytest.raises(RuntimeError, match="aborts"):
            _run("upgrade", seeded)

    def test_upgrade_aborts_when_a_mapping_moved(self, seeded):
        seeded.execute(sa.text("UPDATE attribute_value_mappings "
                               "SET attribute_value_id=:k WHERE id=:i"),
                       {"i": M.MAPPING_SNAPSHOTS[0][0], "k": KEEP_IDS[0]})
        with pytest.raises(RuntimeError, match="aborts"):
            _run("upgrade", seeded)

    def test_upgrade_aborts_on_unexpected_fk_reference(self, seeded):
        # A real product row is required by the product_attributes FK.
        seeded.execute(sa.text(
            "INSERT INTO products (id, name, slug, price, currency, stock_qty, "
            "is_active, is_visible, status, created_at, updated_at) "
            "VALUES (1, 'p', 'p', 0, 'UAH', 0, TRUE, TRUE, 'PUBLISHED', "
            "NOW(), NOW())"))
        seeded.execute(sa.text(
            "INSERT INTO product_attributes (product_id, attribute_id, "
            "attribute_value_id, value_text, created_at, updated_at) "
            "SELECT 1, attribute_id, id, 'x', NOW(), NOW() "
            "FROM attribute_values WHERE id=:i"), {"i": DUP_IDS[0]})
        with pytest.raises(RuntimeError, match="unexpected"):
            _run("upgrade", seeded)

    def test_downgrade_aborts_when_a_value_was_changed(self, seeded):
        _run("upgrade", seeded)
        seeded.execute(sa.text("UPDATE attribute_values SET value='tampered' "
                               "WHERE id=:i"), {"i": SAFE_IDS[0]})
        with pytest.raises(RuntimeError, match="downgrade aborts"):
            _run("downgrade", seeded)
