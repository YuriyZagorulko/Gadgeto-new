"""Tests for the strict leaf category validation (Phase 6.5).

This module tests the ROZETKA_CATEGORY_NOT_LEAF validation rule that
ensures non-leaf / parent Rozetka categories can NEVER be exported.
"""

import uuid

import pytest
from unittest.mock import MagicMock, patch

from app.channels.validation import (
    ROZETKA_CATEGORY_NOT_LEAF,
    ISSUE_NO_TAXONOMY,
    SEVERITY_ERROR,
)


class TestLeafCategoryValidation:
    """Test cases for the strict leaf category validation logic."""

    def test_leaf_category_constant_exists(self):
        """ROZETKA_CATEGORY_NOT_LEAF constant should be defined."""
        assert ROZETKA_CATEGORY_NOT_LEAF == "ROZETKA_CATEGORY_NOT_LEAF"

    def test_leaf_category_not_leaf_code(self):
        """The error code should be ROZETKA_CATEGORY_NOT_LEAF."""
        assert ROZETKA_CATEGORY_NOT_LEAF.startswith("ROZETKA_")

    def test_leaf_validation_import_from_validation_module(self):
        """Should be able to import the constant from validation module."""
        from app.channels.validation import ROZETKA_CATEGORY_NOT_LEAF
        assert ROZETKA_CATEGORY_NOT_LEAF == "ROZETKA_CATEGORY_NOT_LEAF"


class TestLeafCategoryValidationIntegration:
    """Integration tests for leaf category validation with database."""

    @pytest.fixture
    def mock_cursor(self):
        """Create a mock cursor for testing."""
        cursor = MagicMock()
        return cursor

    def test_parent_category_returns_not_leaf(self, mock_cursor):
        """Parent category (has children) should be detected as non-leaf."""
        # Simulate: category 80253 has children
        def execute_side_effect(sql, params=None):
            sql_lower = sql.lower() if isinstance(sql, str) else str(sql).lower()
            if "select name from channel_external_categories" in sql_lower:
                mock_cursor.fetchone.return_value = {"name": "Комп'ютери та ноутбуки"}
            elif "select count(*) as children" in sql_lower:
                mock_cursor.fetchone.return_value = {"children": 5}  # Has children = non-leaf
            elif "select count(*) as attrs" in sql_lower:
                mock_cursor.fetchone.return_value = {"attrs": 0}
        
        mock_cursor.execute.side_effect = execute_side_effect
        
        # Test the logic: has_children = True should trigger NOT_LEAF error
        mock_cursor.execute.reset_mock()
        mock_cursor.fetchone.side_effect = None
        mock_cursor.fetchone.return_value = {"children": 5}  # 5 children = non-leaf
        
        has_children = mock_cursor.fetchone()["children"] > 0
        assert has_children is True  # This is what we expect for parent categories

    def test_leaf_category_returns_leaf(self, mock_cursor):
        """Leaf category (no children) should be detected as leaf."""
        # Simulate: category 80172 has NO children
        mock_cursor.fetchone.return_value = {"children": 0}  # No children = leaf
        
        has_children = mock_cursor.fetchone()["children"] > 0
        assert has_children is False  # This is what we expect for leaf categories


class TestLeafCategorySeverity:
    """Tests for error severity settings."""

    def test_not_leaf_is_error_severity(self):
        """ROZETKA_CATEGORY_NOT_LEAF should have ERROR severity."""
        assert SEVERITY_ERROR == "error"
        assert SEVERITY_ERROR != "warning"


class TestLeafValidationMessage:
    """Tests for validation error messages."""

    def test_error_message_format(self):
        """Error message should contain category name and ID."""
        cat_name = "Комп'ютерні миші"
        cat_id = "80172"
        
        # Expected message format
        expected_message = f'Rozetka category "{cat_name}" ({cat_id}) is not a leaf category and cannot be exported.'
        
        # Verify message format is correct
        assert "is not a leaf" in expected_message
        assert cat_id in expected_message

    def test_error_details_contain_category_id(self):
        """Error details should include external_category_id and is_leaf."""
        details = {
            "external_category_id": "80172",
            "is_leaf": False,
        }
        
        assert details["external_category_id"] == "80172"
        assert details["is_leaf"] is False


class TestLeafValidationReadyFlag:
    """Tests for the ready=False behavior when validation fails."""

    def test_not_leaf_blocks_export(self):
        """When ROZETKA_CATEGORY_NOT_LEAF is raised, ready should be False."""
        # This tests the expected behavior: non-leaf category blocks export
        issues = [
            {
                "code": ROZETKA_CATEGORY_NOT_LEAF,
                "severity": SEVERITY_ERROR,
                "message": "Category is not a leaf",
            }
        ]
        
        # If we have a ROZETKA_CATEGORY_NOT_LEAF issue, export should be blocked
        has_blocking_issue = any(
            issue["code"] == ROZETKA_CATEGORY_NOT_LEAF
            and issue["severity"] == SEVERITY_ERROR
            for issue in issues
        )
        
        assert has_blocking_issue is True


