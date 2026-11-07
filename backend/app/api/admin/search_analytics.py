"""Admin report of storefront searches.

Aggregates stay in PostgreSQL. The handlers never load the event table
into memory: a count, one grouped page, and a paged history.
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.admin.deps import require_admin_role
from app.core.db_connect import admin_cursor

router = APIRouter()

_KYIV = ZoneInfo("Europe/Kyiv")
_PERIODS = frozenset({"today", "7d", "30d", "custom"})
_SORTS = frozenset({"count", "last"})
_ORDERS = frozenset({"asc", "desc"})

_ORDER_SQL = {
    ("count", "desc"): "search_count DESC, last_searched_at DESC",
    ("count", "asc"): "search_count ASC, last_searched_at DESC",
    ("last", "desc"): "last_searched_at DESC, search_count DESC",
    ("last", "asc"): "last_searched_at ASC, search_count DESC",
}


def _bounds(period: str, date_from: str | None, date_to: str | None):
    if period not in _PERIODS:
        raise HTTPException(status_code=400, detail="Невідомий період")
    now = datetime.now(_KYIV)
    if period == "today":
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return start, start + timedelta(days=1)
    if period == "7d":
        return now - timedelta(days=7), now + timedelta(minutes=1)
    if period == "30d":
        return now - timedelta(days=30), now + timedelta(minutes=1)
    if not date_from or not date_to:
        raise HTTPException(status_code=400, detail="Вкажіть початок і кінець періоду")
    try:
        start = datetime.strptime(date_from, "%Y-%m-%d").replace(tzinfo=_KYIV)
        end_day = datetime.strptime(date_to, "%Y-%m-%d").replace(tzinfo=_KYIV)
    except ValueError:
        raise HTTPException(status_code=400, detail="Дата має бути у форматі РРРР-ММ-ДД")
    if end_day < start:
        raise HTTPException(status_code=400, detail="Кінець періоду раніше за початок")
    if (end_day - start).days > 366:
        raise HTTPException(status_code=400, detail="Період не може бути довшим за 366 днів")
    return start, end_day + timedelta(days=1)


def _like(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _iso(value):
    if value is None:
        return None
    return value.isoformat()


@router.get("/search")
def search_report(
    period: str = Query("7d"),
    date_from: str | None = None,
    date_to: str | None = None,
    q: str | None = None,
    sort: str = Query("count"),
    order: str = Query("desc"),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    _user: dict = Depends(require_admin_role),
):
    """Summary cards plus one page of grouped phrases."""
    if sort not in _SORTS or order not in _ORDERS:
        raise HTTPException(status_code=400, detail="Невідоме сортування")
    start, end = _bounds(period, date_from, date_to)
    conn, cur = admin_cursor()
    try:
        cur.execute(
            """
            SELECT COUNT(*) AS events,
                   COUNT(DISTINCT query_normalized) AS phrases
            FROM search_events
            """
        )
        overall = cur.fetchone()

        cur.execute(
            """
            SELECT COUNT(*) AS events
            FROM search_events
            WHERE created_at >= %s AND created_at < %s
            """,
            (start, end),
        )
        period_events = cur.fetchone()["events"]

        where = ["created_at >= %s", "created_at < %s"]
        params: list = [start, end]
        needle = " ".join((q or "").split()).casefold()
        if needle:
            where.append("query_normalized LIKE %s ESCAPE '\\'")
            params.append(_like(needle))
        where_sql = " AND ".join(where)

        cur.execute(
            f"""
            SELECT COUNT(*) AS phrases
            FROM (
                SELECT query_normalized
                FROM search_events
                WHERE {where_sql}
                GROUP BY query_normalized
            ) grouped
            """,
            params,
        )
        phrase_total = cur.fetchone()["phrases"]

        offset = (page - 1) * per_page
        cur.execute(
            f"""
            SELECT query_normalized,
                   (ARRAY_AGG(query_text ORDER BY created_at DESC))[1] AS query_text,
                   COUNT(*) AS search_count,
                   MAX(created_at AT TIME ZONE current_setting('TIMEZONE')) AS last_searched_at,
                   ARRAY_AGG(DISTINCT source ORDER BY source) AS sources
            FROM search_events
            WHERE {where_sql}
            GROUP BY query_normalized
            ORDER BY {_ORDER_SQL[(sort, order)]}
            LIMIT %s OFFSET %s
            """,
            params + [per_page, offset],
        )
        items = [
            {
                "query_normalized": row["query_normalized"],
                "query_text": row["query_text"],
                "search_count": row["search_count"],
                "last_searched_at": _iso(row["last_searched_at"]),
                "sources": list(row["sources"] or []),
            }
            for row in cur.fetchall()
        ]
        return {
            "total_events": overall["events"],
            "unique_phrases": overall["phrases"],
            "period_events": period_events,
            "items": items,
            "total": phrase_total,
            "page": page,
            "per_page": per_page,
        }
    finally:
        conn.close()


@router.get("/search/events")
def search_events(
    normalized: str = Query(..., min_length=1, max_length=200),
    period: str = Query("7d"),
    date_from: str | None = None,
    date_to: str | None = None,
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    _user: dict = Depends(require_admin_role),
):
    """One page of individual searches for a grouped phrase."""
    start, end = _bounds(period, date_from, date_to)
    conn, cur = admin_cursor()
    try:
        params = [normalized, start, end]
        where = "query_normalized = %s AND created_at >= %s AND created_at < %s"
        cur.execute(
            f"SELECT COUNT(*) AS events FROM search_events WHERE {where}",
            params,
        )
        total = cur.fetchone()["events"]
        offset = (page - 1) * per_page
        cur.execute(
            f"""
            SELECT id, query_text, source,
                   created_at AT TIME ZONE current_setting('TIMEZONE') AS created_at
            FROM search_events
            WHERE {where}
            ORDER BY created_at DESC, id DESC
            LIMIT %s OFFSET %s
            """,
            params + [per_page, offset],
        )
        return {
            "items": [
                {
                    "id": row["id"],
                    "query_text": row["query_text"],
                    "source": row["source"],
                    "created_at": _iso(row["created_at"]),
                }
                for row in cur.fetchall()
            ],
            "total": total,
            "page": page,
            "per_page": per_page,
        }
    finally:
        conn.close()
