"""Orphaned QUEUED import jobs must not block the next launch.

Catalog sync creates one QUEUED job per supplier before the chord runs.
If the worker dies, the run becomes INTERRUPTED and those jobs used to stay
QUEUED forever.  The admin guard treated every QUEUED row as active, so
IT-Link could not be started again.

These tests run the real SQL on the transactional test database.
"""
from __future__ import annotations

import json
import threading

import psycopg2
import psycopg2.extras
import pytest

from app.imports.job_health import (
    SUPPLIER_IMPORT_LOCK_CLASS,
    cancel_orphaned_queued_jobs,
    try_claim_supplier_import,
)
from app.imports.job_health import _stale_where
from tests.conftest import TEST_DATABASE_URL

_CODE = "__orphan_import_job__"


def _supplier(cur) -> int:
    cur.execute(
        "INSERT INTO suppliers (code, name, enabled, created_at, updated_at)"
        " VALUES (%s, 'orphan test', TRUE, NOW(), NOW()) RETURNING id",
        (_CODE,),
    )
    return cur.fetchone()["id"]


def _job(cur, supplier_id, status, *, created="NOW()", started="NULL") -> int:
    started_sql = "NULL" if started == "NULL" else started
    cur.execute(
        f"""
        INSERT INTO import_jobs
            (supplier_id, import_type, status, started_at, created_at, updated_at)
        VALUES (%s, 'full', %s, {started_sql}, {created}, {created})
        RETURNING id
        """,
        (supplier_id, status),
    )
    return cur.fetchone()["id"]


def _run(cur, status, job_ids) -> int:
    progress = {
        "phase": "import",
        "suppliers": [{"code": "itlink", "job_id": jid, "status": "QUEUED"}
                      for jid in job_ids],
        "exports": [],
    }
    cur.execute(
        """INSERT INTO catalog_sync_runs
               (status, trigger, progress_json, created_at, updated_at)
           VALUES (%s, 'scheduler', %s, NOW(), NOW()) RETURNING id""",
        (status, json.dumps(progress)),
    )
    return cur.fetchone()["id"]


def _status(cur, job_id) -> str:
    cur.execute("SELECT status FROM import_jobs WHERE id=%s", (job_id,))
    return cur.fetchone()["status"]


