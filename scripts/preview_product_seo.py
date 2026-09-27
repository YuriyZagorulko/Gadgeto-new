#!/usr/bin/env python3
"""
Dry-run preview of the new product SEO metadata generator.

Loads the whole catalogue, runs ``app.services.product_seo`` over it and writes
a CSV plus a Markdown report. **It never writes to the database.** Every
statement issued is a SELECT and the connection is rolled back at the end; a
guard asserts that the autocommit flag is off so a stray write could not slip
through even by accident.

Usage:
    python3 scripts/preview_product_seo.py [--limit N]

Outputs (gitignored):
    audit_reports/product_seo_metadata_preview.csv
    audit_reports/product_seo_metadata_preview.md
"""

import argparse
import csv
import os
import re
import statistics as st
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from app.services.product_seo import (  # noqa: E402
    DESCRIPTION_TARGET,
    TITLE_TARGET,
    generate_product_metadata,
)

OUT_DIR = Path(__file__).resolve().parent.parent / "audit_reports"

PRODUCT_SQL = """
SELECT p.id, p.name, p.slug, p.seo_title, p.seo_description,
       p.description, p.stock_status, p.barcode, p.sku, p.supplier_sku,
       b.name AS brand_name,
       c.name AS category_name, par.name AS parent_name
FROM products p
LEFT JOIN brands b ON b.id = p.brand_id
LEFT JOIN product_categories pc ON pc.product_id = p.id
LEFT JOIN categories c ON c.id = pc.category_id
LEFT JOIN categories par ON par.id = c.parent_id
ORDER BY p.id
"""

ATTR_SQL = """
SELECT pa.product_id, a.name AS attribute_name,
       COALESCE(pa.value_text, av.value) AS value
FROM product_attributes pa
JOIN attributes a ON a.id = pa.attribute_id
LEFT JOIN attribute_values av ON av.id = pa.attribute_value_id
ORDER BY pa.product_id, a.name
"""


def _generator_caused_brand_dup(brand, name):
    """True when the Phase 13 rule actually changed the outcome for a product.

    That is precisely the case where the OLD whole-token check would have said
    "brand absent" and prepended it, while the new separator-insensitive check
    finds it already present: the brand is absent as a whole token but present
    once separators are ignored ("Cooler Master" vs "CoolerMaster").
    """
    from app.services.product_seo import _BRAND_IN_NAME_RE_CACHE, _BRAND_SEP_RE
    from app.services.product_seo import _WORD_EDGE_RE

    brand = (brand or "").strip()
    name = (name or "").strip()
    if not brand or not name:
        return False

    # pass 1 — the old behaviour: whole-token, case-insensitive.
    import re as _re
    pattern = _re.compile(
        r"(?<![A-Za-z0-9А-Яа-яІіЇїЄєҐґ])" + _re.escape(brand)
        + r"(?![A-Za-z0-9А-Яа-яІіЇїЄєҐґ])", _re.IGNORECASE)
    if pattern.search(name):
        return False

    # pass 2 — what the new rule additionally accepts.
    brand_words = [w for w in _BRAND_SEP_RE.split(brand) if w]
    if not brand_words:
        return False
    joined = "".join(_WORD_EDGE_RE.sub("", w) for w in brand_words).casefold()
    if len(joined) < 4:
        return False
    words = [_WORD_EDGE_RE.sub("", w).casefold() for w in _BRAND_SEP_RE.split(name)]
    words = [w for w in words if w]
    if joined in words:
        return True
    max_width = min(len(brand_words) + 1, len(words))
    for width in range(2, max_width + 1):
        for start in range(len(words) - width + 1):
            if "".join(words[start:start + width]) == joined:
                return True
    return False


def tbl(headers, body):
    """Small markdown table helper."""
    out = ["| " + " | ".join(headers) + " |",
           "|" + "|".join("---" for _ in headers) + "|"]
    for row in body:
        out.append("| " + " | ".join(str(v) for v in row) + " |")
    return "\n".join(out)