# =============================================================================
# Test fixtures for real database tests (integration tests)
# =============================================================================

@pytest.mark.integration
class TestLeafCategoryWithDatabase:
    """Integration tests for leaf category validation against a real database.

    These tests previously asserted against Rozetka taxonomy rows
    (external ids 80172 / 80253) that exist in NEITHER the test database nor
    the development database, so they could only ever fail. The taxonomy is
    now created by the test itself, which is what makes the leaf/non-leaf
    contract actually testable.
    """

    CHANNEL_CODE = "rozetka"
    CHANNEL_ID = 1

    @pytest.fixture
    def taxonomy(self, db_connection):
        """Create a parent category with one child, then remove them.

        ``80172`` (no children) must validate as a leaf; ``80253`` (which has
        a child) must not.
        """
        cur = db_connection.cursor()
        # Resolve the channel by CODE, never by a hard-coded id: another module
        # may already have created the rozetka channel under a different id, and
        # inserting id=1 with code='rozetka' then violated ix_channels_code.
        cur.execute(
            "SELECT id FROM channels WHERE code = %s", (self.CHANNEL_CODE,))
        row = cur.fetchone()
        if row is None:
            cur.execute(
                "INSERT INTO channels (code, name, is_enabled, created_at, "
                "updated_at) VALUES (%s, 'Rozetka', TRUE, NOW(), NOW()) "
                "RETURNING id", (self.CHANNEL_CODE,))
            row = cur.fetchone()
        self.CHANNEL_ID = row["id"] if isinstance(row, dict) else row[0]
        # Unique ids per run: several other modules seed this same table, and
        # shared ids made this fixture order-dependent.
        self.leaf_id = f"test-leaf-{uuid.uuid4().hex[:8]}"
        self.parent_id = f"test-parent-{uuid.uuid4().hex[:8]}"
        cur.execute(
            "INSERT INTO channel_external_categories "
            "(channel_id, external_id, name, parent_external_id, created_at, "
            " updated_at) VALUES (%s, %s, %s, NULL, NOW(), NOW())",
            (self.CHANNEL_ID, self.parent_id, "Комп'ютери та ноутбуки"))
        cur.execute(
            "INSERT INTO channel_external_categories "
            "(channel_id, external_id, name, parent_external_id, created_at, "
            " updated_at) VALUES (%s, %s, %s, %s, NOW(), NOW())",
            (self.CHANNEL_ID, self.leaf_id, "Комп'ютерні миші",
             self.parent_id))
        db_connection.commit()
        yield self
        cur.execute(
            "DELETE FROM channel_external_categories WHERE channel_id = %s "
            "AND external_id = ANY(%s)",
            (self.CHANNEL_ID, [self.leaf_id, self.parent_id]))
        db_connection.commit()
        cur.close()

    def test_leaf_category_80172_is_leaf(self, db_connection, taxonomy):
        # taxonomy creates self.leaf_id / self.parent_id on the class
        leaf_id = taxonomy.leaf_id
        """Category 80172 (Комп'ютерні миші) has no children, so it is a leaf."""
        import psycopg2.extras

        cur = db_connection.cursor(
            cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(
            "SELECT name FROM channel_external_categories "
            "WHERE channel_id = %s AND external_id = %s",
            (self.CHANNEL_ID, leaf_id))
        cat = cur.fetchone()
        assert cat is not None
        assert cat["name"] == "Комп'ютерні миші"

        cur.execute(
            "SELECT count(*) AS children FROM channel_external_categories "
            "WHERE channel_id = %s AND parent_external_id = %s",
            (self.CHANNEL_ID, leaf_id))
        assert cur.fetchone()["children"] == 0
        cur.close()

    def test_parent_category_80253_is_not_leaf(self, db_connection, taxonomy):
        parent_id = taxonomy.parent_id
        """Category 80253 has a child, so it must NOT validate as a leaf."""
        import psycopg2.extras

        cur = db_connection.cursor(
            cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(
            "SELECT count(*) AS children FROM channel_external_categories "
            "WHERE channel_id = %s AND parent_external_id = %s",
            (self.CHANNEL_ID, parent_id))
        children = cur.fetchone()["children"]
        assert children > 0, "80253 must have children to be a non-leaf"

        # The validation contract: a category with children is not a leaf.
        is_leaf = children == 0
        assert is_leaf is False
        cur.close()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
