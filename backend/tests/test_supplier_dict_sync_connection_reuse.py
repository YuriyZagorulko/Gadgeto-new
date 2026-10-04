"""SupplierDictSync must NOT open a DB connection to serve a cache hit.

Why this exists
---------------
ERC job #168 (2026-10-03) was not hung but ran at ~2 min per content page with
the backend pinned at 60-100 % CPU.  Profiling against the live job showed
``pg_stat_database.sessions`` rising by ~8,000 for a single 500-wares page
(~27 connections/second).

The cause was ordering inside ``SupplierDictSync``: both ``sync_attribute`` and
``sync_value`` called ``psycopg2.connect(DB)`` BEFORE consulting their in-memory
cache, so a 100 % cache hit still paid a full connection setup
(fork/exec + auth + parameter negotiation).  The ERC content pass calls these
for every characteristic and every value of every ware, on every page.

These tests are DB-free: ``psycopg2.connect`` is monkeypatched to a counter that
raises, so any attempt to connect on a cache hit fails the test immediately.
"""
import pytest

from app.imports import supplier_dict_sync as sds
from app.imports.supplier_dict_sync import SupplierDictSync


@pytest.fixture
def counted(monkeypatch):
    """Count (and forbid) real connections."""
    calls = {"n": 0}

    def _boom(*a, **kw):
        calls["n"] += 1
        raise AssertionError("unexpected psycopg2.connect() on a cache hit")

    monkeypatch.setattr(sds.psycopg2, "connect", _boom)
    return calls


def _primed():
    """An instance whose caches already answer for the ids under test."""
    sync = SupplierDictSync("erc")
    sync._attr_cache["101"] = 9001
    sync._val_cache[(9001, "5001")] = 7001
    return sync


def test_sync_attribute_cache_hit_does_not_connect(counted):
    sync = _primed()
    assert sync.sync_attribute(external_id="101", name="Колір") == 9001
    assert counted["n"] == 0, "cache hit must not open a connection"


def test_sync_value_cache_hit_does_not_connect(counted):
    sync = _primed()
    assert sync.sync_value(9001, "5001", "Синій") == 7001
    assert counted["n"] == 0, "cache hit must not open a connection"


def test_repeated_hits_across_a_whole_page_never_connect(counted):
    """Reproduce the ERC pattern: the same ids repeated for every ware."""
    sync = _primed()
    for _ in range(500):                       # 500 wares per page
        sync.sync_attribute(external_id="101", name="Колір")
        sync.sync_value(9001, "5001", "Синій")
    assert counted["n"] == 0


def test_blank_external_id_still_goes_to_the_database(counted):
    """A blank/absent id has no cache key, so it must NOT be short-circuited.

    Guards against an over-eager early return that would silently skip the
    name-based fallback path for feeds without external ids.
    """
    sync = _primed()
    with pytest.raises(AssertionError):
        sync.sync_attribute(external_id=None, name="Без ID")
    assert counted["n"] == 1


def test_cache_check_is_before_connect_in_source():
    """Source-level pin: the connect must not precede EITHER cache lookup."""
    import inspect
    src = inspect.getsource(SupplierDictSync.sync_attribute)
    assert src.index("_cache.get(") < src.index("psycopg2.connect")
    src = inspect.getsource(SupplierDictSync.sync_value)
    assert src.index("_val_cache.get(") < src.index("psycopg2.connect")
    assert src.index("_val_by_key") < src.index("psycopg2.connect")


# ── NAME-KEYED CACHE (values without an external id) ────────────────────────
#
# 9 457 / 26 822 ERC supplier_attribute_values carry external_id IS NULL — every
# ERC scalar characteristic (TYPE_FLOAT / TYPE_STRING / TYPE_BOOLEAN). Those are
# cached in `_val_by_key`, and the lookup used to sit BELOW the connection, so
# every cache hit still paid a full psycopg2 connect (~1 800 per content page
# on job #170).

def _name_primed():
    sync = SupplierDictSync("erc")
    sync._val_by_key[(9001, "Синій")] = 7002
    return sync


def test_A_name_cache_hit_with_none_external_id_does_not_connect(counted):
    """A. external_id=None + cache hit -> zero connections."""
    sync = _name_primed()
    assert sync.sync_value(9001, None, "Синій") == 7002
    assert counted["n"] == 0


def test_B_name_cache_hit_with_blank_external_id_does_not_connect(counted):
    """B. blank external_id + cache hit -> zero connections."""
    sync = _name_primed()
    assert sync.sync_value(9001, "", "Синій") == 7002
    assert counted["n"] == 0
    assert sync.sync_value(9001, "   ", "Синій") == 7002
    assert counted["n"] == 0


class _Row:
    def __init__(self, d):
        self._d = d

    def __getitem__(self, k):
        return self._d[k]


class _Cursor:
    def __init__(self):
        self.executed = []
        self._rows = [_Row({"id": 8123})]

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def fetchone(self):
        return self._rows.pop(0) if self._rows else None

    def commit(self):
        pass

    def close(self):
        pass


class _Conn:
    def __init__(self, cur):
        self._cur = cur
        self.closed = False

    def cursor(self, **kw):
        return self._cur

    def commit(self):
        pass

    def close(self):
        self.closed = True


def test_C_name_cache_miss_still_queries_the_database(monkeypatch):
    """C. cache miss must still hit the DB and return the row's id."""
    cur = _Cursor()
    conn = _Conn(cur)
    monkeypatch.setattr(sds.psycopg2, "connect", lambda *a, **k: conn)
    sync = SupplierDictSync("erc")
    assert sync.sync_value(9001, None, "Новий") == 8123
    assert any("supplier_attribute_values" in sql for sql, _ in cur.executed)
    assert conn.closed is True
    # the miss populated the cache, so the next identical call is free
    assert sync.sync_value(9001, None, "Новий") == 8123
    assert len(cur.executed) == 1


def test_D_external_id_path_is_unchanged(counted):
    """D. a valid external id still takes the external-ID cache."""
    sync = _primed()
    assert sync.sync_value(9001, "5001", "Синій") == 7001
    # a value id never consults the name-keyed cache
    assert sync.sync_value(9001, "5001", "Інше") == 7001
    assert counted["n"] == 0


def test_repeated_name_hits_across_a_whole_page_never_connect(counted):
    """Reproduce the ERC pattern: the same scalar values repeat per ware."""
    sync = _name_primed()
    for _ in range(500):
        sync.sync_value(9001, None, "Синій")
    assert counted["n"] == 0
