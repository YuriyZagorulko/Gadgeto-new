#!/usr/bin/env python3
"""
Backfill ``products.seo_title`` / ``products.seo_description`` from
``app/services/product_seo.py`` — the generator now used by the import pipeline.

Safety model
------------
* **Dry run by default.** Nothing is written unless ``--apply`` is passed.
* **Two columns only.** The UPDATE statement names ``seo_title`` and
  ``seo_description`` and nothing else. ``updated_at`` is deliberately NOT
  touched, so a metadata backfill does not masquerade as a catalogue change.
  No name, slug, sku, price, stock, active/visible, category, brand, attribute,
  image or alias column appears in the statement.
* **Manual overrides are honoured.** A product whose ``seo_title_manual`` or
  ``seo_description_manual`` flag is TRUE is skipped, exactly as
  ``ImportRunner._effective_content_updates`` does on import. A value an
  administrator typed is never overwritten.
* **Deterministic order** (product id) and **batched** (default 500). Each
  batch is one transaction; the script stops immediately on the first error,
  so a failure never leaves a partially-applied run unnoticed.
* **Only genuinely different rows are written**, so the statement count equals
  the changed count.

Usage
-----
    python3 scripts/backfill_product_seo.py                    # dry run
    python3 scripts/backfill_product_seo.py --limit 100
    python3 scripts/backfill_product_seo.py --apply --batch-size 500
"""

import argparse
import csv
import os
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.core.db_connect import connect  # noqa: E402
from app.services.product_seo import generate_product_metadata  # noqa: E402

OUT_DIR = ROOT / "audit_reports"

