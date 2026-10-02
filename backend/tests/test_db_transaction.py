"""Regression tests for atomic multi-write transactions.

These assert REAL database state after the block exits - not that
``rollback()`` was called.  The bug this guards against is that
``app.core.db_connect.connect()`` returns an AUTOCOMMIT connection, on which
``conn.rollback()`` silently does nothing, so a partially-applied batch
cannot be undone.
"""

import psycopg2
import psycopg2.extras
import pytest

from app.core.db_connect import savepoint, transaction
from app.utils.duplicate_check import (
    assert_mapping_ownership,
    validate_mapping_ownership,
)

PROBE = "_tx_atomicity_probe"


def _sync_dsn() -> str:
    from app.core.db_connect import _dsn
    return _dsn()


def _rows(tag: str) -> list:
    """Read from an INDEPENDENT connection: only committed state is visible."""
    conn = psycopg2.connect(_sync_dsn())
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(f"SELECT tag FROM {PROBE} WHERE tag = %s ORDER BY id", (tag,))
            return [r["tag"] for r in cur.fetchall()]
    finally:
        conn.close()


def _cleanup(*tags: str) -> None:
    with transaction() as (_conn, cur):
        cur.execute(f"DELETE FROM {PROBE} WHERE tag = ANY(%s)", (list(tags),))


@pytest.fixture(scope="module")
def probe_table():
    """Create a throwaway table in the TEST database, dropped afterwards."""
    conn = psycopg2.connect(_sync_dsn())
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(f"DROP TABLE IF EXISTS {PROBE}")
            cur.execute(f"CREATE TABLE {PROBE} (id serial primary key, tag text)")
        yield PROBE
    finally:
        with conn.cursor() as cur:
            cur.execute(f"DROP TABLE IF EXISTS {PROBE}")
        conn.close()


def test_transaction_commits(probe_table):
    """Success path must COMMIT, and the row must be visible afterwards."""
    with transaction() as (conn, cur):
        cur.execute(f"INSERT INTO {PROBE} (tag) VALUES (%s)", ("commit_me",))
    try:
        assert _rows("commit_me") == ["commit_me"], "committed row is not visible"
    finally:
        _cleanup("commit_me")


def test_transaction_rolls_back_on_exception(probe_table):
    """Exception path must ROLLBACK, so nothing survives."""
    with pytest.raises(RuntimeError):
        with transaction() as (conn, cur):
            cur.execute(f"INSERT INTO {PROBE} (tag) VALUES (%s)", ("rollback_me",))
            raise RuntimeError("boom")
    assert _rows("rollback_me") == [], "row survived a rolled-back transaction"

def test_mid_batch_failure_rolls_back_everything(probe_table):
    """op1 ok, op2 ok, op3 raises, op4 never runs -> nothing may persist.

    This is the exact scenario that failed during the ERC batch: writes 1..n
    had already committed because the connection was in autocommit mode.
    """
    executed = []

    with pytest.raises(RuntimeError):
        with transaction() as (conn, cur):
            cur.execute(f"INSERT INTO {PROBE} (tag) VALUES (%s)", ("op1",))
            executed.append("op1")
            cur.execute(f"INSERT INTO {PROBE} (tag) VALUES (%s)", ("op2",))
            executed.append("op2")
            raise RuntimeError("validation failed at op3")
            cur.execute(f"INSERT INTO {PROBE} (tag) VALUES (%s)", ("op4",))
            executed.append("op4")  # pragma: no cover

    assert executed == ["op1", "op2"], "op3/op4 should not have run"
    assert _rows("op1") == [], "op1 leaked past the rollback"
    assert _rows("op2") == [], "op2 leaked past the rollback"


