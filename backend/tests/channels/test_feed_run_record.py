"""Tests for the ``record_feed_export_run`` duration-parameter contract.

Verifies that ``duration_seconds`` flows into the SQL ``make_interval``
expression so the stored ``started_at`` precedes ``finished_at``.
"""

from unittest.mock import MagicMock, patch

import pytest


def _call(patched_connect, channel_id=2, result=None, **kw):
    from app.channels.feed_run import record_feed_export_run

    mock_conn = MagicMock()
    mock_cur = MagicMock()
    mock_cur.fetchone.return_value = {"id": 9}
    mock_conn.cursor.return_value = mock_cur
    patched_connect.return_value = mock_conn

    run_id = record_feed_export_run(
        channel_id,
        result or {"path": "/tmp/fake.xml", "product_count": 100},
        **kw,
    )

    assert run_id == 9
    return mock_cur


class TestRecordFeedExportRunDuration:
    def test_default_no_duration(self):
        """When duration_seconds is not passed, SQL uses make_interval with 0."""
        with patch("psycopg2.connect") as connect:
            cur = _call(connect)
        sql, params = cur.execute.call_args[0]
        assert "make_interval" in sql
        # last param = duration_sec = 0.0
        assert params[-1] == pytest.approx(0.0)

    def test_with_explicit_duration(self):
        """Passing duration_seconds=42.5 stores that value in the SQL params."""
        with patch("psycopg2.connect") as connect:
            cur = _call(connect, duration_seconds=42.5)
        sql, params = cur.execute.call_args[0]
        assert "make_interval" in sql
        assert params[-1] == pytest.approx(42.5)

    def test_zero_duration(self):
        """Passing duration_seconds=0.0 stores 0.0 (started_at == finished_at)."""
        with patch("psycopg2.connect") as connect:
            cur = _call(connect, duration_seconds=0.0)
        sql, params = cur.execute.call_args[0]
        assert "make_interval" in sql
        assert params[-1] == pytest.approx(0.0)


class TestRecordFeedExportRunStatus:
    def _status_of(self, connect, result, **kw):
        cur = _call(connect, result=result, **kw)
        sql, params = cur.execute.call_args[0]
        # INSERT columns: (channel_id, run_type, status, total_count, ...)
        return params[2]

    def test_no_skips_records_succeeded(self):
        with patch("psycopg2.connect") as connect:
            status = self._status_of(
                connect,
                {"path": "/tmp/f.xml", "item_count": 5,
                 "stats": {"exported": 5, "skipped": 0}},
            )
        assert status == "SUCCEEDED"

    def test_skips_record_partial_not_silent_success(self):
        """eligible=2165/exported=125 must never be an unqualified SUCCEEDED."""
        with patch("psycopg2.connect") as connect:
            status = self._status_of(
                connect,
                {"path": "/tmp/f.xml", "item_count": 125,
                 "stats": {"eligible": 2165, "exported": 125,
                           "skipped": 2040}},
            )
        assert status == "PARTIAL"

    def test_generator_status_is_respected(self):
        with patch("psycopg2.connect") as connect:
            status = self._status_of(
                connect,
                {"path": "/tmp/f.xml", "item_count": 3,
                 "stats": {"exported": 3, "skipped": 1},
                 "status": "PARTIAL"},
            )
        assert status == "PARTIAL"

    def test_explicit_status_still_wins(self):
        with patch("psycopg2.connect") as connect:
            status = self._status_of(
                connect,
                {"path": "/tmp/f.xml", "item_count": 0,
                 "stats": {"exported": 0, "skipped": 9}},
                status="FAILED",
            )
        assert status == "FAILED"