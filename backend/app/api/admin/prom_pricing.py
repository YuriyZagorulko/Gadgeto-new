"""Admin API for Prom.ua pricing/commission management.

Mirrors ``app.api.admin.rozetka_pricing`` (same lifecycle, same response
contract, same history cleanup) with the Prom.ua specifics:

  * the uploaded document carries FOUR commission modes; the
    ``selected_commission_type`` form field selects which column is imported
    («Єдина комісія» is the default);
  * the selected mode is persisted in ``channel_settings`` under
    ``prom_commission_mode`` and reported back by the status endpoint.

Rules are stored per Prom.ua category in ``prom_category_pricing_rules``
(active version flagged in ``prom_pricing_imports.is_active``) and are read by
``app.services.prom_pricing.PromPricingResolver`` when Prom.ua prices are
computed.
"""

import json
import os
import tempfile
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile

from app.api.admin.deps import require_admin
from app.core.db_connect import admin_cursor
from app.services.prom_pricing_parser import (
    COMMISSION_MODE_ORDER,
    DEFAULT_COMMISSION_MODE,
    is_valid_commission_mode,
    mode_label,
    parse_prom_pricing,
)

router = APIRouter()

PROM_CHANNEL_CODE = "prom"
COMMISSION_MODE_SETTING_KEY = "prom_commission_mode"

_ALLOWED_EXTENSIONS = {".xlsx"}
_MAX_FILE_SIZE = 50 * 1024 * 1024


def _get_active_import(cur):
    cur.execute("""
        SELECT id, original_filename, status, total_rows, categories_found,
               rules_imported, invalid_rows, duplicate_rows, errors_json,
               created_at, updated_at
        FROM prom_pricing_imports
        WHERE is_active = true
        ORDER BY id DESC LIMIT 1
    """)
    return cur.fetchone()


def _get_prom_channel_id(cur) -> int:
    cur.execute("SELECT id FROM channels WHERE code = %s", (PROM_CHANNEL_CODE,))
    row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Канал Prom.ua не знайдено")
    return row["id"]


def _get_commission_mode(cur, channel_id: int) -> str:
    """The commission mode currently selected for the Prom.ua channel."""
    cur.execute(
        "SELECT value FROM channel_settings WHERE channel_id = %s AND key = %s",
        (channel_id, COMMISSION_MODE_SETTING_KEY),
    )
    row = cur.fetchone()
    mode = (row or {}).get("value") if row else None
    return mode if is_valid_commission_mode(mode) else DEFAULT_COMMISSION_MODE


def _set_commission_mode(cur, channel_id: int, mode: str) -> None:
    """Persist the selected commission mode as a channel setting."""
    cur.execute(
        """INSERT INTO channel_settings
               (channel_id, key, value, is_secret, created_at, updated_at)
           VALUES (%s, %s, %s, FALSE, NOW(), NOW())
           ON CONFLICT (channel_id, key)
           DO UPDATE SET value = EXCLUDED.value, updated_at = NOW()""",
        (channel_id, COMMISSION_MODE_SETTING_KEY, mode),
    )