def test_validation_failure_rolls_back(probe_table):
    """A validation that raises inside the block triggers rollback."""

    def validate(cur):
        cur.execute(f"SELECT count(*) AS n FROM {PROBE} WHERE tag = %s", ("bad",))
        assert cur.fetchone()["n"] == 0, "validation failed"

    with pytest.raises(AssertionError):
        with transaction() as (conn, cur):
            cur.execute(f"INSERT INTO {PROBE} (tag) VALUES (%s)", ("bad",))
            validate(cur)

    assert _rows("bad") == [], "validated-failure row survived"


def test_nested_savepoint_rolls_back_only_inner(probe_table):
    """savepoint() gives real nested semantics, not a naive BEGIN/BEGIN."""
    with transaction() as (conn, cur):
        cur.execute(f"INSERT INTO {PROBE} (tag) VALUES (%s)", ("outer",))
        with pytest.raises(RuntimeError):
            with savepoint(conn):
                cur.execute(f"INSERT INTO {PROBE} (tag) VALUES (%s)", ("inner",))
                raise RuntimeError("inner fails")
        cur.execute(f"INSERT INTO {PROBE} (tag) VALUES (%s)", ("after",))
    try:
        assert _rows("outer") == ["outer"]
        assert _rows("inner") == [], "savepoint did not roll back the inner work"
        assert _rows("after") == ["after"], "outer transaction did not survive"
    finally:
        _cleanup("outer", "after")


def test_transaction_is_not_autocommit(probe_table):
    """Guard the root cause: the batch connection must NOT be autocommit."""
    with pytest.raises(RuntimeError):
        with transaction() as (conn, cur):
            assert conn.autocommit is False, "transaction() must disable autocommit"
            cur.execute(f"INSERT INTO {PROBE} (tag) VALUES (%s)", ("probe_ac",))
            raise RuntimeError("force rollback")
    assert _rows("probe_ac") == []


def test_connect_remains_autocommit():
    """Existing semantics preserved: connect() must still be autocommit."""
    from app.core.db_connect import connect
    conn = connect()
    try:
        assert conn.autocommit is True
    finally:
        conn.close()


# ------------------------------------------------------------------ ownership
MARKER = "zz_ownership"


def _mk_supplier(cur, suffix):
    cur.execute(
        "INSERT INTO suppliers (code, name, enabled, created_at, updated_at)"
        " VALUES (%s, %s, TRUE, NOW(), NOW()) RETURNING id",
        (f"{MARKER}_{suffix}", f"{MARKER} {suffix}"),
    )
    return cur.fetchone()["id"]


def _mk_attribute(cur, suffix):
    cur.execute(
        "INSERT INTO attributes (slug, name, is_global, is_filterable, sort_order,"
        " created_at, updated_at) VALUES (%s, %s, TRUE, FALSE, 0, NOW(), NOW())"
        " RETURNING id",
        (f"{MARKER}_attr_{suffix}", f"{MARKER} attr {suffix}"),
    )
    return cur.fetchone()["id"]


def _mk_category(cur, suffix):
    cur.execute(
        "INSERT INTO categories (name, slug, is_active, sort_order, created_at, updated_at)"
        " VALUES (%s, %s, TRUE, 0, NOW(), NOW()) RETURNING id",
        (f"{MARKER} cat {suffix}", f"{MARKER}_cat_{suffix}"),
    )
    return cur.fetchone()["id"]


def _mk_sa(cur, supplier_id, suffix, external_id):
    cur.execute(
        "INSERT INTO supplier_attributes (supplier_id, supplier_name, is_removed,"
        " external_id, created_at, updated_at) VALUES (%s, %s, FALSE, %s, NOW(), NOW())"
        " RETURNING id",
        (supplier_id, f"{MARKER} sa {suffix}", external_id),
    )
    return cur.fetchone()["id"]


def _mk_mapping(cur, sa_id, attr_id, cat_id):
    cur.execute(
        "INSERT INTO attribute_mappings (supplier_attribute_id, attribute_id, category_id,"
        " is_active, created_at, updated_at) VALUES (%s, %s, %s, TRUE, NOW(), NOW())"
        " RETURNING id",
        (sa_id, attr_id, cat_id),
    )
    return cur.fetchone()["id"]