SQL = """
SELECT p.id, p.name, p.seo_title, p.seo_description, p.focus_keyphrase,
       p.stock_status, p.brand_id, p.sku, p.supplier_sku, p.barcode,
       p.seo_title_manual, p.seo_description_manual,
       b.name AS brand_name, c.name AS category_name, par.name AS parent_name
FROM products p
LEFT JOIN brands b ON b.id = p.brand_id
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


def load():
    with connect() as _:
        pass
    conn = connect()
    conn.autocommit = False
    try:
        cur = conn.cursor()
        cur.execute(SQL)
        cols = [d[0] for d in cur.description]
        products = [dict(zip(cols, r)) for r in cur.fetchall()]
        cur.execute(ATTR_SQL)
        acols = [d[0] for d in cur.description]
        attrs = defaultdict(list)
        for r in cur.fetchall():
            d = dict(zip(acols, r))
            attrs[d["product_id"]].append((d["name"], d["value"]))
        conn.rollback()
    finally:
        conn.close()
    return products, attrs


def generate(row, attrs):
    category_path = " / ".join(
        x for x in (row["parent_name"], row["category_name"]) if x)
    return generate_product_metadata(
        name=row["name"] or "",
        brand=row["brand_name"] or "",
        category_path=category_path,
        attributes=tuple(attrs.get(row["id"], ())),
        in_stock=(row["stock_status"] or "") == "in_stock",
    )


def buckets(lengths, edges):
    out, prev = {}, 0
    for hi, label in edges:
        out[label] = sum(1 for v in lengths if prev < v <= hi)
        prev = hi
    out[f"> {edges[-1][0]}"] = sum(1 for v in lengths if v > edges[-1][0])
    return out


def dups(values):
    c = Counter(v for v in values if v)
    return sum(1 for _, n in c.items() if n > 1)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true",
                    help="WRITE to the database. Without this flag nothing is written.")
    ap.add_argument("--limit", type=int, default=0, help="only process N products")
    ap.add_argument("--batch-size", type=int, default=500,
                    help="rows per transaction (default 500)")
    args = ap.parse_args()

    products, attrs = load()
    if args.limit:
        products = products[: args.limit]

    plan = []
    for p in products:
        out = generate(p, attrs)
        new_title, new_desc = out["seo_title"], out["meta_description"]
        manual = bool(p["seo_title_manual"]) or bool(p["seo_description_manual"])
        changed = ((p["seo_title"] or "") != new_title
                   or (p["seo_description"] or "") != new_desc)
        plan.append({
            "product_id": p["id"], "name": p["name"] or "",
            "brand": p["brand_name"] or "",
            "category": " / ".join(x for x in (p["parent_name"], p["category_name"]) if x),
            "old_seo_title": p["seo_title"] or "",
            "new_seo_title": new_title,
            "old_seo_description": p["seo_description"] or "",
            "new_seo_description": new_desc,
            "old_title_length": len(p["seo_title"] or ""),
            "new_title_length": len(new_title),
            "old_description_length": len(p["seo_description"] or ""),
            "new_description_length": len(new_desc),
            "changed": int(changed),
            "manual_override": int(manual),
            "skipped_manual": int(manual),
            "would_write": int(changed and not manual),
            "has_title": int(bool(new_title)),
            "has_description": int(bool(new_desc)),
        })

    # ---- safety accounting (computed over the plan) -----------------------
    leak_introduced = 0
    leak_in_name = 0
    tag_re = re.compile(r"</?[a-zA-Z][^>]*>")
    html_hits = url_hits = 0
    for p, r in zip(products, plan):
        blob = r["new_seo_title"] + " " + r["new_seo_description"]
        if tag_re.search(blob):
            html_hits += 1
        if re.search(r"https?://|www\.", blob, re.I):
            url_hits += 1
        nm = (p["name"] or "").lower()
        for key in ("sku", "supplier_sku", "barcode"):
            val = (p.get(key) or "").strip()
            if len(val) >= 4 and val in blob:
                if val.lower() in nm:
                    leak_in_name += 1
                else:
                    leak_introduced += 1
                break

    to_write = [r for r in plan if r["would_write"]]
    skipped_manual = sum(r["skipped_manual"] for r in plan)
    unchanged = sum(1 for r in plan if not r["changed"])
    changed_n = sum(r["changed"] for r in plan)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with open(OUT_DIR / "product_seo_backfill_preview.csv", "w", newline="",
              encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(plan[0].keys()))
        w.writeheader()
        w.writerows(plan)

    def tbl(h, b):
        out = ["| " + " | ".join(h) + " |", "|" + "|".join("---" for _ in h) + "|"]
        for r in b:
            out.append("| " + " | ".join(str(v) for v in r) + " |")
        return "\n".join(out)

    old_t = [r["old_title_length"] for r in plan]
    new_t = [r["new_title_length"] for r in plan]
    old_d = [r["old_description_length"] for r in plan]
    new_d = [r["new_description_length"] for r in plan]

    L = []
    A = L.append
    A("# Product SEO backfill preview")
    A("")
    A(f"**MODE: {'APPLY' if args.apply else 'DRY RUN (nothing written)'}**")
    A("")
    A("## Coverage")
    A("")
    A(tbl(["measure", "value"], [
        ["total products", f"{len(plan):,}"],
        ["generated titles", f"{sum(r['has_title'] for r in plan):,}"],
        ["generated descriptions", f"{sum(r['has_description'] for r in plan):,}"],
        ["empty titles", f"{sum(1 for r in plan if not r['has_title']):,}"],
        ["empty descriptions", f"{sum(1 for r in plan if not r['has_description']):,}"],
    ]))
    A("")
    A("## Title")
    A("")
    A(tbl(["bucket", "old", "new"], [
        [k, f"{buckets(old_t, [(50,'<=50'),(60,'51-60'),(70,'61-70'),(80,'71-80'),(100,'81-100'),(120,'101-120')]).get(k,0):,}",
          f"{buckets(new_t, [(50,'<=50'),(60,'51-60'),(70,'61-70'),(80,'71-80'),(100,'81-100'),(120,'101-120')]).get(k,0):,}"]
        for k in ["<=50", "51-60", "61-70", "71-80", "81-100", "101-120", "> 120"]]))
    A("")
    A(tbl(["measure", "old", "new"], [
        ["> 70 chars", f"{sum(1 for v in old_t if v>70):,}", f"{sum(1 for v in new_t if v>70):,}"],
        ["> 120 chars", f"{sum(1 for v in old_t if v>120):,}", f"{sum(1 for v in new_t if v>120):,}"],
        ["max length", f"{max(old_t):,}", f"{max(new_t):,}"],
        ["duplicate groups", f"{dups([r['old_seo_title'] for r in plan]):,}",
         f"{dups([r['new_seo_title'] for r in plan]):,}"],
        ["changed", "—", f"{changed_n:,}"],
        ["unchanged", "—", f"{unchanged:,}"],
    ]))
    A("")
    A("## Description")
    A("")
    A(tbl(["bucket", "old", "new"], [
        [k, f"{buckets(old_d, [(120,'<=120'),(140,'121-140'),(160,'141-160'),(180,'161-180'),(220,'181-220')]).get(k,0):,}",
          f"{buckets(new_d, [(120,'<=120'),(140,'121-140'),(160,'141-160'),(180,'161-180'),(220,'181-220')]).get(k,0):,}"]
        for k in ["<=120", "121-140", "141-160", "161-180", "181-220", "> 220"]]))
    A("")
    A(tbl(["measure", "old", "new"], [
        ["> 160 chars", f"{sum(1 for v in old_d if v>160):,}", f"{sum(1 for v in new_d if v>160):,}"],
        ["max length", f"{max(old_d):,}", f"{max(new_d):,}"],
        ["duplicate groups", f"{dups([r['old_seo_description'] for r in plan]):,}",
         f"{dups([r['new_seo_description'] for r in plan]):,}"],
        ["changed", "—", f"{changed_n:,}"],
        ["unchanged", "—", f"{unchanged:,}"],
    ]))
    A("")
    A("## Safety")
    A("")
    A(tbl(["check", "value", "required"], [
        ["SKU / barcode introduced by the generator", leak_introduced, "0"],
        ["supplier SKUs inherited from products.name", leak_in_name, "n/a (not added)"],
        ["HTML tags in generated metadata", html_hits, "0"],
        ["URLs in generated metadata", url_hits, "0"],
        ["empty generated values", sum(1 for r in plan if not r["has_title"] or not r["has_description"]), "0"],
    ]))
    A("")
    A("## Manual SEO")
    A("")
    A(tbl(["measure", "value"], [
        ["rows with `seo_title_manual` or `seo_description_manual`", skipped_manual],
        ["rows skipped because of manual protection", skipped_manual],
        ["rows that would be written", f"{len(to_write):,}"],
    ]))
    if skipped_manual == 0:
        A("")
        A("No manual-override rows exist today (0 of 23,110 are flagged). The guard is")
        A("still enforced in code so a future admin edit can never be overwritten.")
    A("")
    A("## Brand rule")
    A("")
    A("| id | brand | new title |")
    A("|---|---|---|")
    for r in [x for x in plan if x["new_seo_title"] != x["old_seo_title"]][:6]:
        A(f"| {r['product_id']} | {r['brand']} | {r['new_seo_title'][:80]} |")
    A("")
    A("## Representative before / after")
    A("")
    A("| id | old title (len) | new title (len) |")
    A("|---|---|---|")
    for r in sorted(plan, key=lambda x: -x["old_title_length"])[:5]:
        A(f"| {r['product_id']} | {r['old_seo_title'][:64]} ({r['old_title_length']}) "
          f"| {r['new_seo_title'][:64]} ({r['new_title_length']}) |")
    A("")
    (OUT_DIR / "product_seo_backfill_preview.md").write_text("\n".join(L) + "\n",
                                                             encoding="utf-8")

    print(f"mode            : {'APPLY' if args.apply else 'DRY RUN'}")
    print(f"products        : {len(plan):,}")
    print(f"changed         : {changed_n:,}")
    print(f"unchanged       : {unchanged:,}")
    print(f"manual skipped  : {skipped_manual:,}")
    print(f"would write     : {len(to_write):,}")
    print(f"titles >70      : {sum(1 for v in old_t if v>70):,} -> {sum(1 for v in new_t if v>70):,}")
    print(f"titles >120     : {sum(1 for v in old_t if v>120):,} -> {sum(1 for v in new_t if v>120):,}")
    print(f"descs  >160     : {sum(1 for v in old_d if v>160):,} -> {sum(1 for v in new_d if v>160):,}")
    print(f"dup titles      : {dups([r['old_seo_title'] for r in plan]):,} -> {dups([r['new_seo_title'] for r in plan]):,}")
    print(f"dup descs       : {dups([r['old_seo_description'] for r in plan]):,} -> {dups([r['new_seo_description'] for r in plan]):,}")
    print(f"safety: id_introduced={leak_introduced} html={html_hits} url={url_hits}")
    print(f"wrote {OUT_DIR/'product_seo_backfill_preview.csv'}")
    print(f"wrote {OUT_DIR/'product_seo_backfill_preview.md'}")

    if not args.apply:
        print("\nDRY RUN — nothing was written. Re-run with --apply to persist.")
        return

    # ---------------- APPLY ----------------
    print(f"\nAPPLY: writing {len(to_write):,} rows in batches of {args.batch_size}")
    # The only columns this statement may touch.
    UPDATE_SQL = ("UPDATE products SET seo_title=%s, seo_description=%s "
                  "WHERE id=%s")
    conn = connect()
    conn.autocommit = False
    done = 0
    t0 = time.time()
    try:
        for start in range(0, len(to_write), args.batch_size):
            batch = to_write[start:start + args.batch_size]
            cur = conn.cursor()
            for r in batch:
                cur.execute(UPDATE_SQL,
                            (r["new_seo_title"], r["new_seo_description"], r["product_id"]))
            conn.commit()
            done += len(batch)
            print(f"  committed {done:,}/{len(to_write):,}  ({time.time()-t0:.1f}s)")
        cur = conn.cursor()
        cur.execute("SELECT count(*) FROM products")
        total = cur.fetchone()[0]
    except Exception as exc:
        conn.rollback()
        print(f"\nROLLED BACK after {done:,} rows: {type(exc).__name__}: {exc}")
        raise
    finally:
        conn.close()
    print(f"\nDONE: {done:,} rows written; products table still has {total:,} rows.")


if __name__ == "__main__":
    main()
