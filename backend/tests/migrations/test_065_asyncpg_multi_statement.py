"""Regression tests for 065 asyncpg multi-statement safety (no DB required).

Migration 065 originally passed all four DDL statements to a single
``op.execute(UPGRADE_SQL)``.  The project runs Alembic through the **async**
asyncpg driver (``migrations/env.py`` -> ``create_async_engine``), and asyncpg
rejects multiple commands in one prepared statement with::

    asyncpg.exceptions.PostgresSyntaxError:
        cannot insert multiple commands into a prepared statement

That made ``alembic upgrade head`` fail on revision 065 (locally *and* inside
the production-shaped container, so it would also have failed on the next
production deploy).  The fix splits the DDL into one ``op.execute()`` call per
statement, matching the statement-by-statement style used by migration 063.

These tests load the migration source and assert the invariant statically, so a
future edit that reintroduces a multi-statement ``op.execute()`` is caught
without touching a database.
"""
from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_MIGRATION_PATH = (
    Path(__file__).resolve().parents[3] / "migrations/versions/065_product_image_storage.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("migration_065", _MIGRATION_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def mig():
    return _load_migration()


def _strip_trailing_semicolons(sql: str) -> str:
    """Return the statement with only trailing whitespace/semicolons removed."""
    return sql.strip().rstrip(";").strip()


class TestUpgradeStatements:
    def test_upgrade_has_four_statements(self, mig):
        assert len(mig.UPGRADE_STATEMENTS) == 4

    def test_each_upgrade_statement_is_single_command(self, mig):
        """No statement may contain an interior semicolon — asyncpg would reject it."""
        for stmt in mig.UPGRADE_STATEMENTS:
            assert ";" not in _strip_trailing_semicolons(stmt), (
                f"multi-statement op.execute() input rejected by asyncpg: {stmt!r}"
            )

    def test_statements_are_ordered_and_complete(self, mig):
        """The split must preserve the original DDL, in order."""
        joined = "\n".join(s.upper() for s in mig.UPGRADE_STATEMENTS)
        # Order matters: column -> its index -> table -> its index.
        assert joined.index("ALTER TABLE MEDIA_FILES") < joined.index(
            "IX_MEDIA_FILES_SOURCE_URL"
        )
        assert joined.index("IX_MEDIA_FILES_SOURCE_URL") < joined.index(
            "PRODUCT_IMAGE_FETCH_FAILURES ("
        )
        assert joined.index("PRODUCT_IMAGE_FETCH_FAILURES (") < joined.index(
            "IX_PRODUCT_IMAGE_FETCH_FAILURES_PRODUCT"
        )
        # Key clauses survive the split unchanged.
        assert "ADD COLUMN IF NOT EXISTS SOURCE_URL VARCHAR(1000) NULL" in joined
        assert "UNIQUE (SOURCE_URL, PRODUCT_ID)" in joined
        assert "WHERE PRODUCT_ID <> 0" in joined

    def test_upgrade_executes_each_statement_separately(self, mig):
        """upgrade() must call op.execute() once per statement (no batched string)."""
        tree = ast.parse(_MIGRATION_PATH.read_text())
        upgrade = next(
            n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "upgrade"
        )
        execute_calls = [
            node
            for node in ast.walk(upgrade)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "execute"
        ]
        assert execute_calls, "upgrade() must call op.execute()"
        for call in execute_calls:
            arg = call.args[0]
            # Each execute() argument is the loop variable `stmt`, never a
            # multi-line string literal built from the whole DDL block.
            assert not isinstance(arg, ast.Constant) or ";" not in str(arg.value)


class TestDowngradeStatements:
    def test_downgrade_uses_single_statement_calls(self, mig):
        """downgrade() already issues one statement per op.execute() — keep it so."""
        tree = ast.parse(_MIGRATION_PATH.read_text())
        downgrade = next(
            n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "downgrade"
        )
        execute_calls = [
            node
            for node in ast.walk(downgrade)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "execute"
        ]
        assert len(execute_calls) == 3
        for call in execute_calls:
            arg = call.args[0]
            assert isinstance(arg, ast.Constant)
            assert ";" not in str(arg.value).strip().rstrip(";").strip()
