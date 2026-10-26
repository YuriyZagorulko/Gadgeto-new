"""Prom.ua **marketplace** portal categories (not seller cabinet groups).

Official Public API v1 does not expose the full portal tree.  We persist:

* rows from ``migrations/data/prom/portal_categories_seed.json`` (versioned);
* optional harvest from ``GET /products/list`` → ``product.category`` objects.

Seller cabinet groups stay in :mod:`app.channels.prom.taxonomy` with
``taxonomy_kind = seller_group``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Literal, Optional

import psycopg2
import psycopg2.extras

from app.channels.prom.client import PromApiClient, is_prom_configured
from app.channels.prom.errors import PROM_NOT_CONFIGURED_MESSAGE, PromNotConfiguredError
from app.channels.prom.cabinet_taxonomy import fetch_cabinet_portal_categories
from app.channels.prom.portal_seed_path import default_cabinet_seed_path, default_seed_path
from app.channels.prom.taxonomy_kinds import TAXONOMY_KIND_MARKETPLACE
from app.core.db_connect import DB

logger = logging.getLogger("prom.portal_taxonomy")

PROM_CHANNEL_ID = 2
DEFAULT_SEED_PATH = default_seed_path()
DEFAULT_CABINET_SEED_PATH = default_cabinet_seed_path()


def load_seed_records(seed_path: Path | None = None) -> list[dict[str, Any]]:
    path = seed_path or DEFAULT_SEED_PATH
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = data.get("portal_categories") or data.get("categories") or []
    out: list[dict[str, Any]] = []
    for row in rows:
        eid = str(row.get("external_id") or "").strip()
        name = (row.get("name") or "").strip()
        if not eid or not name:
            continue
        parent = row.get("parent_external_id")
        out.append({
            "external_id": eid,
            "name": name,
            "parent_external_id": str(parent).strip() if parent else None,
        })
    return out


def load_cabinet_seed_records(seed_path: Path | None = None) -> list[dict[str, Any]]:
    """Load full cabinet XLS-derived marketplace categories from versioned JSON."""
    path = seed_path or DEFAULT_CABINET_SEED_PATH
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = data.get("portal_categories") or data.get("categories") or []
    out: list[dict[str, Any]] = []
    for row in rows:
        eid = str(row.get("external_id") or "").strip()
        name = (row.get("name") or "").strip()
        if not eid or not name:
            continue
        parent = row.get("parent_external_id")
        out.append({
            "external_id": eid,
            "name": name,
            "parent_external_id": str(parent).strip() if parent else None,
            "path": row.get("path"),
            "portal_url": row.get("portal_url"),
        })
    return out


async def harvest_marketplace_categories_from_products() -> list[dict[str, Any]]:
    """Collect unique ``product.category`` ids from the seller catalogue."""
    if not is_prom_configured():
        raise PromNotConfiguredError(PROM_NOT_CONFIGURED_MESSAGE)

    seen: dict[str, str] = {}
    last_id: Optional[int] = None
    async with PromApiClient() as client:
        while True:
            params: dict[str, Any] = {"limit": 100}
            if last_id is not None:
                params["last_id"] = last_id
            response = await client._request("GET", "/products/list", params=params)
            products = response.get("products") or []
            if not products:
                break
            for product in products:
                category = product.get("category")
                if not isinstance(category, dict) or not category.get("id"):
                    continue
                eid = str(int(category["id"]))
                caption = (category.get("caption") or "").strip()
                if caption:
                    seen[eid] = caption
            last_id = products[-1]["id"]
            if len(products) < 100:
                break

    return [
        {"external_id": eid, "name": name, "parent_external_id": None}
        for eid, name in sorted(seen.items(), key=lambda x: int(x[0]) if x[0].isdigit() else 0)
    ]


def merge_category_records(*sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge by ``external_id``; first source wins for name."""
    merged: dict[str, dict[str, Any]] = {}
    for source in sources:
        for row in source:
            eid = row["external_id"]
            if eid not in merged:
                merged[eid] = dict(row)
    return list(merged.values())


def upsert_portal_categories(
    cur,
    channel_id: int,
    records: list[dict[str, Any]],
    *,
    now: Optional[datetime] = None,
) -> dict[str, int]:
    """Insert or update marketplace portal categories."""
    ts = now or datetime.utcnow()
    stats = {"created": 0, "updated": 0}
    for row in records:
        ext_id = row["external_id"]
        name = row["name"]
        parent_id = row.get("parent_external_id")
        meta = {"prom_taxonomy_source": "portal_import"}
        if row.get("path"):
            meta["path"] = row["path"]
        if row.get("portal_url"):
            meta["portal_url"] = row["portal_url"]
        raw = json.dumps(meta, ensure_ascii=False)
        cur.execute(
            "SELECT id, taxonomy_kind FROM channel_external_categories "
            "WHERE channel_id=%s AND external_id=%s",
            (channel_id, ext_id),
        )
        existing = cur.fetchone()
        if existing:
            cur.execute(
                """UPDATE channel_external_categories
                   SET name=%s, parent_external_id=%s, taxonomy_kind=%s,
                       raw_json=%s, fetched_at=%s, updated_at=%s
                   WHERE id=%s""",
                (name, parent_id, TAXONOMY_KIND_MARKETPLACE, raw, ts, ts, existing["id"]),
            )
            stats["updated"] += 1
        else:
            cur.execute(
                """INSERT INTO channel_external_categories
                   (channel_id, external_id, name, parent_external_id, taxonomy_kind,
                    raw_json, fetched_at, created_at, updated_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (channel_id, ext_id, name, parent_id, TAXONOMY_KIND_MARKETPLACE,
                 raw, ts, ts, ts),
            )
            stats["created"] += 1
    return stats


def import_portal_taxonomy(
    channel_id: int = PROM_CHANNEL_ID,
    *,
    seed_path: Path | None = None,
    source: Literal["legacy_seed", "cabinet_json", "cabinet_xls"] = "legacy_seed",
    include_product_harvest: bool = False,
    progress_cb: Optional[Callable] = None,
) -> dict[str, Any]:
    """Load portal categories from seed JSON, cabinet JSON, or live cabinet XLS."""
    if source == "cabinet_xls":
        records = fetch_cabinet_portal_categories()
    elif source == "cabinet_json":
        records = load_cabinet_seed_records(seed_path)
    else:
        records = load_seed_records(seed_path)
    if include_product_harvest and source != "cabinet_xls":
        if progress_cb:
            progress_cb("fetch", 0, 0, "Harvesting portal categories from products API")
        harvested = asyncio.run(harvest_marketplace_categories_from_products())
        records = merge_category_records(records, harvested)

    if progress_cb:
        progress_cb("categories", len(records), 0, f"Upserting {len(records)} portal categories")

    conn = psycopg2.connect(DB)
    conn.autocommit = False
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        stats = upsert_portal_categories(cur, channel_id, records)
        conn.commit()
        stats["total"] = len(records)
        return stats
    except Exception:
        conn.rollback()
        logger.exception("Prom portal taxonomy import failed")
        raise
    finally:
        cur.close()
        conn.close()


__all__ = [
    "DEFAULT_CABINET_SEED_PATH",
    "DEFAULT_SEED_PATH",
    "harvest_marketplace_categories_from_products",
    "import_portal_taxonomy",
    "load_cabinet_seed_records",
    "load_seed_records",
    "merge_category_records",
    "upsert_portal_categories",
]