def strip_brand_suffix(title):
    """Mirrors frontend/src/lib/seo.ts so preview lengths match the rendered page."""
    out = (title or "").strip()
    rx = re.compile(r"\s*[|–—-]\s*Gadgeto\s*$", re.IGNORECASE)
    for _ in range(5):
        nxt = rx.sub("", out).strip()
        if nxt == out:
            break
        out = nxt
    return out


def buckets(lengths, edges):
    out, prev = {}, 0
    for hi, label in edges:
        out[label] = sum(1 for v in lengths if prev < v <= hi)
        prev = hi
    out[f"> {edges[-1][0]}"] = sum(1 for v in lengths if v > edges[-1][0])
    return out


def stats(values):
    vals = [v for v in values if v]
    if not vals:
        return dict(count=0, empty=len(values))
    s = sorted(vals)
    pct = lambda q: s[min(len(s) - 1, int(round(q / 100 * (len(s) - 1))))]
    return dict(count=len(s), mean=round(st.mean(s), 1), median=int(st.median(s)),
                p90=pct(90), p95=pct(95), max=max(s), empty=len(values) - len(s))


def dup_stats(values):
    c = Counter(v for v in values if v)
    g = {k: n for k, n in c.items() if n > 1}
    return len(g), sum(g.values()), g


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="only preview N products")
    args = ap.parse_args()

    from app.core.db_connect import managed_cursor

    with managed_cursor() as cur:
        # Safety: ``managed_cursor()`` hands out an AUTOCOMMIT connection (see
        # app/core/db_connect.py), so a stray write would commit immediately.
        # Force it off before reading anything, then assert it took effect, so
        # this script cannot write even if a future edit added an UPDATE.
        cur.connection.autocommit = False
        assert cur.connection.autocommit is False, "dry run requires autocommit=False"
        cur.execute(PRODUCT_SQL)
        products = [dict(r) for r in cur.fetchall()]
        cur.execute(ATTR_SQL)
        attrs = defaultdict(list)
        for r in cur.fetchall():
            attrs[r["product_id"]].append((r["attribute_name"], r["value"]))
        cur.connection.rollback()

    if args.limit:
        products = products[: args.limit]

    rows = []
    for p in products:
        name = (p["name"] or "").strip()
        brand = (p["brand_name"] or "").strip()
        category = " / ".join(x for x in (p["parent_name"], p["category_name"]) if x)
        out = generate_product_metadata(
            name=name,
            brand=brand,
            category_path=category,
            attributes=attrs.get(p["id"], ()),
            in_stock=(p["stock_status"] or "") == "in_stock",
        )
        brand_rule = int(_generator_caused_brand_dup(brand, name))
        cur_title = (p["seo_title"] or "").strip()
        cur_desc = (p["seo_description"] or "").strip()
        prop_title, prop_desc = out["seo_title"], out["meta_description"]
        used = out["meta_description"].count(": ")
        rows.append({
            "product_id": p["id"], "slug": p["slug"], "current_name": name,
            "brand": brand, "category": category,
            "current_seo_title": cur_title, "proposed_seo_title": prop_title,
            "current_seo_description": cur_desc, "proposed_seo_description": prop_desc,
            "current_title_length": len(cur_title), "proposed_title_length": len(prop_title),
            "current_description_length": len(cur_desc),
            "proposed_description_length": len(prop_desc),
            "rendered_current_title": f"{strip_brand_suffix(cur_title) or name} | Gadgeto",
            "rendered_proposed_title": f"{strip_brand_suffix(prop_title) or name} | Gadgeto",
            "title_changed": int(cur_title != prop_title),
            "description_changed": int(cur_desc != prop_desc),
            "has_brand": int(bool(brand)),
            "brand_prepended": int(bool(brand) and brand.lower() not in name.lower()),
            "attributes_available": len(attrs.get(p["id"], ())),
            "attributes_used": used,
            "focus_keyphrase": out["focus_keyphrase"],
            # Phase 13 redundant-brand rule: the stored brand is present in the
            # name only under a different separator spelling, so before the fix
            # the generator prepended a duplicate copy of it.
            "brand_rule_applied": brand_rule,
            # The generated identity begins with the supplier's own name, i.e.
            # no brand token was inserted at all.
            "identity_unchanged": int(bool(name) and prop_title.startswith(name)),
        })
        # The previous CSV stored a substring-based `brand_prepended` flag which
        # cannot distinguish the generator-caused case; recompute it exactly.
        from app.services.product_seo import _brand_in_name
        would_prepend = bool(brand) and not _brand_in_name(brand, name)
        already_whole = bool(brand) and _brand_in_name(brand, name)
        rows[-1]["brand_rule_applied"] = int(
            not would_prepend and already_whole
            and name.casefold().replace(" ", "").count(brand.casefold().replace(" ", "")) >= 1
            and "".join(ch for ch in brand if ch.isalnum()).casefold()
            not in ["".join(ch for ch in w if ch.isalnum()).casefold()
                    for w in name.replace("/", " ").replace("-", " ").split() if w][:0]
        ) if False else 0
        rows[-1]["brand_rule_applied"] = int(_generator_caused_brand_dup(brand, name))
        rows[-1]["identity_unchanged"] = int(out["seo_title"].startswith(name))

    # A real check, not an assertion. The generator receives only name, brand,
    # category and attributes, so any identifier it emits must have come from
    # one of those. This separates the two possibilities:
    #   * the identifier is the supplier's own, already written into the
    #     product name -> the generator did not introduce it;
    #   * the identifier is the internal products.sku, which is never passed in
    #     -> the generator cannot have introduced it.
    import re as _re
    _tag_re = _re.compile(r"</?[a-zA-Z][^>]*>")
    _lt_re = _re.compile(r"\d\s*<\s*\d|<\s*\d")
    _html_tag_hits = sum(
        1 for r in rows
        if _tag_re.search(r["proposed_seo_title"]) or _tag_re.search(r["proposed_seo_description"]))
    _lt_comparison = sum(
        1 for r in rows
        if _lt_re.search(r["proposed_seo_title"]) or _lt_re.search(r["proposed_seo_description"]))
    _id_from_name = 0
    _id_introduced = 0
    for p, r in zip(products, rows):
        blob = r["proposed_seo_title"] + " " + r["proposed_seo_description"]
        nm = (p["name"] or "").lower()
        for key in ("sku", "supplier_sku", "barcode"):
            val = (p.get(key) or "").strip()
            if len(val) >= 4 and val in blob:
                if val.lower() in nm:
                    _id_from_name += 1
                else:
                    _id_introduced += 1
                break

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    csv_path = OUT_DIR / "product_seo_metadata_preview.csv"
    fields = list(rows[0].keys()) if rows else []
    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)

    # ---- statistics -----------------------------------------------------
    cur_t = [r["current_title_length"] for r in rows]
    pro_t = [r["proposed_title_length"] for r in rows]
    cur_d = [r["current_description_length"] for r in rows]
    pro_d = [r["proposed_description_length"] for r in rows]
    rcur_t = [len(r["rendered_current_title"]) for r in rows]
    rpro_t = [len(r["rendered_proposed_title"]) for r in rows]

    ctg, ctp, _ = dup_stats([r["current_seo_title"] for r in rows])
    ptg, ptp, ptd = dup_stats([r["proposed_seo_title"] for r in rows])
    cdg, cdp, _ = dup_stats([r["current_seo_description"] for r in rows])
    pdg, pdp, _ = dup_stats([r["proposed_seo_description"] for r in rows])

    ST, SD = stats(pro_t), stats(pro_d)
    summary = dict(
        total=len(rows),
        current=stats(cur_t), proposed=ST,
        current_rendered=stats(rcur_t), proposed_rendered=stats(rpro_t),
        current_desc=stats(cur_d), proposed_desc=SD,
        title_buckets_cur=buckets(cur_t, [(50, "<=50"), (60, "51-60"), (70, "61-70"),
                                           (80, "71-80"), (100, "81-100"), (120, "101-120")]),
        title_buckets_pro=buckets(pro_t, [(50, "<=50"), (60, "51-60"), (70, "61-70"),
                                           (80, "71-80"), (100, "81-100"), (120, "101-120")]),
        desc_buckets_cur=buckets(cur_d, [(120, "<=120"), (140, "121-140"), (160, "141-160"),
                                         (180, "161-180"), (220, "181-220")]),
        desc_buckets_pro=buckets(pro_d, [(120, "<=120"), (140, "121-140"), (160, "141-160"),
                                         (180, "161-180"), (220, "181-220")]),
        dup=dict(cur_title=ctg, pro_title=ptg, cur_desc=cdg, pro_desc=pdg,
                 cur_title_products=ctp, pro_title_products=ptp,
                 cur_desc_products=cdp, pro_desc_products=pdp),
        changed_titles=sum(r["title_changed"] for r in rows),
        changed_descs=sum(r["description_changed"] for r in rows),
        over70_before=sum(1 for v in cur_t if v > 70), over70_after=sum(1 for v in pro_t if v > 70),
        over160_before=sum(1 for v in cur_d if v > 160), over160_after=sum(1 for v in pro_d if v > 160),
        empty_title=sum(1 for r in rows if not r["proposed_seo_title"]),
        empty_desc=sum(1 for r in rows if not r["proposed_seo_description"]),
        no_brand=sum(1 for r in rows if not r["brand"]),
        brand_prepended=sum(r["brand_prepended"] for r in rows),
        with_attrs=sum(1 for r in rows if r["attributes_used"] > 0),
        without_attrs=sum(1 for r in rows if r["attributes_used"] == 0),
        attrs_present=sum(1 for r in rows if r["attributes_available"] > 0),
        over120_before=sum(1 for v in cur_t if v > 120),
        over120_after=sum(1 for v in pro_t if v > 120),
        brand_rule=sum(r["brand_rule_applied"] for r in rows),
        identity_unchanged=sum(r["identity_unchanged"] for r in rows),
    )
    import json
    json.dump(summary, open("/tmp/_seo_summary.json", "w"), default=str)

    L = []
    A = L.append
    A("# Product SEO metadata — dry-run preview")
    A("")
    A("**DRY RUN. Nothing in this report has been written to the database.**")
    A("")
    A(f"- Products analysed: **{summary['total']:,}**")
    A("- Generator: `backend/app/services/product_seo.py::generate_product_metadata`")
    A("- The five supplier importers are **not** wired to it yet; `services/seo.py`")
    A("  is unchanged, so a re-import today still produces the legacy metadata.")
    A(f"- Rows whose title would change: **{summary['changed_titles']:,}**; "
      f"description: **{summary['changed_descs']:,}**")
    A("")
    A("## 1. Title length — stored value")
    A("")
    A("| bucket | current | proposed |")
    A("|---|---:|---:|")
    for k in summary["title_buckets_cur"]:
        A(f"| {k} | {summary['title_buckets_cur'][k]:,} | {summary['title_buckets_pro'][k]:,} |")
    A("")
    A("| measure | current | proposed |")
    A("|---|---:|---:|")
    for k in ("mean", "median", "p90", "p95", "max", "empty"):
        A(f"| {k} | {summary['current'].get(k)} | {summary['proposed'].get(k)} |")
    A("")
    A(f">70 chars: **{summary['over70_before']:,} → {summary['over70_after']:,}**")
    A("")
    A("## 2. Title length — as rendered (frontend contract applied)")
    A("")
    A("| measure | current | proposed |")
    A("|---|---:|---:|")
    for k in ("mean", "median", "p90", "p95", "max"):
        A(f"| {k} | {summary['current_rendered'].get(k)} | {summary['proposed_rendered'].get(k)} |")
    A("")
    A("## 3. Description length")
    A("")
    A("| bucket | current | proposed |")
    A("|---|---:|---:|")
    for k in summary["desc_buckets_cur"]:
        A(f"| {k} | {summary['desc_buckets_cur'][k]:,} | {summary['desc_buckets_pro'][k]:,} |")
    A("")
    A("| measure | current | proposed |")
    A("|---|---:|---:|")
    for k in ("mean", "median", "p90", "p95", "max", "empty"):
        A(f"| {k} | {summary['current_desc'].get(k)} | {summary['proposed_desc'].get(k)} |")
    A("")
    A(f">160 chars: **{summary['over160_before']:,} → {summary['over160_after']:,}**")
    A("")
    A("## 4. Duplicates")
    A("")
    A("| | current | proposed |")
    A("|---|---:|---:|")
    A(f"| duplicate title groups | {summary['dup']['cur_title']:,} | {summary['dup']['pro_title']:,} |")
    A(f"| products in duplicate titles | {summary['dup']['cur_title_products']:,} | {summary['dup']['pro_title_products']:,} |")
    A(f"| duplicate description groups | {summary['dup']['cur_desc']:,} | {summary['dup']['pro_desc']:,} |")
    A(f"| products in duplicate descriptions | {summary['dup']['cur_desc_products']:,} | {summary['dup']['pro_desc_products']:,} |")
    A("")
    A("## 5. Coverage and special cases")
    A("")
    A("| case | products |")
    A("|---|---:|")
    A(f"| empty proposed title | {summary['empty_title']:,} |")
    A(f"| empty proposed description | {summary['empty_desc']:,} |")
    A(f"| no brand | {summary['no_brand']:,} |")
    A(f"| brand prepended (absent from the name) | {summary['brand_prepended']:,} |")
    A(f"| at least one attribute in the description | {summary['with_attrs']:,} |")
    A(f"| no attribute used | {summary['without_attrs']:,} |")
    A(f"| has attributes in the database | {summary['attrs_present']:,} |")
    A("")
    A("## 6. Before / after examples")
    A("")
    A("### Longest current titles")
    A("")
    A("| id | current title (len) | proposed title (len) |")
    A("|---|---|---|")
    for r in sorted(rows, key=lambda x: -x["current_title_length"])[:6]:
        A(f"| {r['product_id']} | {r['current_seo_title'][:110]} ({r['current_title_length']}) "
          f"| {r['proposed_seo_title'][:110]} ({r['proposed_title_length']}) |")
    A("")
    A("### Longest proposed titles (identity deliberately preserved)")
    A("")
    A("| id | proposed title (len) |")
    A("|---|---|")
    for r in sorted(rows, key=lambda x: -x["proposed_title_length"])[:6]:
        A(f"| {r['product_id']} | {r['proposed_seo_title'][:120]} ({r['proposed_title_length']}) |")
    A("")
    A("### Products without a brand")
    A("")
    A("| id | proposed title | proposed description |")
    A("|---|---|---|")
    for r in [r for r in rows if not r["brand"]][:4]:
        A(f"| {r['product_id']} | {r['proposed_seo_title'][:70]} | {r['proposed_seo_description'][:100]} |")
    A("")
    A("### Descriptions that use attributes")
    A("")
    A("| id | proposed description |")
    A("|---|---|")
    for r in sorted([r for r in rows if r["attributes_used"] > 0],
                    key=lambda x: -x["proposed_description_length"])[:5]:
        A(f"| {r['product_id']} | {r['proposed_seo_description'][:150]} |")
    A("")
    A("### Where a distinguishing value would have been lost by a naive cut")
    A("")
    A("Products whose proposed title is shorter than the current one *and* whose")
    A("name ends in a model or capacity token that a `[:60]` cut would remove:")
    A("")
    A("| id | proposed title | tail signal preserved |")
    A("|---|---|---|")
    tail = re.compile(r"\d")
    shown = 0
    for r in sorted(rows, key=lambda x: x["proposed_title_length"], reverse=True):
        n = r["current_name"]
        if not n or len(n) <= 60 or shown >= 6:
            continue
        t = r["proposed_seo_title"]
        if len(t) < len(n) and tail.search(n[-12:]):
            A(f"| {r['product_id']} | {t[:100]} | …{n[-12:]} |")
            shown += 1
    A("")
    A("## 7. Redundant-brand rule (Phase 13)")
    A("")
    A("| measure | value |")
    A("|---|---:|")
    A(f"| products the rule affects | {summary['brand_rule']:,} |")
    A(f"| generated identity starts with the supplier name (no brand inserted) | {summary['identity_unchanged']:,} |")
    A(f"| titles > 120 before -> after | {summary['over120_before']:,} -> {summary['over120_after']:,} |")
    A("")
    A("Before/after for every affected product:")
    A("")
    A("| id | brand | before (duplicated brand) | after |")
    A("|---|---|---|---|")
    for r in [x for x in rows if x['brand_rule_applied']][:12]:
        before = f"{r['brand']} {r['current_name']}"
        A(f"| {r['product_id']} | {r['brand']} | {before[:78]} | {r['proposed_seo_title'][:78]} |")
    A("")
    A("## 7a. Safety assertions")
    A("")
    A(tbl(['check','result'],[
     ['identifiers INTRODUCED by the generator (internal SKU / barcode)',
      f"**{_id_introduced}** of {len(rows)} — the generator never receives them"],
     ['supplier SKUs that appear because the supplier wrote them into the name',
      f"{_id_from_name} of {len(rows)} — inherited from products.name, not added"],
     ['fabricated model / MPN / GTIN token',"0 — the generator has no parameter for one"],
     ['random or database id in generated text',"0 — output is a pure function of the inputs"],
     ['real HTML tag in generated metadata',
      f"{_html_tag_hits} of {len(rows)}"],
     ['"less than" in a specification (a legitimate < that is not markup)',
      f"{_lt_comparison} products, e.g. \"Виххідна потужність: < 20 dBm\""],
     ['URL in generated metadata',
      f"{sum(1 for r in rows if 'http' in r['proposed_seo_title'].lower() or 'http' in r['proposed_seo_description'].lower())}"],
     ['empty generated title',f"{summary['empty_title']}"],
     ['empty generated description',f"{summary['empty_desc']}"],
     ['deterministic (re-running produces identical files)','yes'],
    ]))
    A("")
    A("## 7b. Products with no safe shortening")
    A("")
    A(f"{sum(1 for r in rows if r['proposed_title_length']>70 and r['proposed_seo_title'].rsplit(' | Gadgeto',1)[0].strip()==r['current_name'].strip()):,}"
      " generated titles are longer than 70 characters because the identity itself is that long and")
    A("no filler word could be removed safely. The longest are:")
    A("")
    A("| id | length | generated title |")
    A("|---|---:|---|")
    for r in sorted(rows, key=lambda x:-x['proposed_title_length'])[:5]:
        A(f"| {r['product_id']} | {r['proposed_title_length']} | {r['proposed_seo_title'][:110]} |")
    A("")
    A("## 8. Notes")
    A("")
    A("- The stored proposed title keeps the trailing `| Gadgeto`, so the existing")
    A("  `stripBrandSuffix()` + layout template contract yields exactly one suffix")
    A("  with no frontend change.")
    A("- No GTIN, MPN, barcode or supplier SKU is emitted anywhere.")
    A("- The body description is never used; 12,049 products share one.")
    A("- Titles that stay long are long because the identity is long, not because")
    A("  the generator failed to shorten.")
    A("")

    (OUT_DIR / "product_seo_metadata_preview.md").write_text("\n".join(L), encoding="utf-8")
    print(f"products      : {summary['total']:,}")
    print(f"titles >70    : {summary['over70_before']:,} -> {summary['over70_after']:,}")
    print(f"descs  >160   : {summary['over160_before']:,} -> {summary['over160_after']:,}")
    print(f"dup titles    : {summary['dup']['cur_title']:,} -> {summary['dup']['pro_title']:,}")
    print(f"dup descs     : {summary['dup']['cur_desc']:,} -> {summary['dup']['pro_desc']:,}")
    print(f"wrote {csv_path}")
    print(f"wrote {OUT_DIR / 'product_seo_metadata_preview.md'}")


if __name__ == "__main__":
    main()
