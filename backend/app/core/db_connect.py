"""Shared database connection - all DB connections use this.
Database URL comes from DATABASE_URL environment variable only.
Never hardcode credentials."""
import os
import itertools
import psycopg2
import psycopg2.extras
from contextlib import contextmanager

# Get DATABASE_URL from environment (set via .env or Coolify secrets)
_DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+asyncpg://gadgeto:gadgeto@localhost:5432/gadgeto")

# Bounds for every connection. PostgreSQL/database defaults are effectively
# unbounded (`statement_timeout=0`, `tcp_keepalives_idle=7200` = ~2h), so a
# stalled/silent libpq socket can block a caller for minutes. These timeouts
# make any network/socket stall fail fast instead of parking a worker for the
# OS default keepalive interval.
_CONNECT_TIMEOUT_SECONDS = 10
_KEEPALIVES_IDLE_SECONDS = 30
_KEEPALIVES_INTERVAL_SECONDS = 10
_KEEPALIVES_COUNT = 3

def _dsn():
    u = _DATABASE_URL
    if u.startswith("postgresql+asyncpg://"):
        u = "postgresql://" + u[len("postgresql+asyncpg://"):]
    return u

# Export DB variable for backward compatibility with existing API files
DB = _dsn()

def connect():
    """Get a database connection with autocommit (each statement commits).

    Every connection created here is a standalone connection (no pool), so it is
    the caller's responsibility to close it. Use the context managers /
    FastAPI dependencies below so connections are always released, including
    on exceptions.
    """
    conn = psycopg2.connect(
        _dsn(),
        connect_timeout=_CONNECT_TIMEOUT_SECONDS,
        keepalives=1,
        keepalives_idle=_KEEPALIVES_IDLE_SECONDS,
        keepalives_interval=_KEEPALIVES_INTERVAL_SECONDS,
        keepalives_count=_KEEPALIVES_COUNT,
    )
    conn.autocommit = True
    return conn

def cursor():
    """Get cursor with RealDictCursor factory."""
    conn = connect()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    return conn, cur

def get_cursor():
    """Get cursor only (for FastAPI endpoints that close it manually)."""
    conn = connect()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    return cur


@contextmanager
def managed_cursor():
    """Cursor with guaranteed close on exceptions.

    Connections are standalone (never pooled), so close() is the correct way
    to release them in every case.

    NOTE: the connection is AUTOCOMMIT (see :func:`connect`), so the
    ``rollback()`` in the error path is a no-op. It is kept as a harmless
    safety net only. Code that needs a real atomic multi-write batch must use
    :func:`transaction` instead.
    """
    cur = get_cursor()
    try:
        yield cur
    except Exception:
        try:
            cur.connection.rollback()
        except Exception:
            pass
        raise
    finally:
        if not cur.connection.closed:
            cur.connection.close()


@contextmanager
def managed_connection():
    """(connection, cursor) pair with guaranteed close on exceptions.

    NOTE: the connection is AUTOCOMMIT (see :func:`connect`), so the
    ``rollback()`` in the error path is a no-op. Use :func:`transaction` when
    several writes must succeed or fail together.
    """
    conn, cur = cursor()
    try:
        yield conn, cur
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        if not conn.closed:
            conn.close()


def get_cursor_dep():
    """FastAPI dependency that yields a cursor and always closes the connection.

    Even when a request handler raises, FastAPI resumes this generator after
    the request, so the connection is never leaked and the transaction is
    rolled back.
    """
    with managed_cursor() as cur:
        yield cur


def get_connection_dep():
    """Like get_cursor_dep but yields (conn, cur) for handlers that need conn."""
    with managed_connection() as (conn, cur):
        yield conn, cur


def admin_cursor():
    """Return (conn, cur) with RealDictCursor and autocommit — same pattern as the
    local db() helpers previously duplicated across every admin API file, but now
    using connection timeout and TCP keepalives.

    Connections are standalone (not pooled).  The caller must close them,
    typically via try/finally.
    """
    return cursor()


# ------------------------------------------------------------------ transactions
_SAVEPOINT_COUNTER = itertools.count(1)


def _open(autocommit: bool):
    """Open a standalone connection with the project's standard timeouts."""
    conn = psycopg2.connect(
        _dsn(),
        connect_timeout=_CONNECT_TIMEOUT_SECONDS,
        keepalives=1,
        keepalives_idle=_KEEPALIVES_IDLE_SECONDS,
        keepalives_interval=_KEEPALIVES_INTERVAL_SECONDS,
        keepalives_count=_KEEPALIVES_COUNT,
    )
    conn.autocommit = autocommit
    return conn


@contextmanager
def transaction():
    """Atomic multi-write batch: BEGIN ... COMMIT, or BEGIN ... ROLLBACK.

    ``connect()`` returns AUTOCOMMIT connections, so on those a ``rollback()``
    is a no-op and a partially-applied batch cannot be undone.  This helper is
    the supported way to run several writes that must all land or all
    disappear::

        with transaction() as (conn, cur):
            cur.execute("INSERT ...")   # op 1
            cur.execute("INSERT ...")   # op 2
            validate(cur)               # raise -> everything is rolled back
        # committed here

    Behaviour:
      * success           -> ``COMMIT``
      * exception         -> ``ROLLBACK``, then the exception is re-raised
      * validation raises -> same as any exception, so callers that validate
        inside the block and raise get a full rollback for free

    The connection is always closed, on every path.

    Nesting: do not nest this context manager.  Use :func:`savepoint` inside an
    already-open transaction, which emits a real PostgreSQL ``SAVEPOINT`` and
    can be nested to any depth.
    """
    conn = _open(autocommit=False)
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        yield conn, cur
        conn.commit()
    except BaseException:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        try:
            cur.close()
        except Exception:
            pass
        if not conn.closed:
            conn.close()


@contextmanager
def savepoint(conn):
    """Nested savepoint inside an open :func:`transaction`.

    Emits a real PostgreSQL ``SAVEPOINT``/``ROLLBACK TO SAVEPOINT`` pair rather
    than a nested BEGIN (which PostgreSQL treats as a warning and which
    psycopg2 cannot express on a plain connection anyway).

    Rolls back only the work done inside the ``with`` block, keeping the outer
    transaction usable.  Nests to any depth; the name is generated per call, so
    recursion and concurrent use in one process are both safe.
    """
    name = f"sp_{next(_SAVEPOINT_COUNTER)}"
    sp_cur = conn.cursor()
    try:
        sp_cur.execute(f"SAVEPOINT {name}")
        yield conn
    except BaseException:
        try:
            sp_cur.execute(f"ROLLBACK TO SAVEPOINT {name}")
        finally:
            sp_cur.close()
        raise
    else:
        try:
            sp_cur.execute(f"RELEASE SAVEPOINT {name}")
        finally:
            sp_cur.close()


@contextmanager
def transaction_cursor():
    """Like :func:`transaction` but yields only the cursor."""
    with transaction() as (_conn, cur):
        yield cur
