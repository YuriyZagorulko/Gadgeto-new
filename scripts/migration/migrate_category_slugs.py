#!/usr/bin/env python3
"""
Phase 2 — category slug migration: Cyrillic/invalid → deterministic Latin.

What this does
--------------
Regenerates ``categories.slug`` from ``categories.name`` using the single
central transliterator in ``app.utils.slugify``. Categories that already carry
a well-formed Latin slug are left **untouched** — a correct URL is never churned
just to normalise a letter.

What it does NOT do
-------------------
* never deletes a category
* never changes ``id``, ``parent_id``, ``name``, ``description`` or any
  product↔category mapping
* never touches ``products.slug`` (Phase 3)
* never creates a redirect — the new storefront has never been publicly served
  (see ``docs/ARCHITECTURE.md``: "The WordPress site stays untouched; staging
  replaces it only after approval"), so there is no public URL to preserve

Usage
-----
    # 1. inspect (read-only, writes a report, changes nothing)
    python3 scripts/migration/migrate_category_slugs.py --dry-run

    # 2. apply inside one transaction, only if the dry-run was clean
    python3 scripts/migration/migrate_category_slugs.py --apply

    # 3. roll back to the recorded mapping
    python3 scripts/migration/migrate_category_slugs.py --rollback

The run is deterministic: the same database always yields the same mapping, so
re-running after ``--apply`` is a no-op.
"""
from __future__ import annotations

import argparse
import csv
import os
import re
import sys
from pathlib import Path

