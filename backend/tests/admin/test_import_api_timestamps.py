"""Import admin API timestamp serialization (UTC Z suffix)."""
from datetime import datetime, timezone

from app.api.admin.imports import _calc_duration, _utc_iso


def test_utc_iso_from_naive_datetime():
    dt = datetime(2026, 10, 4, 19, 32, 57)
    assert _utc_iso(dt) == "2026-10-04T19:32:57Z"


def test_utc_iso_from_aware_datetime():
    dt = datetime(2026, 10, 4, 22, 32, 57, tzinfo=timezone.utc)
    assert _utc_iso(dt) == "2026-10-04T22:32:57Z"


def test_calc_duration_accepts_datetime_objects():
    started = datetime(2026, 10, 4, 10, 0, 0)
    finished = datetime(2026, 10, 4, 12, 30, 0)
    assert _calc_duration(started, finished) == 9000