def _mk_av(cur, attr_id, suffix):
    cur.execute(
        "INSERT INTO attribute_values (attribute_id, value, slug, sort, is_active,"
        " created_at, updated_at) VALUES (%s, %s, %s, 0, TRUE, NOW(), NOW())"
        " RETURNING id",
        (attr_id, f"{MARKER} val {suffix}", f"{MARKER}_val_{suffix}"),
    )
    return cur.fetchone()["id"]


def _mk_sav(cur, sa_id, suffix):
    cur.execute(
        "INSERT INTO supplier_attribute_values (supplier_attribute_id, supplier_value,"
        " is_removed, created_at, updated_at) VALUES (%s, %s, FALSE, NOW(), NOW())"
        " RETURNING id",
        (sa_id, f"{MARKER} sav {suffix}"),
    )
    return cur.fetchone()["id"]


def _mk_vmap(cur, sav_id, av_id):
    cur.execute(
        "INSERT INTO attribute_value_mappings (supplier_attribute_value_id,"
        " attribute_value_id, is_active, created_at, updated_at)"
        " VALUES (%s, %s, TRUE, NOW(), NOW()) RETURNING id",
        (sav_id, av_id),
    )
    return cur.fetchone()["id"]



@pytest.fixture
def ownership_seed(db_cursor):
    """Deterministic ownership fixture, independent of any production data.

    Everything is written inside ``db_cursor``'s transaction, which the
    conftest fixture rolls back at teardown, so no rows survive the test.

    The test database is built from SQLAlchemy metadata, and the current
    ``AttributeMapping`` model omits ``category_id`` even though the column
    DOES exist in production.  We add it inside the test transaction (so the
    test exercises the real production shape) instead of changing the model.
    The ALTER is rolled back with the rest of the fixture.
    """
    cur = db_cursor
    cur.execute(
        "SELECT 1 FROM information_schema.columns"
        " WHERE table_name = 'attribute_mappings' AND column_name = 'category_id'"
    )
    if not cur.fetchone():
        cur.execute(
            "ALTER TABLE attribute_mappings"
            " ADD COLUMN category_id integer REFERENCES categories(id)"
        )

    a = _mk_supplier(cur, "a")
    b = _mk_supplier(cur, "b")
    attr_x = _mk_attribute(cur, "x")
    attr_y = _mk_attribute(cur, "y")
    cat = _mk_category(cur, "c")

    # A1 and B1 deliberately SHARE external_id '411': that is legal, and is
    # exactly what the old check misreported as cross-supplier leakage.
    sa_a = _mk_sa(cur, a, "a1", "411")
    sa_b = _mk_sa(cur, b, "b1", "411")

    _mk_mapping(cur, sa_a, attr_x, cat)   # A1 -> attr_x (correct owner/value)
    _mk_mapping(cur, sa_b, attr_x, cat)   # B1 -> attr_x

    av_ok = _mk_av(cur, attr_x, "ok")          # owned by attr_x via A1 -> correct
    _mk_vmap(cur, _mk_sav(cur, sa_a, "ok"), av_ok)

    # A2 is a separate supplier attribute so the "wrong value owner" case is
    # isolated from A1 and the two assertions cannot mask each other.
    sa_a2 = _mk_sa(cur, a, "a2", "412")
    _mk_mapping(cur, sa_a2, attr_x, cat)
    av_bad = _mk_av(cur, attr_y, "bad")        # owned by attr_y, A2 maps attr_x
    _mk_vmap(cur, _mk_sav(cur, sa_a2, "bad"), av_bad)

    return {
        "supplier_a": a, "supplier_b": b,
        "sa_a": sa_a, "sa_b": sa_b, "sa_a2": sa_a2,
        "attr_x": attr_x, "attr_y": attr_y, "cat": cat,
    }


