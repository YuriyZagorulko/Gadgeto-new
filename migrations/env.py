"""Alembic environment configuration.

Import paths:
  - On the host: alembic is run from the project root with
    ``alembic -c migrations/alembic.ini <cmd>``.  The application package
    lives in ``backend/app`` and its modules import each other with ABSOLUTE
    ``app.*`` paths (151 modules), so ``backend/`` itself must be on
    ``sys.path`` -- importing ``backend.app.models`` cannot work, because
    ``backend/app/models/__init__.py`` immediately does ``from app.models...``.
    ``_BACKEND_DIR`` below adds that entry, so the import is plain ``app.*``.
  - Inside the container: ``backend/app`` is copied to ``/app/app`` and the
    working directory is ``/app``, so ``/app`` is already on ``sys.path`` and
    the same ``app.*`` import resolves unchanged.

Both layouts therefore share one import path, and no ``PYTHONPATH`` has to be
set by hand. The ``backend/`` entry is skipped when it does not exist (Docker).
"""

import asyncio
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config, create_async_engine
from sqlalchemy.pool import NullPool

# Make `import app...` work from the project root (no PYTHONPATH required).
# migrations/env.py -> project root -> backend/ -> backend/app -> `app`.
_BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if _BACKEND_DIR.is_dir() and str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.models.base import Base  # noqa: E402
from app.core.config import Settings  # noqa: E402

# Import all models so they register on Base.metadata
from app.models import *  # noqa: E402,F401,F403

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=str(Settings().DATABASE_URL),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """Use `Settings` (class) already imported at the top of this module to
    avoid a second hard-coded `backend.app` import path in the container."""
    connectable = create_async_engine(str(Settings().DATABASE_URL), poolclass=NullPool)
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