@pytest.mark.integration
class TestOrphanedQueuedJobs:
    def test_interrupted_parent_closes_queued_job(self, db_cursor, monkeypatch):
        monkeypatch.setenv("IMPORT_ORPHAN_QUEUED_TIMEOUT_MIN", "180")
        supplier = _supplier(db_cursor)
        job = _job(db_cursor, supplier, "QUEUED")
        _run(db_cursor, "INTERRUPTED", [job])
        assert job in cancel_orphaned_queued_jobs(db_cursor)
        assert _status(db_cursor, job) == "CANCELLED"

    def test_failed_parent_closes_queued_job(self, db_cursor):
        supplier = _supplier(db_cursor)
        job = _job(db_cursor, supplier, "QUEUED")
        _run(db_cursor, "FAILED", [job])
        cancel_orphaned_queued_jobs(db_cursor)
        assert _status(db_cursor, job) == "CANCELLED"

    def test_running_parent_keeps_queued_job(self, db_cursor):
        supplier = _supplier(db_cursor)
        job = _job(db_cursor, supplier, "QUEUED", created="NOW() - interval '5 hours'")
        db_cursor.execute(
            "SELECT id, progress_json FROM catalog_sync_runs"
            " WHERE status='RUNNING' LIMIT 1"
        )
        existing = db_cursor.fetchone()
        if existing:
            # The test database allows only one RUNNING catalog sync.
            # Append this job inside the test transaction; the fixture
            # rolls the row back to its previous progress.
            data = json.loads(existing["progress_json"] or "{}")
            if not isinstance(data, dict):
                data = {}
            suppliers = data.get("suppliers")
            if not isinstance(suppliers, list):
                suppliers = []
            suppliers.append({"code": "itlink", "job_id": job, "status": "QUEUED"})
            data["suppliers"] = suppliers
            db_cursor.execute(
                "UPDATE catalog_sync_runs SET progress_json=%s WHERE id=%s",
                (json.dumps(data), existing["id"]),
            )
        else:
            _run(db_cursor, "RUNNING", [job])
        cancel_orphaned_queued_jobs(db_cursor)
        assert _status(db_cursor, job) == "QUEUED"

    def test_succeeded_parent_does_not_leave_an_orphan(self, db_cursor):
        supplier = _supplier(db_cursor)
        job = _job(db_cursor, supplier, "QUEUED")
        _run(db_cursor, "SUCCEEDED", [job])
        cancel_orphaned_queued_jobs(db_cursor)
        assert _status(db_cursor, job) == "CANCELLED"

    def test_running_job_stays_for_the_existing_reconciler(self, db_cursor, monkeypatch):
        monkeypatch.setenv("IMPORT_STALE_TIMEOUT_MIN", "10")
        supplier = _supplier(db_cursor)
        job = _job(
            db_cursor, supplier, "RUNNING",
            created="NOW() - interval '40 minutes'",
            started="NOW() - interval '40 minutes'",
        )
        db_cursor.execute(
            "UPDATE import_jobs SET heartbeat_at = NOW() - interval '30 minutes'"
            " WHERE id=%s",
            (job,),
        )
        cancel_orphaned_queued_jobs(db_cursor)
        assert _status(db_cursor, job) == "RUNNING"
        db_cursor.execute(
            f"SELECT id FROM import_jobs WHERE id=%s AND {_stale_where()}",
            (job,),
        )
        assert db_cursor.fetchone()["id"] == job

    def test_old_standalone_queued_without_a_worker_is_closed(
            self, db_cursor, monkeypatch):
        monkeypatch.setenv("IMPORT_ORPHAN_QUEUED_TIMEOUT_MIN", "10")
        supplier = _supplier(db_cursor)
        job = _job(db_cursor, supplier, "QUEUED",
                   created="NOW() - interval '6 hours'")
        cancel_orphaned_queued_jobs(db_cursor)
        assert _status(db_cursor, job) == "CANCELLED"

    def test_fresh_standalone_queued_is_kept(self, db_cursor, monkeypatch):
        monkeypatch.setenv("IMPORT_ORPHAN_QUEUED_TIMEOUT_MIN", "180")
        supplier = _supplier(db_cursor)
        job = _job(db_cursor, supplier, "QUEUED")
        cancel_orphaned_queued_jobs(db_cursor)
        assert _status(db_cursor, job) == "QUEUED"

    def test_queued_behind_a_live_sibling_is_kept(self, db_cursor, monkeypatch):
        """concurrency=1: a long wait behind a fresh RUNNING job is normal."""
        monkeypatch.setenv("IMPORT_ORPHAN_QUEUED_TIMEOUT_MIN", "10")
        monkeypatch.setenv("IMPORT_STALE_TIMEOUT_MIN", "10")
        supplier = _supplier(db_cursor)
        created = "NOW() - interval '3 hours'"
        running = _job(
            db_cursor, supplier, "RUNNING", created=created,
            started="NOW() - interval '3 hours'",
        )
        db_cursor.execute(
            "UPDATE import_jobs SET heartbeat_at=NOW() WHERE id=%s", (running,),
        )
        waiting = _job(db_cursor, supplier, "QUEUED", created=created)
        cancel_orphaned_queued_jobs(db_cursor)
        assert _status(db_cursor, waiting) == "QUEUED"
        assert _status(db_cursor, running) == "RUNNING"

    def test_failed_and_cancelled_do_not_look_active(self, db_cursor):
        supplier = _supplier(db_cursor)
        failed = _job(db_cursor, supplier, "FAILED")
        cancelled = _job(db_cursor, supplier, "CANCELLED")
        cancel_orphaned_queued_jobs(db_cursor)
        assert _status(db_cursor, failed) == "FAILED"
        assert _status(db_cursor, cancelled) == "CANCELLED"
        db_cursor.execute(
            "SELECT count(*) AS c FROM import_jobs"
            " WHERE supplier_id=%s AND status IN ('QUEUED','RUNNING')",
            (supplier,),
        )
        assert db_cursor.fetchone()["c"] == 0

    def test_lost_chord_closes_every_supplier_still_queued(self, db_cursor):
        supplier = _supplier(db_cursor)
        itlink = _job(db_cursor, supplier, "QUEUED")
        royal = _job(db_cursor, supplier, "QUEUED")
        _run(db_cursor, "INTERRUPTED", [itlink, royal])
        cancel_orphaned_queued_jobs(db_cursor)
        assert _status(db_cursor, itlink) == "CANCELLED"
        assert _status(db_cursor, royal) == "CANCELLED"

    def test_terminal_transitions_call_the_closer(self):
        import inspect
        from app.deploy import recovery
        from app.tasks import state
        assert "cancel_queued_jobs_of_run" in inspect.getsource(state.finish_catalog_run)
        assert "cancel_queued_jobs_of_run" in inspect.getsource(recovery.mark_run_interrupted)
        assert "cancel_queued_jobs_of_run" in inspect.getsource(
            recovery.reconcile_stale_running_runs)