# Allow running as a plain script from the repository root.
_REPO = Path(__file__).resolve().parents[2]
for _p in (str(_REPO / "backend"), str(_REPO)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import psycopg2  # noqa: E402
import psycopg2.extras  # noqa: E402

from app.utils.slugify import is_ascii_slug, slugify, unique_slug  # noqa: E402

DB_URL = os.getenv("DATABASE_URL", "postgresql://gadgeto:gadgeto@localhost:5432/gadgeto")
REPORT_DIR = Path(os.getenv("SLUG_REPORT_DIR", str(_REPO / "audit_reports")))

#: Path segments that must never appear as a category slug. Categories are
#: served at ``/catalog/{slug}``, so ``/catalog/...`` route names are the hard
#: conflicts; the rest guard against a slug ever colliding with a top-level
#: path if routing is ever flattened.
RESERVED_SLUGS = frozenset(
    {
        "api", "admin", "_next", "static", "public", "assets", "media",
        "catalog", "product", "search", "cart", "checkout", "account",
        "login", "register", "sitemap", "robots", "robots.txt", "uk", "en",
        "ru", "www", "cdn", "img", "images", "health", "favicon.ico",
    }
)

#: Matches the legacy hex suffix produced by the old buggy ``_unique_slug``.
_HEX_SUFFIX_RE = re.compile(r"-b[0-9a-f]{7,8}$")

#: URL-length watch thresholds (analysis only — never auto-truncate).
LENGTH_WATCH = (75, 100, 120)

#: Letters the buggy `а-я` range deleted outright.
_LOST_LETTERS = "іїєґІЇЄҐ"


# ── data access ──────────────────────────────────────────────────────────────

def fetch_categories(cur) -> list[dict]:
    cur.execute("SELECT id, parent_id, name, slug, is_active FROM categories ORDER BY id")
    return [dict(r) for r in cur.fetchall()]


# ── classification ───────────────────────────────────────────────────────────

def _legacy_broken_slugify(text: str) -> str:
    """Reproduce the historical bug, for reporting only.

    Mirrors ``scripts/ins_child.py``: the class ``а-я`` is the range
    U+0430..U+044F, so ``і``/``ї``/``є``/``ґ``/``І`` are deleted rather than
    transliterated.
    """
    s = (text or "").strip().lower()
    s = re.sub(r"[^a-z0-9а-я\s-]", "", s)
    return re.sub(r"[\s_]+", "-", s).strip("-") or "cat"


def _ukrainian_letters_lost(name: str, slug: str) -> bool:
    """True when the stored slug is exactly the name with Ukrainian letters dropped.

    Compares against a reproduction of the buggy generator instead of
    guessing, so a category that is merely Cyrillic is not miscounted as
    corrupted.
    """
    if not any(ch in name for ch in _LOST_LETTERS):
        return False
    broken = _legacy_broken_slugify(name)
    return bool(broken) and broken == slug


def classify(row: dict) -> tuple[bool, str, str]:
    """Return ``(needs_change, reason, proposed_base)`` for one category."""
    slug = (row["slug"] or "").strip()
    name = row["name"] or ""

    if not slug:
        return True, "empty_slug", slugify(name, fallback="category")

    if _HEX_SUFFIX_RE.search(slug):
        # Legacy `_unique_slug` appended a hex digest instead of "-2".
        return True, "hex_suffix", slugify(name, fallback="category")

    if is_ascii_slug(slug):
        # Already a well-formed Latin slug. Kept verbatim: a correct URL is
        # never churned for cosmetic reasons (task §1/§4).
        return False, "keep_existing_latin", slug

    proposed = slugify(name, fallback="category")

    if any(ord(ch) > 127 for ch in slug):
        if _ukrainian_letters_lost(name, slug):
            return True, "broken_lost_ukrainian_letters", proposed
        return True, "cyrillic_to_latin", proposed

    return True, "invalid_format", proposed


# ── mapping ──────────────────────────────────────────────────────────────────

def build_mapping(rows: list[dict]) -> list[dict]:
    """Decide the final slug for every category. Pure function, no I/O.

    Two passes so the result does not depend on dictionary ordering:
      1. reserve every slug that is being kept;
      2. walk the changes in ``id`` order, resolving collisions against both
         the reserved set and the slugs already assigned in this pass.

    A category's own current slug is excluded from the "taken" set, which is
    what makes the migration idempotent: re-running after ``--apply`` produces
    ``changed = 0``.
    """
    decisions = [(row, *classify(row)) for row in rows]

    reserved: set[str] = {slug for _, change, _, slug in decisions if not change and slug}
    assigned: dict[int, str] = {
        row["id"]: slug for row, change, _, slug in decisions if not change
    }

    def taken(candidate: str, own_old: str) -> bool:
        if candidate == own_old:
            return False
        return candidate in reserved or candidate in assigned.values()

    result: list[dict] = []
    for row, needs_change, reason, base in decisions:
        old = (row["slug"] or "").strip()

        if not needs_change:
            result.append(
                {
                    "id": row["id"],
                    "name": row["name"],
                    "parent_id": row["parent_id"],
                    "is_active": row["is_active"],
                    "old_slug": old,
                    "new_slug": old,
                    "changed": False,
                    "reason": reason,
                    "collision": "",
                    "note": "",
                }
            )
            continue

        new = unique_slug(base, lambda c: taken(c, old), fallback="category")

        notes: list[str] = []
        if new != base:
            notes.append(f"'{base}' already taken; suffixed to '{new}'")
        if new in RESERVED_SLUGS:
            notes.append(f"RESERVED WORD: '{new}'")
        assigned[row["id"]] = new

        result.append(
            {
                "id": row["id"],
                "name": row["name"],
                "parent_id": row["parent_id"],
                "is_active": row["is_active"],
                "old_slug": old,
                "new_slug": new,
                "changed": new != old,
                "reason": reason,
                "collision": " | ".join(notes),
                "note": "RESERVED" if new in RESERVED_SLUGS else "",
            }
        )
    return result


# ── homepage slides (category URLs stored as data) ───────────────────────────

#: Homepage slides carry their CTA target in ``homepage_slides.url`` as data,
#: so they are not covered by the ``config/homepage.ts`` constants. They are
#: rewritten from the *same* old→new slug mapping in this run, which keeps the
#: two in lockstep: a slide can never end up pointing at a slug that the
#: category migration renamed.
SLIDE_URL_PREFIX = "/catalog/"


def fetch_homepage_slides(cur) -> list[dict]:
    cur.execute("SELECT id, url FROM homepage_slides ORDER BY id")
    return [dict(r) for r in cur.fetchall()]


def load_recorded_renames(csv_path: Path) -> dict[str, str]:
    """Read ``old_slug -> new_slug`` from a previous dry-run/apply CSV.

    Needed because the category slugs are already migrated by the time the
    slides are rewritten, so the live database can no longer tell us what the
    old values were. The CSV written by the dry-run is the durable record.
    """
    if not csv_path.exists():
        return {}
    renames: dict[str, str] = {}
    with csv_path.open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            old, new = row.get("old_slug", ""), row.get("new_slug", "")
            if old and new and old != new:
                renames[old] = new
    return renames


def build_slide_mapping(slides: list[dict], renames: dict[str, str]) -> list[dict]:
    """Rewrite ``/catalog/{old}`` slide URLs using the recorded slug mapping.

    Only URLs that actually start with ``/catalog/`` are touched. Any other
    target (an external promo page, a product, a static page) is left alone and
    reported so it can be reviewed by hand.
    """
    result: list[dict] = []
    for slide in slides:
        url = slide["url"] or ""
        new_url = url
        note = ""

        if url.startswith(SLIDE_URL_PREFIX):
            old_slug = url[len(SLIDE_URL_PREFIX):]
            # Tolerate a query string or fragment appended to the CTA target.
            bare, sep, rest = old_slug.partition("?")
            _, hash_sep, frag = rest.partition("#") if sep else ("", "", "")
            if not sep:
                _, hash_sep, frag = bare.partition("#")
                bare = bare[: len(bare) - len(frag)] if frag else bare

            if bare in renames:
                new_url = SLIDE_URL_PREFIX + renames[bare]
                if frag:
                    new_url += "#" + frag
                note = f"'{bare}' -> '{renames[bare]}'"
            elif bare == renames.get(bare, bare) and bare.isascii():
                note = "already a Latin slug"
            else:
                note = f"'{bare}' not in the renamed set - verify manually"
        else:
            note = "non-category target - left untouched"

        result.append(
            {
                "id": slide["id"],
                "old_url": url,
                "new_url": new_url,
                "changed": new_url != url,
                "note": note,
            }
        )
    return result


def apply_slide_mapping(conn, slides: list[dict]) -> int:
    """Update only ``homepage_slides.url``. Single transaction."""
    changes = [(s["id"], s["new_url"]) for s in slides if s["changed"]]
    if not changes:
        return 0
    with conn, conn.cursor() as cur:
        for sid, new_url in changes:
            cur.execute(
                "UPDATE homepage_slides SET url = %s, updated_at = NOW() WHERE id = %s",
                (new_url, sid),
            )
    return len(changes)


# ── analysis ─────────────────────────────────────────────────────────────────

def analyse(mapping: list[dict]) -> dict:
    finals = [m["new_slug"] for m in mapping]
    seen: dict[str, int] = {}
    for s in finals:
        seen[s] = seen.get(s, 0) + 1
    dupes = {s for s, n in seen.items() if n > 1}

    casefolded: dict[str, list[str]] = {}
    for s in finals:
        casefolded.setdefault(s.lower(), []).append(s)

    lengths = [len(s) for s in finals]
    return {
        "total": len(mapping),
        "changed": sum(1 for m in mapping if m["changed"]),
        "kept": sum(1 for m in mapping if not m["changed"]),
        "broken": sum(1 for m in mapping if m["reason"] == "broken_lost_ukrainian_letters"),
        "cyrillic": sum(1 for m in mapping if m["reason"] == "cyrillic_to_latin"),
        "hex": sum(1 for m in mapping if m["reason"] == "hex_suffix"),
        "invalid": sum(1 for m in mapping if m["reason"] == "invalid_format"),
        "empty": sum(1 for m in mapping if m["reason"] == "empty_slug"),
        "collisions": sum(1 for m in mapping if m["collision"]),
        "reserved": sum(1 for m in mapping if m["note"] == "RESERVED"),
        "duplicate_final_slugs": sorted(dupes),
        "case_only_collisions": {k: v for k, v in casefolded.items() if len(v) > 1},
        "max_len": max(lengths) if lengths else 0,
        "over_75": [m for m in mapping if len(m["new_slug"]) > 75],
        "over_100": [m for m in mapping if len(m["new_slug"]) > 100],
        "over_120": [m for m in mapping if len(m["new_slug"]) > 120],
        "still_cyrillic": [m for m in mapping if any(ord(c) > 127 for c in m["new_slug"])],
    }


# ── reporting ────────────────────────────────────────────────────────────────

REASON_LABELS = {
    "keep_existing_latin": "already a valid Latin slug (kept verbatim)",
    "broken_lost_ukrainian_letters": "Cyrillic slug lost і/ї/є/ґ (bug) → regenerated",
    "cyrillic_to_latin": "Cyrillic slug → transliterated Latin",
    "invalid_format": "malformed slug (case/double hyphen/edge hyphen) → regenerated",
    "hex_suffix": "legacy hex suffix from old _unique_slug → regenerated",
    "empty_slug": "empty slug → regenerated",
}

CSV_COLUMNS = [
    "id", "parent_id", "name", "old_slug", "new_slug",
    "is_valid_old", "is_valid_new", "changed", "reason", "collision", "note",
]


def write_csv(mapping: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for m in mapping:
            writer.writerow(
                {
                    "id": m["id"],
                    "parent_id": m["parent_id"],
                    "name": m["name"],
                    "old_slug": m["old_slug"],
                    "new_slug": m["new_slug"],
                    "is_valid_old": is_ascii_slug(m["old_slug"]),
                    "is_valid_new": is_ascii_slug(m["new_slug"]),
                    "changed": m["changed"],
                    "reason": m["reason"],
                    "collision": m["collision"],
                    "note": m["note"],
                }
            )


def print_summary(stats: dict, mapping: list[dict]) -> None:
    print("=" * 78)
    print("CATEGORY SLUG MIGRATION — ANALYSIS")
    print("=" * 78)
    print(f"Total categories      : {stats['total']}")
    print(f"Changed               : {stats['changed']}")
    print(f"Kept (valid Latin)    : {stats['kept']}")
    print(f"  broken (lost і/ї/є/ґ): {stats['broken']}")
    print(f"  cyrillic → latin    : {stats['cyrillic']}")
    print(f"  hex suffix          : {stats['hex']}")
    print(f"  invalid format      : {stats['invalid']}")
    print(f"  empty               : {stats['empty']}")
    print(f"Collisions            : {stats['collisions']}")
    print(f"Reserved words        : {stats['reserved']}")
    print()
    print(f"Max slug length       : {stats['max_len']}")
    print(f"  > 75 chars          : {len(stats['over_75'])}")
    print(f"  > 100 chars         : {len(stats['over_100'])}")
    print(f"  > 120 chars         : {len(stats['over_120'])}")
    print()
    print("INTEGRITY CHECKS")
    print(f"  duplicate final slugs   : {len(stats['duplicate_final_slugs'])}"
          f" {stats['duplicate_final_slugs'] or ''}")
    print(f"  case-only collisions    : {len(stats['case_only_collisions'])}")
    print(f"  slugs still Cyrillic    : {len(stats['still_cyrillic'])}")
    print(f"  all finals valid ASCII  : "
          f"{all(is_ascii_slug(m['new_slug']) for m in mapping)}")

    if stats["still_cyrillic"]:
        print("\n!! STILL CYRILLIC — investigate before applying:")
        for m in stats["still_cyrillic"][:20]:
            print(f"   id={m['id']} {m['name']!r} -> {m['new_slug']!r}")

    if stats["case_only_collisions"]:
        print("\n!! CASE-ONLY COLLISIONS:")
        for k, v in list(stats["case_only_collisions"].items())[:20]:
            print(f"   {k!r}: {v}")

    if stats["over_75"]:
        print(f"\nSLUGS LONGER THAN 75 CHARS ({len(stats['over_75'])}):")
        for m in sorted(stats["over_75"], key=lambda x: -len(x["new_slug"])):
            print(f"   {len(m['new_slug']):3d}  id={m['id']:<5} {m['new_slug']}")

    changed = [m for m in mapping if m["changed"]]
    if changed:
        print(f"\nFIRST 30 OF {len(changed)} CHANGES:")
        print(f"  {'ID':<5} {'OLD SLUG':<42} {'NEW SLUG':<40} REASON")
        for m in changed[:30]:
            print(f"  {m['id']:<5} {m['old_slug'][:42]:<42} "
                  f"{m['new_slug'][:40]:<40} {m['reason']}")


def print_summary_integrity(slide_mapping: list[dict]) -> None:
    """Sanity checks for the rewritten slide URLs."""
    unresolved = [s for s in slide_mapping if "verify manually" in s["note"]]
    leftovers = [s for s in slide_mapping if any(ord(c) > 127 for c in s["new_url"])]
    print()
    print("SLIDE INTEGRITY")
    print(f"  unresolved targets      : {len(unresolved)}")
    print(f"  Cyrillic left in new url: {len(leftovers)}")
    for s in unresolved:
        print(f"  !! id={s['id']} {s['old_url']}")


# ── apply / rollback ─────────────────────────────────────────────────────────

def apply_mapping(conn, mapping: list[dict]) -> int:
    """Update only ``categories.slug``. Single transaction; no other column touched."""
    changes = [(m["id"], m["new_slug"]) for m in mapping if m["changed"]]
    with conn, conn.cursor() as cur:
        for cid, new_slug in changes:
            cur.execute("UPDATE categories SET slug = %s WHERE id = %s", (new_slug, cid))
    return len(changes)


def rollback(conn, csv_path: Path) -> int:
    """Restore the original slugs recorded by the dry-run."""
    if not csv_path.exists():
        raise SystemExit(f"rollback needs the mapping file: {csv_path} (run --dry-run first)")
    with csv_path.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    reversible = [
        (int(r["id"]), r["old_slug"]) for r in rows
        if r["changed"] == "True" and r["old_slug"]
    ]
    with conn, conn.cursor() as cur:
        for cid, old_slug in reversible:
            cur.execute("UPDATE categories SET slug = %s WHERE id = %s", (old_slug, cid))
    return len(reversible)


# ── main ─────────────────────────────────────────────────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser(
        description="Phase 2 category slug migration (dry-run / apply / rollback)."
    )
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="analyse only; change nothing")
    mode.add_argument("--apply", action="store_true", help="apply the mapping in one transaction")
    mode.add_argument("--rollback", action="store_true", help="restore slugs from the mapping CSV")
    ap.add_argument("--csv", default=None, help="mapping CSV path to write")
    ap.add_argument(
        "--recorded",
        default=str(REPORT_DIR / "category_slug_migration_map.csv"),
        help="previous dry-run CSV read for the old->new slug mapping "
             "(used to rewrite homepage slide URLs after the categories are migrated)",
    )
    args = ap.parse_args()

    csv_path = Path(args.csv) if args.csv else REPORT_DIR / "category_slug_migration_map.csv"
    recorded_path = Path(args.recorded)

    conn = psycopg2.connect(DB_URL)
    try:
        with conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            rows = fetch_categories(cur)
            slides = fetch_homepage_slides(cur)

        mapping = build_mapping(rows)
        stats = analyse(mapping)
        renames = load_recorded_renames(recorded_path)
        slide_mapping = build_slide_mapping(slides, renames)

        if args.dry_run:
            print_summary(stats, mapping)
            print()
            print("=" * 78)
            print("HOMEPAGE SLIDES (category URLs stored as data)")
            print("=" * 78)
            print(f"Slides: {len(slide_mapping)}   to rewrite: "
                  f"{sum(1 for s in slide_mapping if s['changed'])}")
            for s in slide_mapping:
                mark = "->" if s["changed"] else "  "
                print(f"  {mark} id={s['id']:<4} {s['old_url'][:38]:38} {s['new_url'][:38]:38} {s['note'][:44]}")
            print()
            print_summary_integrity(slide_mapping)
            write_csv(mapping, csv_path)
            print(f"\nFull mapping written to: {csv_path}")
            print("DRY RUN — database unchanged.")
            # Non-zero exit when the run is not safe to apply.
            unsafe = (
                stats["duplicate_final_slugs"]
                or stats["still_cyrillic"]
                or stats["case_only_collisions"]
                or stats["reserved"]
                or any("verify manually" in s["note"] for s in slide_mapping)
            )
            return 2 if unsafe else 0

        if args.apply:
            changed = apply_mapping(conn, mapping)
            slides_changed = apply_slide_mapping(conn, slide_mapping)
            print(f"Applied {changed} category slug updates.")
            print(f"Applied {slides_changed} homepage slide URL updates.")
            print(f"Rollback with: --rollback --csv {csv_path}")
            return 0

        restored = rollback(conn, csv_path)
        print(f"Restored {restored} slugs from {csv_path}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
