#!/usr/bin/env python3
"""Build ``channel_mappings_079.json`` for Royal Toys outbound (Rozetka + Prom).

Run from repo root (requires PostgreSQL with channel taxonomy loaded):

    python migrations/data/royaltoys/build_channel_079_payload.py

Does not apply migrations. Committed JSON is the migration payload source of truth.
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
PAYLOAD = OUT / "channel_mappings_079.json"
REVIEW = OUT / "channel_mappings_079_review.json"

# High-confidence semantic targets (slug → roz external_id). Not name-fuzzy guesses.
ROZETKA_CURATED: dict[str, tuple[str, str, str]] = {
    "almazna-mozaika-rt": ("4631333", "Набори алмазної вишивки", "semantic_almaz_mosaic"),
    "3d-pazly-rt": ("102848", "Пазли", "semantic_puzzle_family"),
    "конструктори": ("97420", "Дитячі конструктори", "semantic_constructors"),
    "zoshyty": ("2986072", "Зошити учнівські", "semantic_school_notebooks"),
    "ihrashkovi-fihurky-ta-kolektsiyni-ihrashky": (
        "99253",
        "Ігрові фігурки",
        "semantic_figurines",
    ),
    "rt-колекційні-іграшкові-моделі": ("103338", "Колекційні модельки", "semantic_collectible_models"),
    "rt-пісочні-набори": ("99674", "Ігрові набори", "semantic_sand_play_sets"),
    "rt-скрапбукінг": ("4632201", "Скрапбукінг і кардмейкінг", "semantic_scrapbooking"),
}

PROM_BOOK_SLUGS = frozenset(
    {
        "dytiachi-knyhy",
        "zoshyty",
        "aksesuary-dlya-knyh",
        "rt-обкладинки",
        "rt-альбоми-для-новонароджених",
    }
)
PROM_BOOKS = ("2020", "Книги")
PROM_LEISURE = ("1011", "Дозвілля, навчання, розвиток")
PROM_CONSTRUCTORS = ("2614", "конструктори")  # existing internal slug mapping name in DB


def _dsn() -> str:
    url = os.environ.get("DATABASE_URL") or os.environ.get("TEST_DATABASE_URL")
    if url:
        return url.replace("postgresql+asyncpg://", "postgresql://").replace("+asyncpg", "")
    return "postgresql://gadgeto:gadgeto@localhost:5432/gadgeto"


def main() -> None:
    conn = psycopg2.connect(_dsn())
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    cur.execute("SELECT external_id, name FROM channel_external_categories WHERE channel_id = 1")
    roz_by_norm: dict[str, dict] = {}
    for row in cur.fetchall():
        n = _normalize(row["name"] or "")
        if n and n not in roz_by_norm:
            roz_by_norm[n] = row

    cur.execute(
        """
        SELECT DISTINCT c.id, c.slug, c.name, p.slug AS parent_slug
        FROM categories c
        LEFT JOIN categories p ON p.id = c.parent_id
        JOIN product_categories pc ON pc.category_id = c.id
        JOIN products pr ON pr.id = pc.product_id
        JOIN suppliers s ON s.id = pr.supplier_id AND s.code = 'royaltoys'
        """
    )
    rt_cats = cur.fetchall()

    cur.execute(
        """
        SELECT c.slug,
               ccm.channel_id,
               ccm.external_category_id,
               ccm.external_category_name,
               ccm.status
        FROM channel_category_mappings ccm
        JOIN categories c ON c.id = ccm.internal_category_id
        WHERE ccm.status = 'accepted'
        """
    )
    existing = {(r["slug"], r["channel_id"]): r for r in cur.fetchall()}

    roz_rows: list[dict] = []
    prom_rows: list[dict] = []
    review: list[dict] = []
    seen_roz: set[str] = set()
    seen_prom: set[str] = set()

    for cat in rt_cats:
        slug = cat["slug"]
        name = cat["name"] or ""

        if (slug, 1) in existing:
            continue

        method = None
        ext_id = ext_name = None

        norm = _normalize(name)
        hit = roz_by_norm.get(norm)
        if hit:
            method = "exact_name"
            ext_id, ext_name = hit["external_id"], hit["name"]
        elif slug in ROZETKA_CURATED:
            ext_id, ext_name, method = ROZETKA_CURATED[slug]

        if ext_id and slug not in seen_roz:
            seen_roz.add(slug)
            roz_rows.append(
                {
                    "internal_slug": slug,
                    "external_category_id": str(ext_id),
                    "external_category_name": ext_name,
                    "method": method,
                    "confidence": 1.0 if method == "exact_name" else 0.95,
                }
            )
        elif slug not in seen_roz:
            review.append(
                {
                    "internal_slug": slug,
                    "internal_name": name,
                    "channel": "rozetka",
                    "reason": "no_exact_or_curated_rozetka_target",
                }
            )

        if (slug, 2) in existing:
            continue
        if slug == "конструктори":
            peid, pname = PROM_CONSTRUCTORS
            prom_rows.append(
                {
                    "internal_slug": slug,
                    "external_category_id": peid,
                    "external_category_name": pname,
                    "method": "existing_gadgeto_prom",
                    "confidence": 1.0,
                }
            )
            seen_prom.add(slug)
            continue
        if slug in PROM_BOOK_SLUGS:
            peid, pname = PROM_BOOKS
            prom_rows.append(
                {
                    "internal_slug": slug,
                    "external_category_id": peid,
                    "external_category_name": pname,
                    "method": "prom_book_bucket",
                    "confidence": 0.85,
                }
            )
            seen_prom.add(slug)
            continue
        # Prom taxonomy has no per-leaf toy classes; map only when Rozetka target is accepted.
        roz_ok = slug in seen_roz or (slug, 1) in existing
        if roz_ok and slug not in seen_prom:
            peid, pname = PROM_LEISURE
            prom_rows.append(
                {
                    "internal_slug": slug,
                    "external_category_id": peid,
                    "external_category_name": pname,
                    "method": "prom_leisure_parent_bucket",
                    "confidence": 0.75,
                }
            )
            seen_prom.add(slug)
        elif slug not in seen_prom:
            review.append(
                {
                    "internal_slug": slug,
                    "internal_name": name,
                    "channel": "prom",
                    "reason": "rozetka_unmapped_no_prom_bucket",
                }
            )

    payload = {
        "supplier_code": "royaltoys",
        "revision": "079_royaltoys_channel_mappings",
        "rozetka_category_mappings": roz_rows,
        "prom_category_mappings": prom_rows,
    }
    PAYLOAD.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    REVIEW.write_text(json.dumps(review, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {len(roz_rows)} rozetka + {len(prom_rows)} prom mappings")
    print(f"Review queue: {len(review)} categories → {REVIEW}")
    conn.close()


if __name__ == "__main__":
    main()
