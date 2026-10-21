"""Process-wide lock for Royal Toys browser export (one export at a time)."""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path

from app.core.config import settings as core_settings


class RoyalToysImportBusyError(RuntimeError):
    """Another Royal Toys import is already driving the browser export."""


def _lock_path() -> Path:
    feeds_dir = core_settings.SUPPLIER_FEEDS_DIR or "/data/feeds"
    lock_dir = Path(feeds_dir) / "royaltoys"
    lock_dir.mkdir(parents=True, exist_ok=True)
    return lock_dir / "import.lock"


@contextmanager
def royal_toys_import_lock():
    """Exclusive flock for the Royal Toys download/generation flow."""
    import fcntl

    path = _lock_path()
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RoyalToysImportBusyError(
                "Royal Toys import already in progress (browser export lock)"
            ) from exc
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
