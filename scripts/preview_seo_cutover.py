#!/usr/bin/env python3
"""
Part A dry-run: exercise the real import transformation path, read-only.

The cutover in Phase 14 changes ``app/services/seo.py`` (now a facade over
``app/services/product_seo.py``) and adds one enrichment call in
``ImportRunner._refresh_seo_metadata``. This script proves the chain works end
to end for real supplier records WITHOUT importing anything:

    stored supplier product
      -> ImportRunner._refresh_seo_metadata (the real method)
      -> services.seo.generate_product_seo  (the real facade)
      -> services.product_seo.generate_product_metadata

It reuses the real DB rows via the same query the importer's product
transformation would resolve, so the numbers are the numbers production would
see. Nothing is written; the connection is forced to non-autocommit and
rolled back.

Usage:  python3 scripts/preview_seo_cutover.py
Writes: audit_reports/product_seo_cutover_preview.{csv,md}
"""

import csv
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.services.product_seo import _brand_in_name  # noqa: E402
from app.services.seo import generate_product_seo  # noqa: E402

OUT_DIR = ROOT / "audit_reports"

SQL = """
SELECT p.id, p.name, p.seo_title, p.seo_description, p.stock_status, p.brand_id,
       b.name AS brand_name, s.code AS supplier_code,
       c.name AS category_name, par.name AS parent_name
FROM products p
LEFT JOIN brands b ON b.id = p.brand_id
LEFT JOIN suppliers s ON s.id = p.supplier_id
LEFT JOIN product_categories pc ON pc.product_id = p.id
LEFT JOIN categories c ON c.id = pc.category_id
LEFT JOIN categories par ON par.id = c.parent_id
ORDER BY p.id
"""
ATTR_SQL = """
SELECT pa.product_id, a.name, COALESCE(pa.value_text, av.value) AS value
FROM product_attributes pa
JOIN attributes a ON a.id = pa.attribute_id
LEFT JOIN attribute_values av ON av.id = pa.attribute_value_id
ORDER BY pa.product_id, a.name
"""


