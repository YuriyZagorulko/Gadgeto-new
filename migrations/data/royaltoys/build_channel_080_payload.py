#!/usr/bin/env python3
"""Build ``channel_mappings_080.json`` — Rozetka attr/value outbound for RT 079 cats.

Requires PostgreSQL with Royal Toys products and Rozetka taxonomy (channel_id=1).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "backend"))

import psycopg2
import psycopg2.extras

from app.channels.rozetka.mapping_suggestions import _normalize

OUT = Path(__file__).resolve().parent
CAT_PAYLOAD = OUT / "channel_mappings_079.json"
CAT081 = OUT / "channel_mappings_081.json"
CAT083 = OUT / "channel_mappings_083.json"
CAT085 = OUT / "channel_mappings_085.json"
PAYLOAD = OUT / "channel_mappings_080.json"
REVIEW = OUT / "channel_mappings_080_review.json"

ROZETKA_CH = 1
RT_SUPPLIER = "royaltoys"


def _dsn() -> str:
    url = os.environ.get("DATABASE_URL", "postgresql://gadgeto:gadgeto@localhost:5432/gadgeto")
    return url.replace("postgresql+asyncpg://", "postgresql://").replace("+asyncpg", "")


def main() -> None:
    cat079 = json.loads(CAT_PAYLOAD.read_text(encoding="utf-8"))
    cat081 = json.loads(CAT081.read_text(encoding="utf-8")) if CAT081.is_file() else {"rozetka_category_mappings": []}
    cat083 = json.loads(CAT083.read_text(encoding="utf-8")) if CAT083.is_file() else {"rozetka_category_mappings": []}
    cat085 = json.loads(CAT085.read_text(encoding="utf-8")) if CAT085.is_file() else {"rozetka_category_mappings": []}
    roz_maps = (
        cat079.get("rozetka_category_mappings", [])
        + cat081.get("rozetka_category_mappings", [])
        + cat083.get("rozetka_category_mappings", [])
        + cat085.get("rozetka_category_mappings", [])
    )
    conn = psycopg2.connect(_dsn())
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    cur.execute("SELECT id FROM suppliers WHERE code = %s", (RT_SUPPLIER,))
    sid = cur.fetchone()["id"]

    # ext_cat_id -> internal slugs from 079
    ext_to_slugs: dict[str, list[str]] = {}
    for row in roz_maps:
        ext_to_slugs.setdefault(row["external_category_id"], []).append(row["internal_slug"])

    attr_rows: list[dict] = []
    val_rows: list[dict] = []
    review: list[dict] = []
    seen_attr: set[tuple[int, str]] = set()

    for ext_cat_id, slugs in ext_to_slugs.items():
        cur.execute(
            """
            SELECT cea.external_id, cea.name, cea.is_required, cea.param_type
            FROM channel_external_attributes cea
            WHERE cea.channel_id = %s AND cea.category_external_id = %s
            """,
            (ROZETKA_CH, ext_cat_id),
        )
        ext_attrs = cur.fetchall()
        required = [a for a in ext_attrs if int(a["is_required"] or 0) == 1]

        cur.execute(
            """
            SELECT DISTINCT a.id AS aid, a.slug, a.name, a.type
            FROM attributes a
            JOIN product_attributes pa ON pa.attribute_id = a.id
            JOIN products p ON p.id = pa.product_id AND p.supplier_id = %s
            JOIN product_categories pc ON pc.product_id = p.id
            JOIN categories c ON c.id = pc.category_id
            WHERE c.slug = ANY(%s)
            """,
            (sid, slugs),
        )
        internal_attrs = cur.fetchall()
        int_by_norm = {_normalize(a["name"]): a for a in internal_attrs}

        for ea in ext_attrs:
            en = _normalize(ea["name"] or "")
            if not en:
                continue
            ia = int_by_norm.get(en)
            if not ia:
                if int(ea["is_required"] or 0) == 1:
                    review.append(
                        {
                            "external_category_id": ext_cat_id,
                            "external_attribute_id": ea["external_id"],
                            "external_attribute_name": ea["name"],
                            "reason": "required_no_internal_name_match_on_rt_products",
                        }
                    )
                continue
            key = (ia["aid"], ext_cat_id)
            if key in seen_attr:
                continue
            cur.execute(
                """
                SELECT 1 FROM channel_attribute_mappings
                WHERE channel_id = %s AND internal_attribute_id = %s
                  AND external_category_id = %s AND status = 'accepted'
                """,
                (ROZETKA_CH, ia["aid"], ext_cat_id),
            )
            if cur.fetchone():
                continue
            seen_attr.add(key)
            attr_rows.append(
                {
                    "internal_attribute_slug": ia["slug"],
                    "external_category_id": ext_cat_id,
                    "external_attribute_id": str(ea["external_id"]),
                    "external_attribute_name": ea["name"],
                    "method": "exact_name_on_rt_products",
                    "confidence": 1.0,
                }
            )

            # Values: exact match on channel_external_values for this param
            cur.execute(
                """
                SELECT DISTINCT COALESCE(av.value, pa.value_text) AS v, av.id AS av_id
                FROM product_attributes pa
                JOIN products p ON p.id = pa.product_id AND p.supplier_id = %s
                JOIN product_categories pc ON pc.product_id = p.id
                JOIN categories c ON c.id = pc.category_id
                LEFT JOIN attribute_values av ON av.id = pa.attribute_value_id
                WHERE pa.attribute_id = %s AND c.slug = ANY(%s)
                  AND COALESCE(av.value, pa.value_text) IS NOT NULL
                  AND TRIM(COALESCE(av.value, pa.value_text)) <> ''
                """,
                (sid, ia["aid"], slugs),
            )
            prod_vals = cur.fetchall()
            cur.execute(
                """
                SELECT external_id, value FROM channel_external_values
                WHERE channel_id = %s AND attribute_external_id = %s
                """,
                (ROZETKA_CH, str(ea["external_id"])),
            )
            ext_vals = {_normalize(r["value"]): r for r in cur.fetchall()}
            if not ext_vals:
                continue
            for pv in prod_vals:
                vn = _normalize(pv["v"] or "")
                hit = ext_vals.get(vn)
                if not hit or not pv["av_id"]:
                    if vn and int(ea["is_required"] or 0) == 1:
                        review.append(
                            {
                                "external_category_id": ext_cat_id,
                                "external_attribute_id": ea["external_id"],
                                "internal_value": pv["v"],
                                "reason": "value_not_in_rozetka_enum",
                            }
                        )
                    continue
                cur.execute(
                    """
                    SELECT 1 FROM channel_value_mappings
                    WHERE channel_id = %s AND internal_value_id = %s
                      AND external_category_id = %s AND status = 'accepted'
                    """,
                    (ROZETKA_CH, pv["av_id"], ext_cat_id),
                )
                if cur.fetchone():
                    continue
                val_rows.append(
                    {
                        "internal_attribute_slug": ia["slug"],
                        "internal_value_text": pv["v"],
                        "external_category_id": ext_cat_id,
                        "external_attribute_id": str(ea["external_id"]),
                        "external_value_id": str(hit["external_id"] or ""),
                        "external_value_name": hit["value"],
                        "method": "exact_enum_match",
                        "confidence": 1.0,
                    }
                )

    payload = {
        "supplier_code": RT_SUPPLIER,
        "revision": "080_royaltoys_channel_attr_values",
        "rozetka_attribute_mappings": attr_rows,
        "rozetka_value_mappings": val_rows,
    }
    PAYLOAD.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    REVIEW.write_text(json.dumps(review, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"attrs {len(attr_rows)} values {len(val_rows)} review {len(review)}")
    conn.close()


if __name__ == "__main__":
    main()
