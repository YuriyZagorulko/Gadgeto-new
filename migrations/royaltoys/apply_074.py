"""Royal Toys catalog + mapping seed for Alembic 074 (idempotent, supplier-scoped)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import sqlalchemy as sa

SUPPLIER_CODE = "royaltoys"
DATA_DIR = Path(__file__).resolve().parents[1] / "data" / "royaltoys"


class MigrationConflictError(RuntimeError):
    """Existing mapping points at a different target than the approved manifest."""


def _load(name: str) -> Any:
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


def _supplier_id(conn) -> int:
    row = conn.execute(
        sa.text("SELECT id FROM suppliers WHERE code = :c"),
        {"c": SUPPLIER_CODE},
    ).fetchone()
    if not row:
        raise RuntimeError(f"Supplier {SUPPLIER_CODE!r} not found — run migration 073 first")
    return int(row[0])


def _category_id_by_slug(conn, slug: str) -> int | None:
    row = conn.execute(
        sa.text("SELECT id FROM categories WHERE slug = :s"),
        {"s": slug},
    ).fetchone()
    return int(row[0]) if row else None


def _attribute_id_by_slug(conn, slug: str) -> int | None:
    row = conn.execute(
        sa.text("SELECT id FROM attributes WHERE slug = :s"),
        {"s": slug},
    ).fetchone()
    return int(row[0]) if row else None


def _upsert_supplier_category(conn, supplier_id: int, external_id: str, name: str, parent_external_id: str | None) -> int:
    row = conn.execute(
        sa.text(
            "SELECT id, supplier_name, parent_external_id FROM supplier_categories "
            "WHERE supplier_id = :sid AND external_id = :eid"
        ),
        {"sid": supplier_id, "eid": external_id},
    ).fetchone()
    if row:
        sc_id = int(row[0])
        if row[1] != name or (parent_external_id and row[2] != parent_external_id):
            conn.execute(
                sa.text(
                    "UPDATE supplier_categories SET supplier_name = :n, parent_external_id = :p, updated_at = NOW() "
                    "WHERE id = :id"
                ),
                {"n": name, "p": parent_external_id, "id": sc_id},
            )
        return sc_id
    sc_id = conn.execute(
        sa.text(
            "INSERT INTO supplier_categories "
            "(supplier_id, external_id, supplier_name, parent_external_id, is_removed, created_at, updated_at) "
            "VALUES (:sid, :eid, :n, :p, FALSE, NOW(), NOW()) RETURNING id"
        ),
        {"sid": supplier_id, "eid": external_id, "n": name, "p": parent_external_id},
    ).scalar()
    return int(sc_id)


def _upsert_supplier_attribute(conn, supplier_id: int, name: str) -> int:
    row = conn.execute(
        sa.text(
            "SELECT id FROM supplier_attributes WHERE supplier_id = :sid AND supplier_name = :n"
        ),
        {"sid": supplier_id, "n": name},
    ).fetchone()
    if row:
        return int(row[0])
    sa_id = conn.execute(
        sa.text(
            "INSERT INTO supplier_attributes "
            "(supplier_id, supplier_name, is_removed, created_at, updated_at) "
            "VALUES (:sid, :n, FALSE, NOW(), NOW()) RETURNING id"
        ),
        {"sid": supplier_id, "n": name},
    ).scalar()
    return int(sa_id)


def _ensure_category(conn, slug: str, display_name: str, parent_slug: str | None, created_slugs: set[str]) -> int:
    existing = _category_id_by_slug(conn, slug)
    if existing:
        return existing
    parent_id = _category_id_by_slug(conn, parent_slug) if parent_slug else None
    if parent_slug and parent_id is None:
        raise RuntimeError(f"Parent category slug {parent_slug!r} not found for new leaf {slug!r}")
    cid = conn.execute(
        sa.text(
            "INSERT INTO categories (name, slug, parent_id, sort_order, is_active, created_at, updated_at) "
            "VALUES (:name, :slug, :pid, 0, TRUE, NOW(), NOW()) RETURNING id"
        ),
        {"name": display_name, "slug": slug, "pid": parent_id},
    ).scalar()
    created_slugs.add(slug)
    return int(cid)


def _ensure_attribute(conn, slug: str, name: str, typ: str, created_slugs: set[str]) -> int:
    existing = _attribute_id_by_slug(conn, slug)
    if existing:
        return existing
    aid = conn.execute(
        sa.text(
            "INSERT INTO attributes (slug, name, type, is_filterable, sort_order, created_at, updated_at) "
            "VALUES (:slug, :name, :typ, TRUE, 0, NOW(), NOW()) RETURNING id"
        ),
        {"slug": slug, "name": name, "typ": typ},
    ).scalar()
    created_slugs.add(slug)
    return int(aid)


def _ensure_attribute_value(conn, attribute_id: int, value: str, value_slug: str, created: set[tuple[int, str]]) -> int:
    row = conn.execute(
        sa.text(
            "SELECT id FROM attribute_values WHERE attribute_id = :aid AND lower(trim(value)) = lower(trim(:v))"
        ),
        {"aid": attribute_id, "v": value},
    ).fetchone()
    if row:
        return int(row[0])
    slug = value_slug or value.lower().replace(" ", "-")[:48]
    av_id = conn.execute(
        sa.text(
            "INSERT INTO attribute_values (attribute_id, value, slug, sort, is_active, created_at, updated_at) "
            "VALUES (:aid, :v, :slug, 0, TRUE, NOW(), NOW()) RETURNING id"
        ),
        {"aid": attribute_id, "v": value, "slug": slug},
    ).scalar()
    created.add((attribute_id, value))
    return int(av_id)


def _insert_category_mapping(conn, sc_id: int, category_id: int) -> None:
    row = conn.execute(
        sa.text(
            "SELECT id, category_id FROM category_mappings WHERE supplier_category_id = :sc"
        ),
        {"sc": sc_id},
    ).fetchone()
    if row:
        if int(row[1]) != category_id:
            raise MigrationConflictError(
                f"category_mappings supplier_category_id={sc_id} exists with category_id={row[1]}, "
                f"expected {category_id}"
            )
        return
    conn.execute(
        sa.text(
            "INSERT INTO category_mappings (supplier_category_id, category_id, is_active, created_at, updated_at) "
            "VALUES (:sc, :cid, TRUE, NOW(), NOW())"
        ),
        {"sc": sc_id, "cid": category_id},
    )


def _insert_attribute_mapping(conn, sa_id: int, attribute_id: int) -> None:
    row = conn.execute(
        sa.text(
            "SELECT id, attribute_id FROM attribute_mappings "
            "WHERE supplier_attribute_id = :sa AND category_id IS NULL"
        ),
        {"sa": sa_id},
    ).fetchone()
    if row:
        if int(row[1]) != attribute_id:
            raise MigrationConflictError(
                f"attribute_mappings supplier_attribute_id={sa_id} default row points to attribute_id={row[1]}, "
                f"expected {attribute_id}"
            )
        return
    conn.execute(
        sa.text(
            "INSERT INTO attribute_mappings (supplier_attribute_id, attribute_id, category_id, is_active, created_at, updated_at) "
            "VALUES (:sa, :aid, NULL, TRUE, NOW(), NOW())"
        ),
        {"sa": sa_id, "aid": attribute_id},
    )


def _insert_value_mapping(conn, sa_id: int, supplier_value: str, attribute_value_id: int) -> None:
    row = conn.execute(
        sa.text(
            "SELECT id FROM supplier_attribute_values WHERE supplier_attribute_id = :sa AND supplier_value = :v"
        ),
        {"sa": sa_id, "v": supplier_value},
    ).fetchone()
    if row:
        sav_id = int(row[0])
    else:
        sav_id = conn.execute(
            sa.text(
                "INSERT INTO supplier_attribute_values "
                "(supplier_attribute_id, supplier_value, is_removed, created_at, updated_at) "
                "VALUES (:sa, :v, FALSE, NOW(), NOW()) RETURNING id"
            ),
            {"sa": sa_id, "v": supplier_value},
        ).scalar()
        sav_id = int(sav_id)
    existing = conn.execute(
        sa.text(
            "SELECT id, attribute_value_id FROM attribute_value_mappings WHERE supplier_attribute_value_id = :sav"
        ),
        {"sav": sav_id},
    ).fetchone()
    if existing:
        if int(existing[1]) != attribute_value_id:
            raise MigrationConflictError(
                f"attribute_value_mappings sav_id={sav_id} maps to av_id={existing[1]}, expected {attribute_value_id}"
            )
        return
    conn.execute(
        sa.text(
            "INSERT INTO attribute_value_mappings "
            "(supplier_attribute_value_id, attribute_value_id, is_active, created_at, updated_at) "
            "VALUES (:sav, :av, TRUE, NOW(), NOW())"
        ),
        {"sav": sav_id, "av": attribute_value_id},
    )


def _sort_categories(rows: list[dict]) -> list[dict]:
    by_slug = {r["slug"]: r for r in rows}
    ordered: list[dict] = []
    done: set[str] = set()

    def visit(slug: str) -> None:
        if slug in done or slug not in by_slug:
            return
        row = by_slug[slug]
        parent = row.get("parent_slug")
        if parent:
            visit(parent)
        if slug not in done:
            ordered.append(row)
            done.add(slug)

    for r in rows:
        visit(r["slug"])
    return ordered


def upgrade(conn) -> dict[str, int]:
    meta = _load("meta.json")
    supplier_id = _supplier_id(conn)
    created_cat_slugs: set[str] = set()
    created_attr_slugs: set[str] = set()
    created_av: set[tuple[int, str]] = set()

    for row in _load("stage0_categories.json"):
        _upsert_supplier_category(
            conn,
            supplier_id,
            row["external_id"],
            row["name"],
            row.get("parent_external_id"),
        )

    for row in _load("stage0_attributes.json"):
        _upsert_supplier_attribute(conn, supplier_id, row["name"])

    for row in _sort_categories(_load("new_categories.json")):
        _ensure_category(conn, row["slug"], row["display_name"], row.get("parent_slug"), created_cat_slugs)

    for row in _load("new_attributes.json"):
        _ensure_attribute(conn, row["slug"], row["name"], row["type"], created_attr_slugs)

    for row in _load("attribute_enum_values.json"):
        aid = _attribute_id_by_slug(conn, row["attribute_slug"])
        if aid is None:
            raise RuntimeError(f"attribute slug {row['attribute_slug']!r} missing before enum seed")
        _ensure_attribute_value(conn, aid, row["value"], row.get("value_slug") or "", created_av)

    for row in _load("category_mappings.json"):
        sc_id = conn.execute(
            sa.text(
                "SELECT id FROM supplier_categories WHERE supplier_id = :sid AND external_id = :eid"
            ),
            {"sid": supplier_id, "eid": row["rt_external_id"]},
        ).scalar()
        if not sc_id:
            raise RuntimeError(f"supplier category external_id={row['rt_external_id']!r} missing")
        slug = row["target_slug"]
        if not slug:
            raise RuntimeError(f"category mapping {row['rt_external_id']!r} has empty target_slug")
        cid = _category_id_by_slug(conn, slug)
        if cid is None:
            raise RuntimeError(f"internal category slug {slug!r} not found for RT {row['rt_external_id']!r}")
        _insert_category_mapping(conn, int(sc_id), cid)

    for row in _load("attribute_mappings.json"):
        sa_id = _upsert_supplier_attribute(conn, supplier_id, row["rt_param_name"])
        slug = row["internal_slug"]
        aid = _attribute_id_by_slug(conn, slug)
        if aid is None:
            raise RuntimeError(f"internal attribute {slug!r} not found for RT param {row['rt_param_name']!r}")
        _insert_attribute_mapping(conn, sa_id, aid)

    for row in _load("attribute_value_mappings.json"):
        if row["mapping_status"] not in ("approved", "approved_new_enum"):
            continue
        sa_id = conn.execute(
            sa.text(
                "SELECT id FROM supplier_attributes WHERE supplier_id = :sid AND supplier_name = :n"
            ),
            {"sid": supplier_id, "n": row["rt_param_name"]},
        ).scalar()
        if not sa_id:
            raise RuntimeError(f"supplier attribute {row['rt_param_name']!r} missing")
        aid = _attribute_id_by_slug(conn, row["internal_attribute_slug"])
        if aid is None:
            raise RuntimeError(f"attribute slug {row['internal_attribute_slug']!r} missing")
        av_id = _ensure_attribute_value(
            conn,
            aid,
            row["proposed_target_value"],
            row.get("proposed_target_key") or "",
            created_av,
        )
        _insert_value_mapping(conn, int(sa_id), row["rt_source_value"], av_id)

    counts = {
        "supplier_id": supplier_id,
        "stage0_categories": meta["stage0_categories"],
        "stage0_attributes": meta["stage0_attributes"],
        "category_mappings": meta["category_mappings"],
        "attribute_mappings": meta["attribute_mappings"],
        "value_mappings_total": meta["value_mappings_total"],
        "normalization_rules": meta["normalization_rules"],
        "created_categories": len(created_cat_slugs),
        "created_attributes": len(created_attr_slugs),
    }
    return counts


def _is_category_in_use(conn, category_id: int) -> bool:
    row = conn.execute(
        sa.text("SELECT 1 FROM product_categories WHERE category_id = :cid LIMIT 1"),
        {"cid": category_id},
    ).fetchone()
    return row is not None


def _is_attribute_in_use(conn, attribute_id: int) -> bool:
    row = conn.execute(
        sa.text("SELECT 1 FROM product_attributes WHERE attribute_id = :aid LIMIT 1"),
        {"aid": attribute_id},
    ).fetchone()
    return row is not None


def downgrade(conn) -> dict[str, list[str]]:
    supplier_id = _supplier_id(conn)
    new_attr_slugs = [r["slug"] for r in _load("new_attributes.json")]
    new_cat_slugs = [r["slug"] for r in _load("new_categories.json")]
    preserved_categories: list[str] = []
    preserved_attributes: list[str] = []

    conn.execute(
        sa.text(
            "DELETE FROM attribute_value_mappings m "
            "USING supplier_attribute_values v, supplier_attributes sa "
            "WHERE m.supplier_attribute_value_id = v.id AND v.supplier_attribute_id = sa.id "
            "AND sa.supplier_id = :sid"
        ),
        {"sid": supplier_id},
    )
    conn.execute(
        sa.text(
            "DELETE FROM supplier_attribute_values v "
            "USING supplier_attributes sa WHERE v.supplier_attribute_id = sa.id AND sa.supplier_id = :sid"
        ),
        {"sid": supplier_id},
    )
    conn.execute(
        sa.text(
            "DELETE FROM attribute_mappings m "
            "USING supplier_attributes sa WHERE m.supplier_attribute_id = sa.id AND sa.supplier_id = :sid"
        ),
        {"sid": supplier_id},
    )
    conn.execute(
        sa.text(
            "DELETE FROM category_mappings m "
            "USING supplier_categories sc WHERE m.supplier_category_id = sc.id AND sc.supplier_id = :sid"
        ),
        {"sid": supplier_id},
    )
    conn.execute(
        sa.text("DELETE FROM supplier_attributes WHERE supplier_id = :sid"),
        {"sid": supplier_id},
    )
    conn.execute(
        sa.text("DELETE FROM supplier_categories WHERE supplier_id = :sid"),
        {"sid": supplier_id},
    )

    if new_attr_slugs:
        for slug in new_attr_slugs:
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

    if new_cat_slugs:
        for slug in reversed([r["slug"] for r in _sort_categories(_load("new_categories.json"))]):
            cid = _category_id_by_slug(conn, slug)
            if cid is None:
                continue
            if _is_category_in_use(conn, cid):
                preserved_categories.append(slug)
                continue
            conn.execute(
                sa.text("DELETE FROM categories WHERE id = :cid"),
                {"cid": cid},
            )

    return {
        "preserved_categories": preserved_categories,
        "preserved_attributes": preserved_attributes,
    }
