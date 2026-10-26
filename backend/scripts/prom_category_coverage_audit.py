#!/usr/bin/env python3
"""Read-only Prom export category coverage audit (stdout JSON summary)."""
from __future__ import annotations

import json
import sys

from app.channels.prom.category_quality import (
    build_parent_index,
    classify_prom_mapping,
)
from app.channels.prom.export_selection import (
    ELIGIBLE_JOINS,
    ELIGIBLE_PREDICATE,
    load_selection,
    select_product_ids,
)
from app.channels.prom.feed import load_exportable_images
from app.core.db_connect import DB

PROM_CHANNEL_ID = 2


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
    parents = build_parent_index(ext)

    selected = set(select_product_ids(cur, PROM_CHANNEL_ID))
    sql = f"""
        SELECT DISTINCT ON (p.id)
               p.id AS product_id,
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

    buckets: dict[str, int] = {}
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
        buckets[q.tier] = buckets.get(q.tier, 0) + 1

    total = len(export_rows)
    verified = sum(
        buckets.get(k, 0)
        for k in ("verified_high", "verified_medium")
    )
    summary = {
        "selection": load_selection(cur, PROM_CHANNEL_ID),
        "exportable_with_images": total,
        "verified_count": verified,
        "verified_percent": round(100.0 * verified / total, 2) if total else 0.0,
        "bucket_counts": buckets,
        "prom_taxonomy_rows": len(ext),
    }
    json.dump(summary, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
