"""Semantic import-job status: ``QUEUED`` must never be reported as ``STUCK``.

THE BUG THIS PINS DOWN
----------------------
``POST /imports/run-all`` inserts one ``import_jobs`` row per supplier UP-FRONT
and then executes them one after another in a single thread (``_run_all``), and
the Celery worker runs with ``--concurrency=1``.  A job therefore routinely
sits in ``QUEUED`` for tens of minutes with

    started_at        IS NULL
    heartbeat_at      IS NULL
    last_activity_at  IS NULL
    updated_at        = created_at

The stale reconciler used to fall back to ``updated_at`` whenever there was no
heartbeat, i.e. it asked "has this row been touched for 10 minutes?" -- which
for a queued row is the same as "has it been waiting for 10 minutes?".  Job
#176 (YUGCONTRACT) queued behind the long-running #175 (ERC) was rewritten to
``STALE`` and the admin UI rendered it as «Зависло».

The contract enforced here
--------------------------
    QUEUED                          -> never stale, however old
    RUNNING + fresh heartbeat       -> running
    RUNNING + started + stale beat  -> STALE (genuinely stuck)
    SUCCEEDED / FAILED / CANCELLED  -> never touched

The DB-backed tests below evaluate the REAL SQL predicate against real
PostgreSQL, so the semantics are verified rather than re-stated.
"""
from __future__ import annotations

import pytest

from app.imports.job_health import (
    DEFAULT_STALE_TIMEOUT_MIN,
    _stale_where,
    reconcile_stale_jobs,
)

#: Distinctive supplier code so the seeded rows are obvious if a rollback ever
#: fails.  Everything is created inside the transactional ``db_cursor`` fixture
#: and therefore rolled back automatically.
_SUPPLIER_CODE = "__import_job_status_test__"
_NULL = "NULL"
_TIMEOUT = "10"


# ----------------------------------------------------------------------------
# Static shape of the predicate (fast, no PostgreSQL).
# ----------------------------------------------------------------------------

class TestStalePredicateShape:
    def test_queued_is_not_eligible_for_stale(self):
        """A queued row must not be matchable at all.

        Regression guard: the old predicate was
        ``status IN ('QUEUED','RUNNING')`` with an ``updated_at`` fallback,
        which is what turned a waiting job into «Зависло».
        """
        sql = _stale_where()
        assert "QUEUED" not in sql
        assert "status = 'RUNNING'" in sql

    def test_a_job_only_goes_stale_after_it_started(self):
        """STUCK requires the worker to have picked the job up."""
        sql = _stale_where()
        assert "started_at IS NOT NULL" in sql

    def test_all_three_freshness_branches_are_preserved(self):
        """The pre-existing RUNNING staleness rules must not be weakened."""
        sql = _stale_where()
        assert "heartbeat_at IS NOT NULL AND heartbeat_at <" in sql
        assert "last_activity_at IS NOT NULL AND last_activity_at <" in sql
        assert "last_activity_at IS NULL AND updated_at <" in sql

    def test_threshold_comes_from_the_existing_setting(self, monkeypatch):
        """No new timeout knob -- IMPORT_STALE_TIMEOUT_MIN still drives it."""
        monkeypatch.setenv("IMPORT_STALE_TIMEOUT_MIN", "42")
        assert "interval '42 minutes'" in _stale_where()
        monkeypatch.delenv("IMPORT_STALE_TIMEOUT_MIN")
        assert f"interval '{DEFAULT_STALE_TIMEOUT_MIN} minutes'" in _stale_where()

    def test_reconcile_stale_jobs_uses_that_predicate(self, monkeypatch):
        """The UPDATE that rewrites rows must be built from the same rule."""
        from app.imports import job_health

        executed: dict[str, str] = {}

        class _Cursor:
            def execute(self, sql, params=None):
                executed["sql"] = sql

            def fetchall(self):
                return []

            def close(self):
                pass

        class _Conn:
            autocommit = False

            def cursor(self):
                return _Cursor()

            def close(self):
                pass

        monkeypatch.setattr(job_health.psycopg2, "connect", lambda dsn: _Conn())

        assert reconcile_stale_jobs() == []
        assert _stale_where() in executed["sql"]
        assert "'QUEUED'" not in executed["sql"]


