#!/usr/bin/env python3
"""Full Royal Toys outbound audit (Rozetka + Prom) with A/B/C/D tiers.

Outputs (under migrations/data/royaltoys/):
  - channel_mappings_083.json        — tier-A only (new vs 079+081 committed payloads)
  - outbound_disputes.json           — tier B/C/D for human review
  - outbound_coverage_summary.json   — counters
  - channel_mappings_079_review.json — refreshed, sorted by product_count

``channel_mappings_081.json`` is frozen; do not regenerate it here.

Run: python migrations/data/royaltoys/audit_outbound_full.py
"""
from __future__ import annotations

import json
import os
import sys
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "backend"))

import psycopg2
import psycopg2.extras

from app.channels.rozetka.mapping_suggestions import _normalize

OUT = Path(__file__).resolve().parent
def _payload_slugs(filename: str, section: str) -> set[str]:
    path = OUT / filename
    if not path.is_file():
        return set()
    data = json.loads(path.read_text(encoding="utf-8"))
    return {r["internal_slug"] for r in data.get(section, [])}


CAT079 = json.loads((OUT / "channel_mappings_079.json").read_text(encoding="utf-8"))
SLUGS_079_ROZ = {r["internal_slug"] for r in CAT079["rozetka_category_mappings"]}
SLUGS_079_PROM = {r["internal_slug"] for r in CAT079["prom_category_mappings"]}
SLUGS_081_ROZ = _payload_slugs("channel_mappings_081.json", "rozetka_category_mappings")
SLUGS_081_PROM = _payload_slugs("channel_mappings_081.json", "prom_category_mappings")
SLUGS_085_ROZ = _payload_slugs("channel_mappings_085.json", "rozetka_category_mappings")
SLUGS_085_PROM = _payload_slugs("channel_mappings_085.json", "prom_category_mappings")
# Frozen migration payloads (083 is regenerated each audit run).
COMMITTED_ROZ = SLUGS_079_ROZ | SLUGS_081_ROZ | SLUGS_085_ROZ
COMMITTED_PROM = SLUGS_079_PROM | SLUGS_081_PROM | SLUGS_085_PROM

