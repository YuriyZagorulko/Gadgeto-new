"""Admin API endpoints for Prom.ua channel management.

Status, feed generation, connection test and stock sync.
"""

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException

from app.api.admin.deps import require_admin
from app.core.db_connect import admin_cursor
from app.channels.prom.client import (
    PromApiClient,
    is_prom_configured,
)
from app.channels.prom.feed import generate_feed, FEED_PATH

logger = logging.getLogger("admin.prom")

router = APIRouter(prefix="/channels/prom", tags=["admin-prom-channel"])

PROM_CHANNEL_ID = 2


def _prom_or_404():
    """Raise 404 if Prom.ua is not configured."""
    if not is_prom_configured():
        raise HTTPException(
            status_code=404,
            detail="Prom.ua integration не налаштовано (PROM_TOKEN порожній)",
        )


@router.get("/status")
def prom_status(user=Depends(require_admin)):
    """Return Prom.ua channel status."""
    _prom_or_404()
    conn, cur = admin_cursor()
    try:
        cur.execute(
            "SELECT id, is_enabled, created_at FROM channels WHERE code = 'prom'"
        )
        channel = cur.fetchone()
        if not channel:
            return {"configured": True, "channel": None,
                    "message": "Канал Prom.ua не знайдено в БД"}

        # Check last feed generation (last export run for channel)
        cur.execute(
            """SELECT id, created_at, status FROM export_runs
               WHERE channel_id = %s ORDER BY id DESC LIMIT 1""",
            (PROM_CHANNEL_ID,),
        )
        last_export = cur.fetchone()

        return {
            "configured": True,
            "channel": {
                "id": channel["id"],
                "is_enabled": channel["is_enabled"],
            },
            "last_export": dict(last_export) if last_export else None,
            "feed_path": FEED_PATH,
        }
    finally:
        conn.close()


@router.post("/test-connection")
async def test_connection(user=Depends(require_admin)):
    """Test the PROM_TOKEN by calling the Prom.ua API."""
    _prom_or_404()
    try:
        async with PromApiClient() as client:
            info = await client.test_connection()
        return {"ok": True, "shop_info": info}
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Помилка підключення до Prom.ua: {exc}",
        )


@router.post("/generate-feed")
def generate_prom_feed(user=Depends(require_admin)):
    """Manually trigger generation of the YML feed."""
    _prom_or_404()
    try:
        result = generate_feed()
        return {"ok": True, **result}
    except Exception as exc:
        logger.exception("Failed to generate Prom.ua feed")
        raise HTTPException(
            status_code=500,
            detail=f"Помилка генерації фіду: {exc}",
        )


__all__ = ["router"]
