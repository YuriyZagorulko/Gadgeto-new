#!/usr/bin/env python3
"""Deep Prom export category coverage audit (read-only, stdout JSON)."""
from __future__ import annotations

import json
import sys
from collections import defaultdict

from app.channels.prom.category_quality import (
    AUTO_MATCHER_MIN_CONFIDENCE,
    NAME_ALIGNMENT_MIN_RATIO,
    build_parent_index,
    classify_prom_mapping,
    name_alignment_ratio,
)
from app.channels.prom.export_selection import (
    ELIGIBLE_JOINS,
    ELIGIBLE_PREDICATE,
    select_product_ids,
)
from app.channels.prom.feed import load_exportable_images
from app.core.db_connect import DB

PROM_CHANNEL_ID = 2


def _best_prom_match(internal_name: str, prom: dict[str, str]) -> tuple[str, str, float] | None:
    best: tuple[str, str, float] | None = None
    for eid, pname in prom.items():
        ratio = name_alignment_ratio(internal_name, pname)
        if best is None or ratio > best[2]:
            best = (eid, pname, ratio)
    return best


def main() -> None:
    import psycopg2
    import psycopg2.extras

    conn = psycopg2.connect(DB)
    conn.autocommit = True
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    cur.execute(
        "SELECT external_id, name, parent_external_id "
        "FROM channel_external_categories "
        "WHERE channel_id = %s AND COALESCE(taxonomy_kind, 'marketplace') = 'marketplace'",
        (PROM_CHANNEL_ID,),
    )
    ext = {r["external_id"]: dict(r) for r in cur.fetchall()}
    prom_names = {eid: (r["name"] or "") for eid, r in ext.items()}
    parents = build_parent_index(ext)

    selected = set(select_product_ids(cur, PROM_CHANNEL_ID))
    sql = f"""
        SELECT DISTINCT ON (p.id)
               p.id AS product_id,
               pc.category_id AS internal_category_id,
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
    cur.execute(sql, {"channel_id": PROM_CHANNEL_ID, "ids": list(selected) or [0]})
    rows = [dict(r) for r in cur.fetchall()]
    images = load_exportable_images(cur, [r["product_id"] for r in rows])
    export_rows = [r for r in rows if images.get(r["product_id"])]

    by_tier: dict[str, int] = defaultdict(int)
    by_internal: dict[int, dict] = {}
    unverified_products = 0
    verified_products = 0

    for r in export_rows:
        q = classify_prom_mapping(
            external_category_id=r["external_category_id"],
            external_categories=ext,
            parent_index=parents,
            map_status=r["map_status"],
            map_source=r["map_source"],
            confidence=r["confidence"],
            internal_category_name=r["internal_category_name"] or "",
            prom_category_name=r["prom_category_name"] or "",
        )
        by_tier[q.tier] += 1
        icid = int(r["internal_category_id"])
        bucket = by_internal.setdefault(
            icid,
            {
                "internal_category_id": icid,
                "internal_category_name": r["internal_category_name"],
                "products": 0,
                "verified": 0,
                "tiers": defaultdict(int),
                "external_category_id": r["external_category_id"],
                "map_source": r["map_source"],
            },
        )
        bucket["products"] += 1
        bucket["tiers"][q.tier] += 1
        if q.is_verified:
            bucket["verified"] += 1
            verified_products += 1
        else:
            unverified_products += 1

    total = len(export_rows)
    verified = verified_products

    # Internal categories with zero verified exportable products
    gap_groups = []
    for icid, g in by_internal.items():
        unv = g["products"] - g["verified"]
        if unv <= 0:
            continue
        best = _best_prom_match(g["internal_category_name"] or "", prom_names)
        suggestion = None
        if best and best[2] >= NAME_ALIGNMENT_MIN_RATIO:
            suggestion = {
                "external_category_id": best[0],
                "external_category_name": best[1],
                "name_alignment": round(best[2], 3),
            }
        gap_groups.append({
            "internal_category_id": icid,
            "internal_category_name": g["internal_category_name"],
            "exportable_products": g["products"],
            "unverified_products": unv,
            "verified_products": g["verified"],
            "current_external_id": g["external_category_id"],
            "map_source": g["map_source"],
            "tier_breakdown": dict(g["tiers"]),
            "best_name_match_in_taxonomy": suggestion,
        })

    gap_groups.sort(key=lambda x: (-x["unverified_products"], -x["exportable_products"]))

    # Simulated gain if all unverified in top groups got verified_medium via perfect leaf remap
    simulatable = 0
    high_conf_remap = []
    for g in gap_groups:
        sug = g.get("best_name_match_in_taxonomy")
        if not sug:
            continue
        eid = sug["external_category_id"]
        if eid not in ext:
            continue
        if eid in parents:
            continue
        align = sug["name_alignment"]
        if align >= 0.75:
            simulatable += g["unverified_products"]
            high_conf_remap.append({
                **g,
                "proposed_external_category_id": eid,
                "proposed_name": sug["external_category_name"],
                "confidence": "high" if align >= 0.85 else "medium",
            })

    # Mapping external ids used but missing from marketplace taxonomy
    cur.execute(
        """
        SELECT ccm.external_category_id, COUNT(DISTINCT p.id) AS products
          FROM channel_category_mappings ccm
          JOIN product_categories pc ON pc.category_id = ccm.internal_category_id
          JOIN products p ON p.id = pc.product_id
         WHERE ccm.channel_id = %s AND ccm.status = 'accepted'
         GROUP BY 1
         ORDER BY products DESC
        """,
        (PROM_CHANNEL_ID,),
    )
    mapped_ext_usage = [dict(r) for r in cur.fetchall()]
    missing_taxonomy = [
        r for r in mapped_ext_usage
        if str(r["external_category_id"]) not in ext
    ]

    out = {
        "exportable_with_images": total,
        "verified_count": verified,
        "verified_percent": round(100.0 * verified / total, 2) if total else 0.0,
        "unverified_count": unverified_products,
        "tier_counts": dict(by_tier),
        "internal_categories_with_exportable": len(by_internal),
        "internal_categories_fully_unverified": sum(
            1 for g in by_internal.values() if g["verified"] == 0
        ),
        "mapped_external_ids_not_in_marketplace_taxonomy": missing_taxonomy[:30],
        "top_unverified_internal_groups": gap_groups[:40],
        "name_match_remap_candidates_075_plus": high_conf_remap[:25],
        "simulated_verified_if_all_075_remaps_applied": {
            "additional_products": simulatable,
            "new_verified_count": verified + simulatable,
            "new_verified_percent": round(
                100.0 * (verified + simulatable) / total, 2
            ) if total else 0.0,
            "note": "Optimistic ceiling: only groups with marketplace leaf + alignment>=0.75",
        },
        "prom_marketplace_taxonomy_rows": len(ext),
    }
    json.dump(out, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