# Tier A: semantic targets verified against channel_external_categories (not fuzzy).
ROZETKA_CURATED_A: dict[str, tuple[str, str, str]] = {
    "almazna-mozaika-rt": ("4631333", "Набори алмазної вишивки", "semantic_almaz_mosaic"),
    "3d-pazly-rt": ("102848", "Пазли", "semantic_puzzle_family"),
    "pazly": ("102848", "Пазли", "semantic_puzzles"),
    "конструктори": ("97420", "Дитячі конструктори", "semantic_constructors"),
    "zoshyty": ("2986072", "Зошити учнівські", "semantic_school_notebooks"),
    "ihrashkovi-fihurky-ta-kolektsiyni-ihrashky": ("99253", "Ігрові фігурки", "semantic_figurines"),
    "rt-колекційні-іграшкові-моделі": ("103338", "Колекційні модельки", "semantic_collectible_models"),
    "rt-пісочні-набори": ("99674", "Ігрові набори", "semantic_sand_play_sets"),
    "rt-скрапбукінг": ("4632201", "Скрапбукінг і кардмейкінг", "semantic_scrapbooking"),
    "rt-дерев-яна-зброя": ("104013", "Іграшкова зброя", "semantic_toy_weapons"),
    "rt-тимчасові-татуювання": ("4632124", "Наклейки, стикери, тату", "semantic_temp_tattoo_stickers"),
    "rt-художня-творчість": ("102912", "Дитяча творчість", "semantic_child_art"),
    "rt-фетр-фоаміран-гофропапір": ("4644248", "Фоаміран", "semantic_foamiran_primary"),
    "rozmalovky": ("100784", "Розвиток і творчість", "semantic_coloring_books"),
    "dytiachi-knyhy": ("4326572", "Книги", "semantic_children_books_broad"),
    "kartyny-stikery-rt": ("4632124", "Наклейки, стикери, тату", "semantic_sticker_art"),
    "rt-наліпки": ("4632124", "Наклейки, стикери, тату", "semantic_stickers"),
    "rt-аксесуари-для-фітнесу": (
        "4676059",
        "Екіпірування та аксесуари для фітнесу",
        "semantic_fitness_accessories",
    ),
    "rt-заготовки-для-декорування": ("4652436", "Заготовки для рукоділля", "semantic_craft_blanks"),
    "rt-акрилові-фарби": ("4141120", "Фарби для малювання", "semantic_art_paints"),
    "rt-альбоми": ("3302600", "Альбоми для малювання", "semantic_drawing_albums"),
    "rt-різні-іграшки-антистрес": ("4627374", "Антистреси", "semantic_antistress"),
    "rt-сквіши": ("4627374", "Антистреси", "semantic_squishies"),
    "rt-фломастери-маркери": ("4630419", "Маркери та лінери", "semantic_markers"),
    "rt-машинки-іграшкові-для-дітей": (
        "102003",
        "Іграшкові машинки та техніка",
        "semantic_toy_vehicles",
    ),
    "rt-міські-служби-іграшкові-машинки": (
        "102003",
        "Іграшкові машинки та техніка",
        "semantic_toy_service_vehicles",
    ),
    "rt-брязкальця-підвіски": ("103323", "Брязкальця та гризунці", "semantic_rattles_teethers"),
    "rt-гантелі-штанги-і-гирі": ("146633", "Гантелі, диски, грифи, замки", "semantic_free_weights"),
    "rt-м-ячі-для-фітнесу-фітболи": ("4669273", "Фітнес м'ячі", "semantic_fitness_balls"),
    "rt-хулахупи-фітнес-обручі": ("144743", "Спортивні обручі", "semantic_hula_hoops"),
    "rt-фітнес-резинки": ("4676059", "Екіпірування та аксесуари для фітнесу", "semantic_fitness_bands"),
    "rt-килимки-для-йоги-та-фітнесу": ("4676041", "Йога і пілатес", "semantic_yoga_mats"),
    "rt-товари-для-фітнесу-та-аеробіки": ("132895", "Фітнес", "semantic_fitness_general"),
    "rt-кінетичний-пісок": (
        "4632145",
        "Різні набори для дитячої творчості",
        "semantic_kinetic_sand",
    ),
    "rt-дитячі-набори-для-дослідів": (
        "102843",
        "Набори для наукових досліджень",
        "semantic_science_kits",
    ),
    "rt-ляльки-lol-лол-аксесуари": ("99392", "Ляльки", "semantic_dolls"),
    "rt-рюкзаки-та-сумки": ("163943", "Шкільні рюкзаки та ранці", "semantic_school_bags"),
    "rt-прикраси-своїми-руками": ("4652261", "Заготовки для біжутерії", "semantic_diy_jewelry"),
}

PROM_BOOK_SLUGS = frozenset(
    {
        "dytiachi-knyhy",
        "zoshyty",
        "aksesuary-dlya-knyh",
        "rt-обкладинки",
        "rt-альбоми-для-новонароджених",
        "rozmalovky",
    }
)
PROM_BOOKS = ("2020", "Книги")
PROM_LEISURE = ("1011", "Дозвілля, навчання, розвиток")
PROM_CONSTRUCTORS = ("2614", "конструктори")


def _dsn() -> str:
    url = os.environ.get("DATABASE_URL", "postgresql://gadgeto:gadgeto@localhost:5432/gadgeto")
    return url.replace("postgresql+asyncpg://", "postgresql://").replace("+asyncpg", "")


