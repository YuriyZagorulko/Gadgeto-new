"""Royal Toys mapping supplement for Alembic 076 (idempotent, supplier-scoped)."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import sqlalchemy as sa

_apply074_path = Path(__file__).resolve().parent / "apply_074.py"
_apply074_spec = importlib.util.spec_from_file_location("royaltoys_apply_074", _apply074_path)
_apply074 = importlib.util.module_from_spec(_apply074_spec)
assert _apply074_spec.loader is not None
_apply074_spec.loader.exec_module(_apply074)

_attribute_id_by_slug = _apply074._attribute_id_by_slug
_category_id_by_slug = _apply074._category_id_by_slug
_ensure_attribute = _apply074._ensure_attribute
_insert_attribute_mapping = _apply074._insert_attribute_mapping
_insert_category_mapping = _apply074._insert_category_mapping
_is_attribute_in_use = _apply074._is_attribute_in_use
_supplier_id = _apply074._supplier_id
_upsert_supplier_attribute = _apply074._upsert_supplier_attribute
_upsert_supplier_category = _apply074._upsert_supplier_category

DATA_DIR = Path(__file__).resolve().parents[1] / "data" / "royaltoys"
PAYLOAD_NAME = "supplement_076.json"


def _load() -> dict[str, Any]:
    return json.loads((DATA_DIR / PAYLOAD_NAME).read_text(encoding="utf-8"))


def upgrade(conn) -> dict[str, Any]:
    data = _load()
    supplier_id = _supplier_id(conn)
    created_attr_slugs: set[str] = set()
    stats = {
        "new_attributes": 0,
        "attribute_mappings": 0,
        "category_mappings": 0,
        "created_attr_slugs": [],
    }

    for row in data["new_attributes"]:
        _ensure_attribute(
            conn,
            row["slug"],
            row["name"],
            row["type"],
            created_attr_slugs,
        )
    stats["new_attributes"] = len(data["new_attributes"])
    stats["created_attr_slugs"] = sorted(created_attr_slugs)

    for row in data["attribute_mappings"]:
        sa_id = _upsert_supplier_attribute(conn, supplier_id, row["rt_param_name"])
        aid = _attribute_id_by_slug(conn, row["internal_slug"])
        if aid is None:
            raise RuntimeError(
                f"Internal attribute slug {row['internal_slug']!r} missing for param {row['rt_param_name']!r}"
            )
        _insert_attribute_mapping(conn, sa_id, aid)
        stats["attribute_mappings"] += 1

    for row in data["category_mappings"]:
        eid = str(row["rt_external_id"])
        sc_row = conn.execute(
            sa.text(
                "SELECT supplier_name, parent_external_id FROM supplier_categories "
                "WHERE supplier_id = :sid AND external_id = :eid"
            ),
            {"sid": supplier_id, "eid": eid},
        ).fetchone()
        if not sc_row:
            raise RuntimeError(
                f"supplier_categories missing external_id={eid} for royaltoys — run 074 first"
            )
        sc_id = _upsert_supplier_category(
            conn,
            supplier_id,
            eid,
            sc_row[0],
            sc_row[1],
        )
        cid = _category_id_by_slug(conn, row["target_slug"])
        if cid is None:
            raise RuntimeError(
                f"Target category slug {row['target_slug']!r} missing for RT category {eid}"
            )
        _insert_category_mapping(conn, sc_id, cid)
        stats["category_mappings"] += 1

    return stats


def downgrade(conn) -> dict[str, Any]:
    data = _load()
    supplier_id = _supplier_id(conn)
    removed_cm = 0
    removed_am = 0
    preserved_attributes: list[str] = []

    for row in data["category_mappings"]:
        eid = str(row["rt_external_id"])
        sc = conn.execute(
            sa.text(
                "SELECT id FROM supplier_categories WHERE supplier_id = :sid AND external_id = :eid"
            ),
            {"sid": supplier_id, "eid": eid},
        ).fetchone()
        if not sc:
            continue
        res = conn.execute(
            sa.text("DELETE FROM category_mappings WHERE supplier_category_id = :sc RETURNING id"),
            {"sc": int(sc[0])},
        )
        removed_cm += len(res.fetchall())

    for row in data["attribute_mappings"]:
        sa_row = conn.execute(
            sa.text(
                "SELECT id FROM supplier_attributes WHERE supplier_id = :sid AND supplier_name = :n"
            ),
            {"sid": supplier_id, "n": row["rt_param_name"]},
        ).fetchone()
        if not sa_row:
            continue
        aid = _attribute_id_by_slug(conn, row["internal_slug"])
        if aid is None:
            continue
        res = conn.execute(
            sa.text(
                "DELETE FROM attribute_mappings "
                "WHERE supplier_attribute_id = :sa AND category_id IS NULL AND attribute_id = :aid "
                "RETURNING id"
            ),
            {"sa": int(sa_row[0]), "aid": aid},
        )
        removed_am += len(res.fetchall())

    for row in data["new_attributes"]:
        slug = row["slug"]
        aid = _attribute_id_by_slug(conn, slug)
        if aid is None:
            continue
        if _is_attribute_in_use(conn, aid):
            preserved_attributes.append(slug)
            continue
        conn.execute(
            sa.text("DELETE FROM attribute_values WHERE attribute_id = :aid"),
            {"aid": aid},
        )
        conn.execute(
            sa.text("DELETE FROM attributes WHERE id = :aid"),
            {"aid": aid},
        )

    return {
        "removed_category_mappings": removed_cm,
        "removed_attribute_mappings": removed_am,
        "preserved_attributes": preserved_attributes,
    }
