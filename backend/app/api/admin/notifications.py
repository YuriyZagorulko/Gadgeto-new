"""Admin notification settings API."""
from pydantic import BaseModel, Field

from fastapi import APIRouter, Depends, HTTPException

from app.api.admin.deps import require_admin
from app.core.db_connect import admin_cursor
from app.services.notification_settings import (
    EVENT_NEW_ORDER,
    read_notification_settings,
    validate_notification_settings_payload,
    write_notification_settings,
)

router = APIRouter()


class NewOrderEventSettings(BaseModel):
    enabled: bool = False


class NotificationEvents(BaseModel):
    new_order: NewOrderEventSettings = Field(default_factory=NewOrderEventSettings)


class NotificationSettingsBody(BaseModel):
    events: NotificationEvents
    recipients: list[str] = Field(default_factory=list)


class NotificationSettingsResponse(BaseModel):
    events: NotificationEvents
    recipients: list[str]


@router.get("/notifications/settings", response_model=NotificationSettingsResponse)
def get_notification_settings(user: dict = Depends(require_admin)):
    conn, cur = admin_cursor()
    try:
        cfg = read_notification_settings(cur)
        return NotificationSettingsResponse(
            events=NotificationEvents(
                new_order=NewOrderEventSettings(
                    enabled=bool(
                        cfg.get("events", {}).get(EVENT_NEW_ORDER, {}).get("enabled")
                    ),
                ),
            ),
            recipients=list(cfg.get("recipients") or []),
        )
    finally:
        conn.close()


@router.put("/notifications/settings", response_model=NotificationSettingsResponse)
def update_notification_settings(
    body: NotificationSettingsBody,
    user: dict = Depends(require_admin),
):
    try:
        validated = validate_notification_settings_payload(body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    conn, cur = admin_cursor()
    try:
        saved = write_notification_settings(cur, validated)
        return NotificationSettingsResponse(
            events=NotificationEvents(
                new_order=NewOrderEventSettings(
                    enabled=bool(
                        saved.get("events", {}).get(EVENT_NEW_ORDER, {}).get("enabled")
                    ),
                ),
            ),
            recipients=list(saved.get("recipients") or []),
        )
    finally:
        conn.close()