def _dsn():
    return TEST_DATABASE_URL.replace("+asyncpg", "")


@pytest.mark.integration
class TestSupplierClaim:
    def test_two_parallel_claims_create_one_job(self):
        conn = psycopg2.connect(_dsn())
        conn.autocommit = True
        cur = conn.cursor()
        supplier_id = None
        try:
            cur.execute(
                "INSERT INTO suppliers (code, name, enabled, created_at, updated_at)"
                " VALUES (%s, 'claim test', TRUE, NOW(), NOW()) RETURNING id",
                (_CODE + "_claim",),
            )
            supplier_id = cur.fetchone()[0]
            barrier = threading.Barrier(2)
            found = []

            def _claim():
                barrier.wait(timeout=5)
                found.append(try_claim_supplier_import(supplier_id, "full", None))

            threads = [threading.Thread(target=_claim) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=15)
            ids = [item for item in found if item]
            assert len(ids) == 1
            assert found.count(None) == 1
        finally:
            if supplier_id is not None:
                cur.execute("DELETE FROM import_logs WHERE job_id IN"
                            " (SELECT id FROM import_jobs WHERE supplier_id=%s)",
                            (supplier_id,))
                cur.execute("DELETE FROM import_jobs WHERE supplier_id=%s", (supplier_id,))
                cur.execute("DELETE FROM suppliers WHERE id=%s", (supplier_id,))
            cur.close()
            conn.close()

    def test_claim_works_after_the_orphan_is_closed(self):
        """The IT-Link case: once the orphan is closed, a new job can be inserted.

        The sweep also sees other QUEUED rows in this database, so the whole
        check stays in one transaction and is rolled back. Nothing is committed.
        """
        conn = psycopg2.connect(
            _dsn(), cursor_factory=psycopg2.extras.RealDictCursor,
        )
        conn.autocommit = False
        try:
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO suppliers (code, name, enabled, created_at, updated_at)"
                " VALUES (%s, 'reclaim test', TRUE, NOW(), NOW()) RETURNING id",
                (_CODE + "_reclaim",),
            )
            supplier_id = cur.fetchone()["id"]
            orphan = _job(cur, supplier_id, "QUEUED")
            _run(cur, "INTERRUPTED", [orphan])
            cancel_orphaned_queued_jobs(cur)
            assert _status(cur, orphan) == "CANCELLED"
            cur.execute(
                "SELECT id FROM import_jobs"
                " WHERE supplier_id=%s AND status IN ('QUEUED','RUNNING')",
                (supplier_id,),
            )
            assert cur.fetchone() is None
            cur.execute(
                "SELECT pg_advisory_xact_lock(%s, %s)",
                (SUPPLIER_IMPORT_LOCK_CLASS, supplier_id),
            )
            cur.execute(
                """INSERT INTO import_jobs
                       (supplier_id, import_type, status, created_at, updated_at)
                   VALUES (%s, 'full', 'QUEUED', NOW(), NOW()) RETURNING id""",
                (supplier_id,),
            )
            new_id = cur.fetchone()["id"]
            assert new_id != orphan
            assert _status(cur, new_id) == "QUEUED"
        finally:
            conn.rollback()
            conn.close()
