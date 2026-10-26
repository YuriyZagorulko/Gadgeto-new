#!/usr/bin/env python3
"""Propose Prom category remediations from cabinet taxonomy + export coverage audit."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from app.channels.prom.category_quality import (
    ROOT_OR_PARENT_DENYLIST,
    build_parent_index,
    classify_prom_mapping,
    name_alignment_ratio,
)
from app.channels.prom.export_selection import ELIGIBLE_JOINS, ELIGIBLE_PREDICATE, select_product_ids
from app.channels.prom.feed import load_exportable_images
from app.channels.prom.portal_seed_path import resolve_repo_file
from app.core.db_connect import DB

PROM_CHANNEL_ID = 2
MIN_ALIGN = 0.80
MIN_PRODUCTS = 5

# Manual overrides when fuzzy match is misleading (internal_category_id -> (eid, name)).
MANUAL_OVERRIDES: dict[int, tuple[str, str]] = {
    842: ("15230410", "Кухонні ножі та підставки"),
}


def _load_cabinet_names() -> dict[str, str]:
    path = resolve_repo_file(Path("migrations/data/prom/portal_categories_cabinet.json"))
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = data.get("portal_categories") or []
    names: dict[str, str] = {}
    paths: dict[str, str] = {}
    for row in rows:
        eid = str(row.get("external_id") or "").strip()
        name = (row.get("name") or "").strip()
        if eid and name:
            names[eid] = name
            if row.get("path"):
                paths[eid] = str(row["path"])
    return names, paths


def _best_match(iname: str, names: dict[str, str], paths: dict[str, str]) -> tuple[float, str, str] | None:
    best: tuple[float, str, str] | None = None
    for eid, leaf in names.items():
        if eid in ROOT_OR_PARENT_DENYLIST:
            continue
        ratio = max(
            name_alignment_ratio(iname, leaf),
            name_alignment_ratio(iname, paths.get(eid, leaf)),
        )
        if best is None or ratio > best[0]:
            best = (ratio, eid, leaf)
    return best


def main() -> None:
    import psycopg2
    import psycopg2.extras

    names, paths = _load_cabinet_names()
    ext = {eid: {"name": n, "parent_external_id": None} for eid, n in names.items()}
    parents = build_parent_index(ext)

    conn = psycopg2.connect(DB)
    conn.autocommit = True
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute(
        "SELECT external_id, name, parent_external_id "
        "FROM channel_external_categories "
        "WHERE channel_id = %s AND COALESCE(taxonomy_kind, 'marketplace') = 'marketplace'",
        (PROM_CHANNEL_ID,),
    )
    ext_db = {r["external_id"]: dict(r) for r in cur.fetchall()}
    parents_db = build_parent_index(ext_db)

    ids = list(select_product_ids(cur, PROM_CHANNEL_ID))
    sql = f"""
        SELECT DISTINCT ON (p.id)
               p.id AS product_id,
               pc.category_id AS internal_category_id,
               c.slug AS internal_slug,
               c.name AS internal_category_name,
               ccm.external_category_id,
               cec.name AS prom_category_name,
               ccm.status AS map_status,
               ccm.source AS map_source,
               ccm.confidence
          {ELIGIBLE_JOINS}
          JOIN categories c ON c.id = pc.category_id
         WHERE{ELIGIBLE_PREDICATE}
           AND p.id = ANY(%(ids)s)
         ORDER BY p.id, pc.category_id
    """
    cur.execute(sql, {"channel_id": PROM_CHANNEL_ID, "ids": ids or [0]})
    rows = [dict(r) for r in cur.fetchall()]
    images = load_exportable_images(cur, [r["product_id"] for r in rows])
    export_rows = [r for r in rows if images.get(r["product_id"])]

    by_ic: dict[int, dict] = {}
    for r in export_rows:
        ic = int(r["internal_category_id"])
        q = classify_prom_mapping(
            external_category_id=r["external_category_id"],
            external_categories=ext_db,
            parent_index=parents_db,
            map_status=r["map_status"],
            map_source=r["map_source"],
            confidence=r["confidence"],
            internal_category_name=r["internal_category_name"] or "",
            prom_category_name=r["prom_category_name"] or "",
        )
        g = by_ic.setdefault(
            ic,
            {
                "internal_category_id": ic,
                "internal_slug": r["internal_slug"],
                "internal_name": r["internal_category_name"],
                "exportable_in_stock_products": 0,
                "unverified_products": 0,
                "previous_external_category_id": r["external_category_id"],
            },
        )
        g["exportable_in_stock_products"] += 1
        if not q.is_verified:
            g["unverified_products"] += 1

    proposals = []
    for g in sorted(by_ic.values(), key=lambda x: -x["unverified_products"]):
        if g["unverified_products"] < MIN_PRODUCTS:
            continue
        ic = int(g["internal_category_id"])
        if ic in MANUAL_OVERRIDES:
            eid, ename = MANUAL_OVERRIDES[ic]
            align = name_alignment_ratio(g["internal_name"] or "", ename)
        else:
            match = _best_match(g["internal_name"] or "", names, paths)
            if not match or match[0] < MIN_ALIGN:
                continue
            align, eid, ename = match
        if eid == str(g["previous_external_category_id"]):
            continue
        proposals.append({
            "internal_category_id": g["internal_category_id"],
            "internal_slug": g["internal_slug"],
            "internal_name": g["internal_name"],
            "exportable_in_stock_products": g["exportable_in_stock_products"],
            "unverified_products": g["unverified_products"],
            "previous_external_category_id": g["previous_external_category_id"],
            "external_category_id": eid,
            "external_category_name": ename,
            "confidence": round(min(0.95, 0.75 + align / 4), 2),
            "name_alignment": round(align, 3),
            "rationale": f"cabinet_taxonomy name/path alignment {align:.2f}",
        })

    json.dump({"prom_category_mappings": proposals}, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