def persist_pricing_import(cur, parsed, filename: str, user_id) -> int:
    """Store a new ACTIVE Prom.ua commission import together with its rules.

    Lifecycle mirrors the Rozetka importer: the new version becomes active, the
    previously active version is kept for history, and older versions (with
    their rules) are removed.  The caller commits the transaction.
    """
    cur.execute("""
        INSERT INTO prom_pricing_imports
            (original_filename, status, total_rows, categories_found,
             rules_imported, invalid_rows, duplicate_rows, errors_json,
             is_active, imported_by_user_id, created_at, updated_at)
        VALUES (%s, 'PROCESSING', %s, %s, %s, %s, %s, %s, false, %s, NOW(), NOW())
        RETURNING id
    """, (
        filename,
        parsed.total_rows, len(parsed.unique_categories),
        len(parsed.rows), len(parsed.invalid), parsed.duplicates,
        json.dumps([r.errors for r in parsed.invalid], ensure_ascii=False)
        if parsed.invalid else None,
        user_id,
    ))
    import_id = cur.fetchone()["id"]

    for rule in parsed.rows:
        cur.execute("""
            INSERT INTO prom_category_pricing_rules
                (import_id, external_category_id, category_name,
                 brand, price_min, price_max, commission_percent, created_at)
            VALUES (%s, %s, %s, NULL, NULL, NULL, %s, NOW())
        """, (
            import_id, rule.external_category_id, rule.category_name,
            rule.commission_percent,
        ))

    cur.execute("SELECT id FROM prom_pricing_imports WHERE is_active = true LIMIT 1")
    old_active = cur.fetchone()
    cur.execute("UPDATE prom_pricing_imports SET is_active = false WHERE is_active = true")

    # Keep the new version plus the previously active one (history), drop older.
    keep = [import_id]
    if old_active:
        keep.append(old_active["id"])
    cur.execute("""
        DELETE FROM prom_category_pricing_rules
        WHERE import_id IN (
            SELECT id FROM prom_pricing_imports
            WHERE is_active = false AND NOT (id = ANY(%s))
        )
    """, (keep,))
    cur.execute("""
        DELETE FROM prom_pricing_imports
        WHERE is_active = false AND NOT (id = ANY(%s))
    """, (keep,))
    cur.execute(
        "UPDATE prom_pricing_imports SET status='SUCCESS', is_active=true,"
        " updated_at=NOW() WHERE id=%s", (import_id,),
    )
    return import_id


@router.get("/pricing/prom/status")
def pricing_status(user=Depends(require_admin)):
    """Prom.ua commission status: active import + selected commission mode."""
    conn, cur = admin_cursor()
    try:
        channel_id = _get_prom_channel_id(cur)
        commission_mode = _get_commission_mode(cur, channel_id)
        base = {
            "commission_mode": commission_mode,
            "commission_mode_label": mode_label(commission_mode),
            "commission_modes": [
                {"key": m, "label": mode_label(m)} for m in COMMISSION_MODE_ORDER
            ],
        }
        active = _get_active_import(cur)
        if not active:
            return {**base, "active": False, "imports": []}
        # Previous import, kept for history display.
        cur.execute("""
            SELECT id, original_filename, created_at, status, total_rows,
                   categories_found, rules_imported, invalid_rows, duplicate_rows
            FROM prom_pricing_imports
            WHERE is_active = false AND status = 'SUCCESS'
            ORDER BY id DESC LIMIT 1
        """)
        prev = cur.fetchone()
        return {
            **base,
            "active": True,
            "import_id": active["id"],
            "filename": active["original_filename"],
            "status": active["status"],
            "total_rows": active["total_rows"],
            "categories_found": active["categories_found"],
            "rules_imported": active["rules_imported"],
            "invalid_rows": active["invalid_rows"],
            "duplicate_rows": active["duplicate_rows"],
            "errors": json.loads(active["errors_json"]) if active["errors_json"] else [],
            "created_at": active["created_at"].isoformat() if active["created_at"] else None,
            "updated_at": active["updated_at"].isoformat() if active["updated_at"] else None,
            "previous": {
                "filename": prev["original_filename"],
                "created_at": prev["created_at"].isoformat() if prev["created_at"] else None,
                "rules_imported": prev["rules_imported"],
            } if prev else None,
        }
    finally:
        conn.close()