# ----------------------------------------------------------------------------
# Real semantics against real PostgreSQL (rolled back automatically).
# ----------------------------------------------------------------------------

def _seed_supplier(cur) -> int:
    cur.execute(
        "INSERT INTO suppliers (code, name, enabled, created_at, updated_at)"
        " VALUES (%s, %s, TRUE, NOW(), NOW()) RETURNING id",
        (_SUPPLIER_CODE, "Постачальник для тесту статусів"),
    )
    return cur.fetchone()["id"]


def _age(duration: str) -> str:
    """Turn a PostgreSQL interval literal into a timestamp, or keep NULL."""
    if duration == _NULL:
        return _NULL
    return f"NOW() - interval '{duration}'"


def _seed_job(cur, supplier_id, status, *, created, started=_NULL,
              heartbeat=_NULL, activity=_NULL, updated=None) -> int:
    """Insert one job with the given age. Durations are PostgreSQL intervals.

    Leaving ``started``/``heartbeat``/``activity`` at ``NULL`` reproduces a row
    that no worker has picked up yet -- exactly what the importer writes for a
    queued job.
    """
    updated = updated or created
    cur.execute(
        f"""
        INSERT INTO import_jobs
            (supplier_id, import_type, status, started_at, heartbeat_at,
             last_activity_at, created_at, updated_at)
        VALUES (%s, 'full', %s,
                {_age(started)}, {_age(heartbeat)}, {_age(activity)},
                {_age(created)}, {_age(updated)})
        RETURNING id
        """,
        (supplier_id, status),
    )
    return cur.fetchone()["id"]


def _stale_ids(cur, ids) -> set[int]:
    """Which of ``ids`` the REAL reconciler predicate would rewrite to STALE."""
    cur.execute(
        f"SELECT id FROM import_jobs WHERE id = ANY(%s) AND {_stale_where()}",
        (list(ids),),
    )
    return {row["id"] for row in cur.fetchall()}


@pytest.mark.integration
class TestQueuedIsNotStuck:
    """An old queued job must not be reported as stuck."""

    def test_queued_job_older_than_the_timeout_stays_queued(self, db_cursor, monkeypatch):
        monkeypatch.setenv("IMPORT_STALE_TIMEOUT_MIN", _TIMEOUT)
        supplier = _seed_supplier(db_cursor)
        # created 2 h ago, never touched since: the exact #176 shape.
        job = _seed_job(db_cursor, supplier, "QUEUED", created="2 hours")
        assert _stale_ids(db_cursor, [job]) == set()

    def test_erc_running_plus_yugcontract_queued_report(self, db_cursor, monkeypatch):
        """The reported scenario: #175 running, #176 waiting behind it."""
        monkeypatch.setenv("IMPORT_STALE_TIMEOUT_MIN", _TIMEOUT)
        supplier = _seed_supplier(db_cursor)
        erc = _seed_job(
            db_cursor, supplier, "RUNNING",
            created="40 minutes", started="40 minutes",
            heartbeat="1 minute", activity="1 minute", updated="1 minute",
        )
        yugcontract = _seed_job(
            db_cursor, supplier, "QUEUED",
            created="35 minutes", updated="35 minutes",
        )
        # Neither is stale: ERC is healthy, YUGCONTRACT simply has not started.
        assert _stale_ids(db_cursor, [erc, yugcontract]) == set()

    def test_queued_job_with_a_stray_old_updated_at_is_still_queued(
            self, db_cursor, monkeypatch):
        """No timestamp of a queued row may be used against it."""
        monkeypatch.setenv("IMPORT_STALE_TIMEOUT_MIN", _TIMEOUT)
        supplier = _seed_supplier(db_cursor)
        job = _seed_job(
            db_cursor, supplier, "QUEUED",
            created="6 hours", updated="6 hours",
        )
        assert _stale_ids(db_cursor, [job]) == set()

    def test_queued_job_survives_startup_reconciliation(self, db_cursor, monkeypatch):
        """Startup reconciliation must not flush the waiting queue either."""
        monkeypatch.setenv("IMPORT_STALE_TIMEOUT_MIN", _TIMEOUT)
        supplier = _seed_supplier(db_cursor)
        job = _seed_job(db_cursor, supplier, "QUEUED", created="3 hours")
        assert _stale_ids(db_cursor, [job]) == set()