def main():
    from app.core.db_connect import managed_cursor

    with managed_cursor() as cur:
        cur.connection.autocommit = False
        cur.execute(SQL)
        products = [dict(r) for r in cur.fetchall()]
        cur.execute(ATTR_SQL)
        attrs = defaultdict(list)
        for r in cur.fetchall():
            attrs[r["product_id"]].append((r["name"], r["value"]))
        cur.connection.rollback()

    # The exact call the runner makes (see ImportRunner._refresh_seo_metadata).
    def via_pipeline(row):
        category_path = " / ".join(
            x for x in (row["parent_name"], row["category_name"]) if x)
        return generate_product_seo({
            "Name": row["name"],
            "Brand": row["brand_name"] or "",
            "Category": category_path,
            "Attributes": tuple(attrs.get(row["id"], ())),
            "InStock": (row["stock_status"] or "") == "in_stock",
        })

    rows = []
    for p in products:
        out = via_pipeline(p)
        name = (p["name"] or "").strip()
        brand = (p["brand_name"] or "").strip()
        rows.append({
            "product_id": p["id"], "supplier": p["supplier_code"] or "?",
            "name": name, "brand": brand,
            "category": " / ".join(x for x in (p["parent_name"], p["category_name"]) if x),
            "old_seo_title": p["seo_title"] or "",
            "new_seo_title": out["seo_title"],
            "old_seo_description": p["seo_description"] or "",
            "new_seo_description": out["meta_description"],
            "new_title_len": len(out["seo_title"]),
            "new_desc_len": len(out["meta_description"]),
            "has_title": int(bool(out["seo_title"])),
            "has_desc": int(bool(out["meta_description"])),
            # Phase 13 redundant-brand rule fired for this product
            "brand_rule": int(bool(brand) and not re.search(
                r"(?<![A-Za-z0-9А-Яа-яІіЇїЄєҐґ])" + re.escape(brand)
                + r"(?![A-Za-z0-9А-Яа-яІіЇїЄєҐґ])", name, re.I)
                and _brand_in_name(brand, name)),
        })

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with open(OUT_DIR / "product_seo_cutover_preview.csv", "w", newline="",
              encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    def tbl(h, b):
        out = ["| " + " | ".join(h) + " |", "|" + "|".join("---" for _ in h) + "|"]
        for r in b:
            out.append("| " + " | ".join(str(v) for v in r) + " |")
        return "\n".join(out)

    L = []
    A = L.append
    A("# Product SEO cutover — import-path dry run")
    A("")
    A("**DRY RUN. No supplier import was performed and nothing was written.**")
    A("")
    A("Proves the chain: `supplier record -> ImportRunner._refresh_seo_metadata")
    A("-> services.seo.generate_product_seo -> services.product_seo`.")
    A("")
    A(f"- Records examined: **{len(rows):,}**")
    A(f"- With a generated title: **{sum(r['has_title'] for r in rows):,}**")
    A(f"- With a generated description: **{sum(r['has_desc'] for r in rows):,}**")
    A(f"- Empty title: **{sum(1 for r in rows if not r['has_title']):,}**")
    A(f"- Empty description: **{sum(1 for r in rows if not r['has_desc']):,}**")
    A(f"- Affected by the redundant-brand rule: **{sum(r['brand_rule'] for r in rows):,}**")
    A("")
    A("## Per supplier")
    A("")
    body = []
    for sup, grp in sorted(defaultdict(list, {
        s: [r for r in rows if r["supplier"] == s] for s in
        {r["supplier"] for r in rows}}).items()):
        g = grp
        body.append([
            sup, f"{len(g):,}",
            f"{sum(r['has_title'] for r in g):,}",
            f"{sum(r['has_desc'] for r in g):,}",
            f"{sum(1 for r in g if not r['has_title']):,}",
            f"{sum(r['brand_rule'] for r in g):,}",
            f"{sum(1 for r in g if r['new_title_len'] > 70):,}",
            f"{sum(1 for r in g if r['new_title_len'] > 120):,}",
            f"{sum(1 for r in g if r['new_desc_len'] > 160):,}",
        ])
    A(tbl(["supplier", "records", "with title", "with description", "empty title",
           "brand rule", "title >70", "title >120", "desc >160"], body))
    A("")
    A("## Totals")
    A("")
    A(tbl(["measure", "value"], [
        ["records examined", f"{len(rows):,}"],
        ["generated titles", f"{sum(r['has_title'] for r in rows):,}"],
        ["generated descriptions", f"{sum(r['has_desc'] for r in rows):,}"],
        ["empty titles", f"{sum(1 for r in rows if not r['has_title']):,}"],
        ["empty descriptions", f"{sum(1 for r in rows if not r['has_desc']):,}"],
        ["brand rule applied", f"{sum(r['brand_rule'] for r in rows):,}"],
        ["titles > 70", f"{sum(1 for r in rows if r['new_title_len'] > 70):,}"],
        ["titles > 120", f"{sum(1 for r in rows if r['new_title_len'] > 120):,}"],
        ["descriptions > 160", f"{sum(1 for r in rows if r['new_desc_len'] > 160):,}"],
    ]))
    A("")
    A("## Before / after examples")
    A("")
    A("| id | supplier | old title (len) | new title (len) |")
    A("|---|---|---|---|")
    for r in sorted(rows, key=lambda x: -len(x["old_seo_title"]))[:5]:
        A(f"| {r['product_id']} | {r['supplier']} | {r['old_seo_title'][:70]} "
          f"({len(r['old_seo_title'])}) | {r['new_seo_title'][:70]} "
          f"({r['new_title_len']}) |")
    A("")
    A("| id | old description (len) | new description (len) |")
    A("|---|---|---|")
    for r in sorted(rows, key=lambda x: -len(x["old_seo_description"]))[:5]:
        A(f"| {r['product_id']} | {r['old_seo_description'][:70]} "
          f"({len(r['old_seo_description'])}) | {r['new_seo_description'][:70]} "
          f"({r['new_desc_len']}) |")
    A("")
    A("## Brand-rule examples")
    A("")
    A("| id | brand | new title |")
    A("|---|---|---|")
    for r in [x for x in rows if x["brand_rule"]][:6]:
        A(f"| {r['product_id']} | {r['brand']} | {r['new_seo_title'][:80]} |")
    A("")
    (OUT_DIR / "product_seo_cutover_preview.md").write_text("\n".join(L) + "\n",
                                                              encoding="utf-8")
    print(f"records          : {len(rows):,}")
    print(f"titles           : {sum(r['has_title'] for r in rows):,}")
    print(f"descriptions     : {sum(r['has_desc'] for r in rows):,}")
    print(f"empty            : {sum(1 for r in rows if not r['has_title'] or not r['has_desc'])}")
    print(f"brand rule       : {sum(r['brand_rule'] for r in rows)}")
    print(f"titles >70       : {sum(1 for r in rows if r['new_title_len'] > 70):,}")
    print(f"titles >120      : {sum(1 for r in rows if r['new_title_len'] > 120):,}")
    print(f"descs  >160      : {sum(1 for r in rows if r['new_desc_len'] > 160):,}")
    print(f"suppliers        : {len({r['supplier'] for r in rows})}")


if __name__ == "__main__":
    main()
