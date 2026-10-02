"""Helpers for duplicate-prevention validation.

Provides normalization + lookup functions used by both admin API endpoints
and the import runner, ensuring consistent duplicate checking across all
code paths.
"""

import re
from typing import Iterable, Optional


def normalize_name(name: str) -> str:
    """Normalize a category/attribute/value name for uniqueness comparison.

    Trims leading/trailing whitespace and lower-cases.
    """
    return name.strip().lower()


def validate_mapping_ownership(
    cur,
    supplier_attribute_ids: Iterable[int],
    expected_supplier_id: int,
) -> dict:
    """Check mapping ownership via ``supplier_attribute_id`` -> ``supplier_id``.

    This is the authoritative ownership link.  ``supplier_attributes.external_id``
    is NOT: the same ``external_id`` legitimately exists for several suppliers
    (e.g. ERC ``411`` "Поворотний екран" and DC-Link ``411`` "Оперативна пам'ять"),
    so counting rows that merely share an external_id measures nothing and
    produces false "leakage" reports.

    Returns a dict of check name -> offending row count.  All zeros means clean.
    """
    ids = list(supplier_attribute_ids)
    if not ids:
        return {}

    def _count(sql: str, extra: tuple = ()) -> int:
        cur.execute(sql, (ids,) + extra)
        return cur.fetchone()["n"]

    return {
        "missing_supplier_attribute": _count(
            "SELECT count(*) AS n FROM unnest(%s::int[]) AS t(id)"
            " WHERE NOT EXISTS (SELECT 1 FROM supplier_attributes WHERE id = t.id)"
        ),
        "wrong_supplier_ownership": _count(
            "SELECT count(*) AS n FROM unnest(%s::int[]) AS t(id)"
            " JOIN supplier_attributes s ON s.id = t.id WHERE s.supplier_id <> %s",
            (expected_supplier_id,),
        ),
        "duplicate_mappings": _count(
            "SELECT count(*) AS n FROM ("
            " SELECT supplier_attribute_id, category_id FROM attribute_mappings"
            " WHERE supplier_attribute_id = ANY(%s::int[])"
            " GROUP BY 1, 2 HAVING count(*) > 1) d"
        ),
        "invalid_attribute_target": _count(
            "SELECT count(*) AS n FROM attribute_mappings m"
            " WHERE m.supplier_attribute_id = ANY(%s::int[])"
            " AND (m.attribute_id IS NULL"
            "      OR NOT EXISTS (SELECT 1 FROM attributes WHERE id = m.attribute_id))"
        ),
        "invalid_category_target": _count(
            "SELECT count(*) AS n FROM attribute_mappings m"
            " WHERE m.supplier_attribute_id = ANY(%s::int[])"
            " AND (m.category_id IS NULL"
            "      OR NOT EXISTS (SELECT 1 FROM categories WHERE id = m.category_id))"
        ),
        "wrong_owner_values": _count(
            "SELECT count(*) AS n FROM attribute_value_mappings vm"
            " JOIN supplier_attribute_values sv ON sv.id = vm.supplier_attribute_value_id"
            " WHERE sv.supplier_attribute_id = ANY(%s::int[])"
            " AND vm.attribute_value_id IS NOT NULL"
            " AND NOT EXISTS ("
            "   SELECT 1 FROM attribute_values av"
            "   JOIN attribute_mappings m ON m.attribute_id = av.attribute_id"
            "   WHERE av.id = vm.attribute_value_id"
            "     AND m.supplier_attribute_id = sv.supplier_attribute_id)"
        ),
    }


def assert_mapping_ownership(
    cur,
    supplier_attribute_ids: Iterable[int],
    expected_supplier_id: int,
) -> dict:
    """Same checks as :func:`validate_mapping_ownership`, raising on any failure.

    Intended to be called INSIDE a :func:`transaction` block so a failed
    validation rolls the whole batch back.
    """
    report = validate_mapping_ownership(cur, supplier_attribute_ids, expected_supplier_id)
    failed = {k: v for k, v in report.items() if v}
    if failed:
        raise ValueError(f"mapping ownership validation failed: {failed}")
    return report


def normalize_name(name: str) -> str:
    """Normalize a category/attribute/value name for uniqueness comparison.

    Trims leading/trailing whitespace and lower-cases.
    """
    return name.strip().lower()


def find_duplicate_category(cur, name: str, parent_id: Optional[int],
                            exclude_id: Optional[int] = None) -> Optional[int]:
    """Return the ID of an existing category with the same normalized name
    under the same parent, excluding *exclude_id* if given.

    Returns None when no duplicate exists.

    Works with RealDictCursor (used by admin_cursor) and plain tuple cursor.
    """
    norm = normalize_name(name)
    if parent_id is None:
        sql = "SELECT id FROM categories WHERE LOWER(TRIM(name)) = %s AND parent_id IS NULL"
        params = [norm]
    else:
        sql = "SELECT id FROM categories WHERE LOWER(TRIM(name)) = %s AND parent_id = %s"
        params = [norm, parent_id]
    if exclude_id is not None:
        sql += " AND id != %s"
        params.append(exclude_id)
    cur.execute(sql, params)
    row = cur.fetchone()
    if row is None:
        return None
    return row["id"] if isinstance(row, dict) else row[0]


def find_duplicate_attribute(cur, name: str,
                             exclude_id: Optional[int] = None) -> Optional[int]:
    """Return the ID of an existing attribute with the same normalized name,
    excluding *exclude_id* if given.

    Attributes are globally unique by normalized name.
    Works with RealDictCursor and plain tuple cursor.
    """
    norm = normalize_name(name)
    sql = "SELECT id FROM attributes WHERE LOWER(TRIM(name)) = %s"
    params = [norm]
    if exclude_id is not None:
        sql += " AND id != %s"
        params.append(exclude_id)
    cur.execute(sql, params)
    row = cur.fetchone()
    if row is None:
        return None
    return row["id"] if isinstance(row, dict) else row[0]


def find_duplicate_attribute_value(cur, attribute_id: int, value: str,
                                   exclude_id: Optional[int] = None) -> Optional[int]:
    """Return the ID of an existing attribute value with the same normalized
    value for the same attribute, excluding *exclude_id* if given.

    Returns None when no duplicate exists.
    Works with RealDictCursor and plain tuple cursor.
    """
    norm = normalize_name(value)
    sql = "SELECT id FROM attribute_values WHERE attribute_id = %s AND LOWER(TRIM(value)) = %s"
    params = [attribute_id, norm]
    if exclude_id is not None:
        sql += " AND id != %s"
        params.append(exclude_id)
    cur.execute(sql, params)
    row = cur.fetchone()
    if row is None:
        return None
    return row["id"] if isinstance(row, dict) else row[0]