@router.post("/pricing/prom/import")
@router.post("/channels/prom/commission/upload")
def import_pricing_file(
        file: UploadFile = File(...),
        selected_commission_type: str = Form(DEFAULT_COMMISSION_MODE),
        user=Depends(require_admin),
):
    """Upload a Prom.ua commission XLSX and store the selected mode's rates.

    The column named by ``selected_commission_type`` («Єдина комісія» by
    default) is materialised into one commission rule per Prom.ua category.
    The mode itself is persisted in the channel settings, so the admin UI and
    the pricing engine always agree on the active mode.

    Allowed: .xlsx up to 50 MB.  The parsed document replaces the previously
    active commission set (the previous version is kept for history).
    """
    mode = (selected_commission_type or "").strip() or DEFAULT_COMMISSION_MODE
    if not is_valid_commission_mode(mode):
        raise HTTPException(
            status_code=422,
            detail="Невідомий режим комісії. Доступні: "
                   + ", ".join(COMMISSION_MODE_ORDER),
        )

    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in _ALLOWED_EXTENSIONS:
        raise HTTPException(422, detail="Дозволено лише файли .xlsx")
    try:
        contents = file.file.read(_MAX_FILE_SIZE + 1)
    except Exception:
        raise HTTPException(400, detail="Помилка читання файлу")
    if len(contents) > _MAX_FILE_SIZE:
        raise HTTPException(422, detail="Файл занадто великий (макс. 50 MB)")

    tmp = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
    try:
        tmp.write(contents)
        tmp.close()

        parsed = parse_prom_pricing(tmp.name, mode)
        if parsed.errors:
            return {"ok": False, "errors": parsed.errors,
                    "detail": parsed.errors[0]}
        if not parsed.rows:
            return {
                "ok": False,
                "detail": "Файл не містить жодного коректного правила",
                "total_rows": parsed.total_rows,
                "invalid_rows": len(parsed.invalid),
                "duplicates": parsed.duplicates,
            }

        conn, cur = admin_cursor()
        try:
            channel_id = _get_prom_channel_id(cur)
            import_id = persist_pricing_import(
                cur, parsed, file.filename or "unknown.xlsx", user.get("id"))
            _set_commission_mode(cur, channel_id, mode)
            conn.commit()
        finally:
            conn.close()

        return {
            "ok": True,
            "import_id": import_id,
            "commission_mode": mode,
            "commission_mode_label": mode_label(mode),
            "total_rows": parsed.total_rows,
            "categories_found": len(parsed.unique_categories),
            "rules_imported": len(parsed.rows),
            "invalid_rows": len(parsed.invalid),
            "duplicates": parsed.duplicates,
            "sample_errors": [r.errors for r in parsed.invalid[:5]],
        }
    finally:
        try:
            os.unlink(tmp.name)
        except Exception:
            pass


@router.get("/pricing/prom/rules")
def list_pricing_rules(
        q: Optional[str] = Query(None),
        page: int = Query(1, ge=1),
        per_page: int = Query(25, ge=1, le=200),
        user=Depends(require_admin),
):
    """Stored Prom.ua commission rules of the ACTIVE import (preview table)."""
    conn, cur = admin_cursor()
    try:
        active = _get_active_import(cur)
        if not active:
            return {"items": [], "total": 0, "page": page, "per_page": per_page,
                    "import_id": None}

        import_id = active["id"]
        filters = ["r.import_id = %s"]
        params: list = [import_id]

        if q:
            filters.append(
                "(r.category_name ILIKE %s OR r.external_category_id ILIKE %s)")
            params.extend([f"%{q}%", f"%{q}%"])

        where = " AND ".join(filters)
        cur.execute(f"SELECT count(*) AS c FROM prom_category_pricing_rules r WHERE {where}", params)
        total = cur.fetchone()["c"]
        cur.execute(f"""
            SELECT r.id, r.external_category_id, r.category_name,
                   r.commission_percent, r.created_at
            FROM prom_category_pricing_rules r
            WHERE {where}
            ORDER BY r.category_name
            LIMIT %s OFFSET %s
        """, params + [per_page, (page - 1) * per_page])
        return {
            "items": [dict(r) for r in cur.fetchall()],
            "total": total,
            "page": page,
            "per_page": per_page,
            "import_id": import_id,
            "filename": active["original_filename"],
            "created_at": active["created_at"].isoformat() if active["created_at"] else None,
        }
    finally:
        conn.close()