def test_ownership_accepts_correct_owner(ownership_seed, db_cursor):
    """mapping -> supplier_attribute A1 -> supplier A, expected == A => clean."""
    report = validate_mapping_ownership(
        db_cursor, [ownership_seed["sa_a"]], ownership_seed["supplier_a"]
    )
    assert report["wrong_supplier_ownership"] == 0
    assert report["missing_supplier_attribute"] == 0
    assert report["duplicate_mappings"] == 0
    assert report["invalid_attribute_target"] == 0
    assert report["invalid_category_target"] == 0
    assert report["wrong_owner_values"] == 0, "value owned by attr_x must be accepted"
    assert assert_mapping_ownership(  # raising variant accepts the same input
        db_cursor, [ownership_seed["sa_a"]], ownership_seed["supplier_a"]
    )


def test_shared_external_id_is_not_leakage(ownership_seed, db_cursor):
    """A1 and B1 share external_id '411' under different suppliers.

    Ownership resolves through supplier_attribute_id -> supplier_id, so each
    must be reported CLEAN, not as leakage.
    """
    for supplier_id, sa_id in (
        (ownership_seed["supplier_a"], ownership_seed["sa_a"]),
        (ownership_seed["supplier_b"], ownership_seed["sa_b"]),
    ):
        report = validate_mapping_ownership(db_cursor, [sa_id], supplier_id)
        assert report["wrong_supplier_ownership"] == 0


def test_ownership_rejects_wrong_owner(ownership_seed, db_cursor):
    """B1 belongs to supplier B; asking for supplier A must fail."""
    report = validate_mapping_ownership(
        db_cursor, [ownership_seed["sa_b"]], ownership_seed["supplier_a"]
    )
    assert report["wrong_supplier_ownership"] == 1
    with pytest.raises(ValueError) as exc:
        assert_mapping_ownership(
            db_cursor, [ownership_seed["sa_b"]], ownership_seed["supplier_a"]
        )
    assert "wrong_supplier_ownership" in str(exc.value)


def test_ownership_rejects_missing_supplier_attribute(ownership_seed, db_cursor):
    """A supplier_attribute id that does not exist must be reported."""
    report = validate_mapping_ownership(
        db_cursor, [9_999_999], ownership_seed["supplier_a"]
    )
    assert report["missing_supplier_attribute"] == 1
    assert report["wrong_supplier_ownership"] == 0


def test_ownership_flags_value_of_wrong_attribute(ownership_seed, db_cursor):
    """A value mapping to a value owned by a different internal attribute fails."""
    report = validate_mapping_ownership(
        db_cursor, [ownership_seed["sa_a2"]], ownership_seed["supplier_a"]
    )
    assert report["wrong_owner_values"] == 1, "attr_y-owned value must be flagged"
    # A1 (whose value is correctly owned) stays clean, proving the check is
    # per-value and not a blanket failure.
    clean = validate_mapping_ownership(
        db_cursor, [ownership_seed["sa_a"]], ownership_seed["supplier_a"]
    )
    assert clean["wrong_owner_values"] == 0


def test_ownership_empty_input_is_noop(db_cursor):
    assert validate_mapping_ownership(db_cursor, [], 1) == {}


def test_ownership_fixtures_do_not_persist():
    """Guard that the fixtures are cleaned up (db_cursor rolls back)."""
    conn = psycopg2.connect(_sync_dsn())
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM suppliers WHERE code LIKE %s", (f"{MARKER}%",)
            )
            suppliers = cur.fetchone()[0]
            cur.execute(
                "SELECT count(*) FROM supplier_attributes WHERE supplier_name LIKE %s",
                (f"{MARKER}%",),
            )
            sa = cur.fetchone()[0]
    finally:
        conn.close()
    assert suppliers == 0, "fixture suppliers leaked into the database"
    assert sa == 0, "fixture supplier_attributes leaked into the database"
