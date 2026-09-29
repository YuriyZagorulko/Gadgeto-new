"""Regression tests for category breadcrumb traversal (no infinite loops).

These tests use the ``db_connection`` fixture from ``conftest.py``, which
provides a psycopg2 connection wrapped in an outer transaction. Every
INSERT/UPDATE/DELETE the tests perform is rolled back at teardown, so
no test data is left behind in the test database.
"""
import pytest

# All tests in this module talk to a real PostgreSQL test DB.
pytestmark = pytest.mark.integration


def _breadcrumbs_from(pid, cur):
    breadcrumbs = []
    visited = set()
    while pid and pid not in visited:
        visited.add(pid)
        cur.execute("SELECT id, name, slug, parent_id FROM categories WHERE id = %s", (pid,))
        p = cur.fetchone()
        if p:
            breadcrumbs.insert(0, {"id": p["id"], "name": p["name"], "slug": p["slug"]})
            pid = p["parent_id"]
        else:
            break
    return breadcrumbs


@pytest.fixture
def hierarchy(db_cursor):
    """A synthetic 3-level category tree, created and removed by the test.

    These tests used to read whatever categories happened to exist and skip
    when the database was empty. A test must create the state it needs, so the
    tree is built here and deleted on teardown.
    """
    import uuid

    def _mk(name, parent):
        slug = f"{name}-{uuid.uuid4().hex[:8]}"
        db_cursor.execute(
            "INSERT INTO categories (name, slug, parent_id, is_active, "
            "sort_order, created_at, updated_at) "
            "VALUES (%s, %s, %s, true, 9999, NOW(), NOW()) RETURNING id",
            (name, slug, parent))
        return db_cursor.fetchone()["id"]

    l1 = _mk("T_L1", None)
    l2 = _mk("T_L2", l1)
    l3 = _mk("T_L3", l2)
    created = [l1, l2, l3]
    yield {"l1": l1, "l2": l2, "l3": l3}
    # Children first, and drop product_categories references before the
    # categories themselves or the FK blocks the delete.
    db_cursor.execute(
        "DELETE FROM product_categories WHERE category_id = ANY(%s)", (created,))
    for cid in sorted(created, reverse=True):
        db_cursor.execute("UPDATE categories SET parent_id = NULL WHERE id = %s",
                          (cid,))
    db_cursor.execute("DELETE FROM categories WHERE id = ANY(%s)", (created,))


def test_root_category(db_cursor, hierarchy):
    """A root category (parent_id IS NULL) yields no breadcrumbs.

    The traversal is seeded with the category's PARENT id, so a root category
    has nothing to walk and produces an empty trail.
    """
    crumbs = _breadcrumbs_from(None, db_cursor)
    assert len(crumbs) == 0
    # The root itself does have no parent, which is what makes the above true.
    db_cursor.execute(
        "SELECT parent_id FROM categories WHERE id = %s", (hierarchy["l1"],))
    assert db_cursor.fetchone()["parent_id"] is None


def test_child_category(db_cursor, hierarchy):
    """A direct child category produces one breadcrumb pointing at its parent.

    ``_breadcrumbs_from`` builds the trail ROOT-FIRST (it inserts each
    ancestor at position 0), so the root is crumbs[0].
    """
    crumbs = _breadcrumbs_from(hierarchy["l2"], db_cursor)
    assert len(crumbs) >= 1
    assert crumbs[0]["id"] == hierarchy["l1"]


def test_multi_level_category(db_cursor, hierarchy):
    """A category at depth 3+ yields at least two breadcrumbs."""
    crumbs = _breadcrumbs_from(hierarchy["l3"], db_cursor)
    assert len(crumbs) >= 2
    assert crumbs[0]["id"] == hierarchy["l1"]
    assert crumbs[1]["id"] == hierarchy["l2"]


def test_cycle_detection(db_cursor):
    """A self-referential cycle is detected without hanging.

    The test creates two synthetic categories (``T_CYC_A`` and
    ``T_CYC_B``) and wires them into a cycle. The cycle is detected in
    fewer than ``max_iter`` iterations. INSERT/UPDATE/DELETE are all
    rolled back by the ``db_connection`` fixture when the test ends.
    """
    db_cursor.execute(
        "INSERT INTO categories (name, slug, parent_id, is_active, sort_order, created_at, updated_at) "
        "VALUES ('T_CYC_A', 't-cycle-a', NULL, true, 9999, NOW(), NOW()) RETURNING id"
    )
    a_id = db_cursor.fetchone()["id"]
    db_cursor.execute(
        "INSERT INTO categories (name, slug, parent_id, is_active, sort_order, created_at, updated_at) "
        "VALUES ('T_CYC_B', 't-cycle-b', %s, true, 9999, NOW(), NOW()) RETURNING id",
        (a_id,),
    )
    b_id = db_cursor.fetchone()["id"]
    db_cursor.execute(
        "UPDATE categories SET parent_id = %s WHERE id = %s", (b_id, a_id)
    )

    pid = b_id
    visited = set()
    count = 0
    max_iter = 20
    while pid and pid not in visited and count < max_iter:
        visited.add(pid)
        count += 1
        db_cursor.execute(
            "SELECT id, parent_id FROM categories WHERE id = %s", (pid,)
        )
        p = db_cursor.fetchone()
        if p:
            pid = p["parent_id"]
        else:
            break
    assert count < max_iter, f"Cycle: exceeded {max_iter} iterations"
    assert pid in visited
    # No explicit DELETE needed: the outer transaction is rolled back.


def test_product_no_infinite_loop(db_cursor, hierarchy):
    """A product's category breadcrumb traversal terminates.

    The product and its category link are created by the test; the previous
    version searched for any pre-existing product and skipped when the test
    database was empty, so it never actually exercised the traversal.
    """
    import uuid

    slug = f"T_PROD-{uuid.uuid4().hex[:8]}"
    db_cursor.execute(
        "INSERT INTO products (name, slug, price, currency, stock_qty, status, "
        "is_active, is_visible, created_at, updated_at) "
        "VALUES ('T_PROD', %s, 1000, 'UAH', 1, 'PUBLISHED', true, true, "
        "NOW(), NOW()) RETURNING id", (slug,))
    prod_id = db_cursor.fetchone()["id"]
    db_cursor.execute(
        "INSERT INTO product_categories (product_id, category_id, created_at, "
        "updated_at) VALUES (%s, %s, NOW(), NOW())",
        (prod_id, hierarchy["l2"]))
    db_cursor.execute(
        "SELECT c.id, c.parent_id FROM product_categories pc "
        "JOIN categories c ON c.id = pc.category_id "
        "WHERE pc.product_id = %s", (prod_id,))
    cats = db_cursor.fetchall()
    assert len(cats) > 0
    crumbs = _breadcrumbs_from(cats[0]["parent_id"], db_cursor)
    assert len(crumbs) >= 1