def _prom_tier_a(slug: str, roz_ok: bool) -> tuple[str, str, str, str] | None:
    if slug == "конструктори":
        return PROM_CONSTRUCTORS[0], PROM_CONSTRUCTORS[1], "prom_constructors", "A"
    if slug in PROM_BOOK_SLUGS:
        return PROM_BOOKS[0], PROM_BOOKS[1], "prom_books", "A"
    # Prom taxonomy is coarse (~61 leaves); leisure bucket is tier A when Roz is confirmed.
    if roz_ok:
        return PROM_LEISURE[0], PROM_LEISURE[1], "prom_leisure_coarse", "A"
    return None


def main() -> None:
    conn = psycopg2.connect(_dsn())
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    cur.execute("SELECT external_id, name FROM channel_external_categories WHERE channel_id = 1")
    roz_rows = cur.fetchall()
    roz_by_norm = {}
    roz_list = []
    for r in roz_rows:
        n = _normalize(r["name"] or "")
        roz_list.append((r["external_id"], r["name"], n))
        if n and n not in roz_by_norm:
            roz_by_norm[n] = r

    cur.execute("SELECT external_id, name FROM channel_external_categories WHERE channel_id = 2")
    prom_by_norm = {
        _normalize(r["name"] or ""): r for r in cur.fetchall() if r.get("name")
    }

    cur.execute(
        """
        SELECT c.slug, c.name, COUNT(p.id) AS product_count,
               ccm_r.external_category_id AS roz_mapped,
               ccm_p.external_category_id AS prom_mapped
        FROM categories c
        JOIN product_categories pc ON pc.category_id = c.id
        JOIN products p ON p.id = pc.product_id
        JOIN suppliers s ON s.id = p.supplier_id AND s.code = 'royaltoys'
        LEFT JOIN channel_category_mappings ccm_r
          ON ccm_r.internal_category_id = c.id AND ccm_r.channel_id = 1 AND ccm_r.status = 'accepted'
        LEFT JOIN channel_category_mappings ccm_p
          ON ccm_p.internal_category_id = c.id AND ccm_p.channel_id = 2 AND ccm_p.status = 'accepted'
        GROUP BY c.slug, c.name, ccm_r.external_category_id, ccm_p.external_category_id
        """
    )
    cats = cur.fetchall()

    tier_a_roz: list[dict] = []
    tier_a_prom: list[dict] = []
    disputes: list[dict] = []
    counts = Counter()

    for cat in sorted(cats, key=lambda x: -x["product_count"]):
        slug = cat["slug"]
        name = cat["name"] or ""
        n = _normalize(name)
        pc = int(cat["product_count"])

        roz_tier = None
        roz_row = None
        if cat["roz_mapped"] or slug in COMMITTED_ROZ:
            counts["roz_already"] += pc
            roz_tier = "existing"
        elif n in roz_by_norm:
            hit = roz_by_norm[n]
            roz_tier = "A"
            roz_row = {
                "internal_slug": slug,
                "external_category_id": str(hit["external_id"]),
                "external_category_name": hit["name"],
                "method": "exact_name",
                "confidence": 1.0,
                "tier": "A",
            }
        elif slug in ROZETKA_CURATED_A:
            eid, en, method = ROZETKA_CURATED_A[slug]
            if eid not in {r[0] for r in roz_list}:
                disputes.append(
                    _dispute("rozetka", slug, name, pc, "C", f"curated id {eid} not in taxonomy", [])
                )
                counts["roz_C"] += pc
                roz_tier = "C"
            else:
                roz_tier = "A"
                roz_row = {
                    "internal_slug": slug,
                    "external_category_id": eid,
                    "external_category_name": en,
                    "method": method,
                    "confidence": 0.95,
                    "tier": "A",
                }
        else:
            cands = []
            for eid, en, enorm in roz_list:
                if not enorm:
                    continue
                sim = SequenceMatcher(None, n, enorm).ratio()
                if sim >= 0.72:
                    cands.append({"external_id": eid, "name": en, "similarity": round(sim, 4)})
            cands.sort(key=lambda x: -x["similarity"])
            if cands and cands[0]["similarity"] >= 0.92 and (
                len(cands) == 1 or cands[0]["similarity"] - cands[1]["similarity"] >= 0.05
            ):
                roz_tier = "B"
                disputes.append(
                    _dispute(
                        "rozetka",
                        slug,
                        name,
                        pc,
                        "B",
                        "unique high fuzzy match",
                        cands[:5],
                        cands[0],
                    )
                )
                counts["roz_B"] += pc
            elif cands:
                roz_tier = "C"
                disputes.append(
                    _dispute("rozetka", slug, name, pc, "C", "multiple or medium fuzzy candidates", cands[:5])
                )
                counts["roz_C"] += pc
            else:
                roz_tier = "D"
                disputes.append(_dispute("rozetka", slug, name, pc, "D", "no rozetka candidate >= 0.72", []))
                counts["roz_D"] += pc

        roz_ok = roz_tier in ("A", "existing") or roz_row is not None
        if roz_row and slug not in COMMITTED_ROZ:
            tier_a_roz.append(roz_row)
            counts["roz_A_new"] += pc

        # Prom
        if cat["prom_mapped"] or slug in COMMITTED_PROM:
            counts["prom_existing"] += pc
        else:
            prom = _prom_tier_a(slug, roz_ok)
            if prom and prom[3] == "A":
                if slug not in COMMITTED_PROM:
                    tier_a_prom.append(
                        {
                            "internal_slug": slug,
                            "external_category_id": prom[0],
                            "external_category_name": prom[1],
                            "method": prom[2],
                            "confidence": 0.9,
                            "tier": "A",
                        }
                    )
                counts["prom_A"] += pc
            elif n in prom_by_norm:
                hit = prom_by_norm[n]
                disputes.append(
                    _dispute(
                        "prom",
                        slug,
                        name,
                        pc,
                        "B",
                        "exact prom name but not verified leaf semantics",
                        [{"external_id": hit["external_id"], "name": hit["name"]}],
                    )
                )
                counts["prom_B"] += pc
            else:
                disputes.append(
                    _dispute("prom", slug, name, pc, "D", "no prom mapping rule", [])
                )
                counts["prom_D"] += pc

    payload_083 = {
        "supplier_code": "royaltoys",
        "revision": "083_royaltoys_channel_mappings_wave2",
        "rozetka_category_mappings": tier_a_roz,
        "prom_category_mappings": tier_a_prom,
    }
    (OUT / "channel_mappings_083.json").write_text(
        json.dumps(payload_083, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    disputes.sort(key=lambda x: (-x["product_count"], x["channel"], x["tier"]))
    (OUT / "outbound_disputes.json").write_text(
        json.dumps(disputes, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    review = [
        {k: d[k] for k in ("internal_slug", "internal_name", "product_count", "channel", "tier", "reason", "candidates")}
        for d in disputes
    ]
    (OUT / "channel_mappings_079_review.json").write_text(
        json.dumps(review, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    summary = {
        "supplier": "royaltoys",
        "categories_with_products": len(cats),
        "product_instances": sum(c["product_count"] for c in cats),
        "tier_a_roz_new_in_083": len(tier_a_roz),
        "tier_a_prom_new_in_083": len(tier_a_prom),
        "dispute_rows": len(disputes),
        "product_count_by_bucket": dict(counts),
    }
    (OUT / "outbound_coverage_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    conn.close()


def _dispute(channel, slug, name, pc, tier, reason, candidates, recommended=None):
    return {
        "channel": channel,
        "internal_slug": slug,
        "internal_name": name,
        "product_count": pc,
        "tier": tier,
        "reason": reason,
        "candidates": candidates,
        "recommended": recommended,
        "question": f"Confirm {channel} mapping for «{name}» ({slug}), {pc} SKUs?",
    }


if __name__ == "__main__":
    main()
