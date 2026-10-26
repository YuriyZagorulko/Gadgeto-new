"""Prom.ua seller cabinet **groups** sync (Public API ``GET /groups/list``).

These are NOT marketplace portal categories used in YML ``categoryId``.
Portal categories are imported via :mod:`app.channels.prom.portal_taxonomy`
(``taxonomy_kind = marketplace``).

Runs in a background thread (via run_in_executor), so async I/O is wrapped
with asyncio.run().
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from typing import Any, Callable, Optional

import psycopg2
import psycopg2.extras

from app.channels.taxonomy import TaxonomyService
from app.channels.prom.client import PromApiClient, is_prom_configured, _DEFAULT_TIMEOUT
from app.channels.prom.errors import (
    PROM_NOT_CONFIGURED_MESSAGE,
    PromNotConfiguredError,
)
from app.channels.prom.taxonomy_kinds import TAXONOMY_KIND_SELLER_GROUP
from app.core.db_connect import DB

logger = logging.getLogger("prom.taxonomy")

_PAGE_SIZE = 100
PROM_CHANNEL_ID = 2


class PromTaxonomyError(Exception):
    """Raised when taxonomy fetch/refresh fails."""


class PromTaxonomyService(TaxonomyService):
    """Fetches seller cabinet groups and persists them as ``seller_group`` rows."""

    def refresh(
        self,
        channel_id: int = PROM_CHANNEL_ID,
        channel_code: str = "prom",
        progress_cb: Optional[Callable] = None,
    ) -> dict:
        """Fetch all Prom.ua cabinet groups (not marketplace portal categories)."""
        if not is_prom_configured():
            raise PromNotConfiguredError(PROM_NOT_CONFIGURED_MESSAGE)

        if progress_cb:
            progress_cb("init", 0, 0, "Prom.ua seller groups refresh started")

        stats = {"categories_created": 0, "categories_updated": 0, "errors": 0}

        groups = asyncio.run(self._fetch_all_groups())
        total = len(groups)

        if progress_cb:
            progress_cb("fetch", total, 0, f"Fetched {total} groups from Prom.ua API")

        conn = psycopg2.connect(DB)
        conn.autocommit = False
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        now = datetime.utcnow()

        try:
            for idx, group in enumerate(groups):
                ext_id = str(group["id"])
                name = (group.get("name") or "").strip()
                parent_id = str(group["parent_group_id"]) if group.get("parent_group_id") else None

                cur.execute(
                    "SELECT id FROM channel_external_categories WHERE channel_id=%s AND external_id=%s",
                    (channel_id, ext_id),
                )
                existing = cur.fetchone()

                raw = json.dumps(
                    {"prom_taxonomy_source": "public_api_groups"},
                    ensure_ascii=False,
                )
                if existing:
                    cur.execute(
                        """UPDATE channel_external_categories
                           SET name=%s, parent_external_id=%s, taxonomy_kind=%s,
                               raw_json=%s, fetched_at=%s, updated_at=%s
                           WHERE id=%s""",
                        (name, parent_id, TAXONOMY_KIND_SELLER_GROUP, raw, now, now,
                         existing["id"]),
                    )
                    stats["categories_updated"] += 1
                else:
                    cur.execute(
                        """INSERT INTO channel_external_categories
                           (channel_id, external_id, name, parent_external_id,
                            taxonomy_kind, raw_json, fetched_at, created_at, updated_at)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                        (channel_id, ext_id, name, parent_id,
                         TAXONOMY_KIND_SELLER_GROUP, raw, now, now, now),
                    )
                    stats["categories_created"] += 1

                if progress_cb and (idx % 20 == 0):
                    progress_cb("categories", total, idx + 1, f"{idx + 1}/{total} categories saved")

            conn.commit()

            if progress_cb:
                progress_cb("done", total, total,
                            f"{stats['categories_created']} created, {stats['categories_updated']} updated")

        except Exception as exc:
            conn.rollback()
            stats["errors"] += 1
            logger.exception("Prom.ua taxonomy refresh failed")
            raise PromTaxonomyError(f"Taxonomy refresh failed: {exc}") from exc
        finally:
            cur.close()
            conn.close()

        return stats

    async def _fetch_all_groups(self) -> list[dict]:
        """Fetch all Prom.ua groups via paginated API calls."""
        client = PromApiClient()
        all_groups: list[dict] = []
        last_id: Optional[int] = None

        while True:
            params: dict[str, Any] = {"limit": _PAGE_SIZE}
            if last_id is not None:
                params["last_id"] = last_id

            response = await client._request("GET", "/groups/list", params=params)

            if isinstance(response, dict):
                groups = response.get("groups") or []
            elif isinstance(response, list):
                groups = response
            else:
                break

            if not groups:
                break

            all_groups.extend(groups)
            last_id = groups[-1].get("id")
            if len(groups) < _PAGE_SIZE:
                break

        return all_groups


__all__ = ["PromTaxonomyService", "PromTaxonomyError"]
