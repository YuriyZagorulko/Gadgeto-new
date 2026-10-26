#!/usr/bin/env python3
"""Rank unverified Prom export categories with cabinet taxonomy candidates (read-only)."""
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
from app.channels.prom.portal_seed_path import resolve_repo_root
from app.core.db_connect import DB

PROM_CHANNEL_ID = 2
TOP_CANDIDATES = 3


def _load_cabinet() -> tuple[dict[str, str], dict[str, str]]:
    path = resolve_repo_root() / "migrations/data/prom/portal_categories_cabinet.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    names: dict[str, str] = {}
    paths: dict[str, str] = {}
    for row in data.get("portal_categories") or []:
        eid = str(row.get("external_id") or "").strip()
        name = (row.get("name") or "").strip()
        if eid and name:
            names[eid] = name
            if row.get("path"):
                paths[eid] = str(row["path"])
    return names, paths


def _candidates(
    iname: str,
    names: dict[str, str],
    paths: dict[str, str],
    *,
    top_n: int = TOP_CANDIDATES,
) -> list[dict]:
    scored: list[tuple[float, str, str, str]] = []
    for eid, leaf in names.items():
        if eid in ROOT_OR_PARENT_DENYLIST:
            continue
        path = paths.get(eid, leaf)
        r_leaf = name_alignment_ratio(iname, leaf)
        r_path = name_alignment_ratio(iname, path)
        ratio = max(r_leaf, r_path)
        scored.append((ratio, eid, leaf, path))
    scored.sort(key=lambda x: (-x[0], x[1]))
    out = []
    for ratio, eid, leaf, path in scored[:top_n]:
        conf = "high" if ratio >= 0.88 else "medium" if ratio >= 0.78 else "low"
        out.append({
            "external_category_id": eid,
            "external_category_name": leaf,
            "path": path,
            "name_alignment": round(ratio, 3),
            "confidence": conf,
        })
    return out


def main() -> None:
    import psycopg2
    import psycopg2.extras

    names, paths = _load_cabinet()
    cabinet_ids = set(names)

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
                "internal_category_name": r["internal_category_name"],
                "exportable_products": 0,
                "unverified_products": 0,
                "tier_breakdown": {},
                "current_external_id": r["external_category_id"],
                "current_prom_name": r["prom_category_name"],
                "map_source": r["map_source"],
            },
        )
        g["exportable_products"] += 1
        g["tier_breakdown"][q.tier] = g["tier_breakdown"].get(q.tier, 0) + 1
        if not q.is_verified:
            g["unverified_products"] += 1
            g["unverified_reason"] = q.reason

    ranking = []
    for g in sorted(by_ic.values(), key=lambda x: -x["unverified_products"]):
        if g["unverified_products"] <= 0:
            continue
        eid = str(g["current_external_id"])
        legacy = eid not in cabinet_ids
        cands = _candidates(g["internal_category_name"] or "", names, paths)
        ranking.append({
            **g,
            "current_id_in_cabinet_xls": not legacy,
            "legacy_or_non_cabinet_id": legacy,
            "unverified_reason_tier": next(
                (t for t, c in g["tier_breakdown"].items()
                 if t not in ("verified_high", "verified_medium") and c > 0),
                "unknown",
            ),
            "additional_coverage_if_fixed": g["unverified_products"],
            "candidates": cands,
            "constraints": (
                "legacy_prom_id_not_in_cabinet_xls" if legacy else None
            ),
        })

    json.dump(
        {
            "exportable_with_images": len(export_rows),
            "unverified_internal_groups": len(ranking),
            "sum_unverified_products": sum(g["unverified_products"] for g in ranking),
            "ranking": ranking,
        },
        sys.stdout,
        ensure_ascii=False,
        indent=2,
    )
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
