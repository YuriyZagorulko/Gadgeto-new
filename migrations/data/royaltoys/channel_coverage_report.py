#!/usr/bin/env python3
"""Print Royal Toys inbound/outbound coverage summary (read-only)."""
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

PAYLOAD = Path(__file__).resolve().parent / "channel_mappings_079.json"


def _dsn() -> str:
    url = os.environ.get("DATABASE_URL", "postgresql://gadgeto:gadgeto@localhost:5432/gadgeto")
    return url.replace("postgresql+asyncpg://", "postgresql://").replace("+asyncpg", "")


def main() -> None:
    payload = json.loads(PAYLOAD.read_text(encoding="utf-8"))
    roz_slugs = {r["internal_slug"] for r in payload["rozetka_category_mappings"]}
    prom_slugs = {r["internal_slug"] for r in payload["prom_category_mappings"]}

    conn = psycopg2.connect(_dsn())
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    cur.execute("SELECT COUNT(*) n FROM supplier_categories sc JOIN suppliers s ON s.id=sc.supplier_id WHERE s.code='royaltoys'")
    rt_supplier_cats = cur.fetchone()["n"]

    cur.execute(
        "SELECT COUNT(*) n FROM category_mappings cm "
        "JOIN supplier_categories sc ON sc.id=cm.supplier_category_id "
        "JOIN suppliers s ON s.id=sc.supplier_id WHERE s.code='royaltoys'"
    )
    inbound_cat_maps = cur.fetchone()["n"]

    cur.execute("SELECT COUNT(*) n FROM products p JOIN suppliers s ON s.id=p.supplier_id WHERE s.code='royaltoys'")
    rt_products = cur.fetchone()["n"]

    cur.execute(
        """
        SELECT p.id, c.slug
        FROM products p
        JOIN suppliers s ON s.id=p.supplier_id AND s.code='royaltoys'
        JOIN product_categories pc ON pc.product_id=p.id
        JOIN categories c ON c.id=pc.category_id
        """
    )
    prods = cur.fetchall()

    def cov(slugs: set[str]) -> int:
        return sum(1 for p in prods if p["slug"] in slugs)

    print("=== Royal Toys coverage ===")
    print(f"Supplier categories (dict): {rt_supplier_cats}")
    print(f"Inbound category_mappings: {inbound_cat_maps}")
    print(f"Imported products: {rt_products}")
    print(f"079 Rozetka category targets (payload): {len(roz_slugs)}")
    print(f"079 Prom category targets (payload): {len(prom_slugs)}")
    print(f"Products in 079 Rozetka slug set: {cov(roz_slugs)} ({100*cov(roz_slugs)/max(rt_products,1):.1f}%)")
    print(f"Products in 079 Prom slug set: {cov(prom_slugs)} ({100*cov(prom_slugs)/max(rt_products,1):.1f}%)")
    conn.close()


if __name__ == "__main__":
    main()
