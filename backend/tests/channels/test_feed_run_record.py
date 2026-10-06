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