@pytest.mark.integration
class TestRunningAndStuck:
    def test_running_job_with_a_fresh_heartbeat_is_running(self, db_cursor, monkeypatch):
        monkeypatch.setenv("IMPORT_STALE_TIMEOUT_MIN", _TIMEOUT)
        supplier = _seed_supplier(db_cursor)
        job = _seed_job(
            db_cursor, supplier, "RUNNING",
            created="30 minutes", started="30 minutes",
            heartbeat="2 minutes", activity="2 minutes", updated="2 minutes",
        )
        assert _stale_ids(db_cursor, [job]) == set()

    def test_running_job_that_stopped_heartbeating_is_stuck(self, db_cursor, monkeypatch):
        monkeypatch.setenv("IMPORT_STALE_TIMEOUT_MIN", _TIMEOUT)
        supplier = _seed_supplier(db_cursor)
        job = _seed_job(
            db_cursor, supplier, "RUNNING",
            created="60 minutes", started="55 minutes",
            heartbeat="30 minutes", activity="30 minutes", updated="30 minutes",
        )
        assert _stale_ids(db_cursor, [job]) == {job}

    def test_running_job_without_heartbeat_but_stale_activity_is_stuck(
            self, db_cursor, monkeypatch):
        """Branch 2: heartbeat never written, last_activity is old."""
        monkeypatch.setenv("IMPORT_STALE_TIMEOUT_MIN", _TIMEOUT)
        supplier = _seed_supplier(db_cursor)
        job = _seed_job(
            db_cursor, supplier, "RUNNING",
            created="60 minutes", started="55 minutes",
            activity="30 minutes", updated="30 minutes",
        )
        assert _stale_ids(db_cursor, [job]) == {job}

    def test_running_job_with_no_activity_at_all_is_stuck(self, db_cursor, monkeypatch):
        """Branch 3: started, but nothing was ever recorded."""
        monkeypatch.setenv("IMPORT_STALE_TIMEOUT_MIN", _TIMEOUT)
        supplier = _seed_supplier(db_cursor)
        job = _seed_job(
            db_cursor, supplier, "RUNNING",
            created="60 minutes", started="55 minutes", updated="30 minutes",
        )
        assert _stale_ids(db_cursor, [job]) == {job}

    def test_a_job_that_never_started_is_not_stuck_even_if_marked_running(
            self, db_cursor, monkeypatch):
        """``started_at IS NULL`` means execution never began."""
        monkeypatch.setenv("IMPORT_STALE_TIMEOUT_MIN", _TIMEOUT)
        supplier = _seed_supplier(db_cursor)
        job = _seed_job(
            db_cursor, supplier, "RUNNING",
            created="60 minutes", updated="60 minutes",
        )
        assert _stale_ids(db_cursor, [job]) == set()


@pytest.mark.integration
class TestTerminalStates:
    @pytest.mark.parametrize("status", ["SUCCEEDED", "FAILED", "CANCELLED", "ABORTED"])
    def test_terminal_jobs_are_never_rewritten(self, db_cursor, monkeypatch, status):
        monkeypatch.setenv("IMPORT_STALE_TIMEOUT_MIN", _TIMEOUT)
        supplier = _seed_supplier(db_cursor)
        job = _seed_job(
            db_cursor, supplier, status,
            created="6 hours", started="6 hours",
            heartbeat="5 hours", activity="5 hours", updated="5 hours",
        )
        assert _stale_ids(db_cursor, [job]) == set()

    def test_completed_job_keeps_its_status(self, db_cursor, monkeypatch):
        monkeypatch.setenv("IMPORT_STALE_TIMEOUT_MIN", _TIMEOUT)
        supplier = _seed_supplier(db_cursor)
        job = _seed_job(
            db_cursor, supplier, "SUCCEEDED",
            created="2 hours", started="2 hours",
            heartbeat="90 minutes", activity="90 minutes", updated="90 minutes",
        )
        db_cursor.execute("SELECT status FROM import_jobs WHERE id=%s", (job,))
        assert db_cursor.fetchone()["status"] == "SUCCEEDED"
        assert _stale_ids(db_cursor, [job]) == set()
