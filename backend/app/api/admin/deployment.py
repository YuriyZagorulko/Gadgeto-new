"""Admin visibility for deployment gate and protected pipeline status."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.api.admin.deps import require_admin, require_admin_role
from app.deploy.coordination import (
    PHASE_FAILED,
    get_deploy_state,
    is_protected_pipeline_active,
    reset_failed_to_idle,
)
from app.tasks import state

router = APIRouter(tags=["admin-deployment"])


@router.get("/deployment/status")
def deployment_status(user=Depends(require_admin)):
    """Deployment gate + active catalog-sync pipeline (read-only)."""
    deploy = get_deploy_state()
    current = state.get_running_catalog_run()
    pipeline_active = is_protected_pipeline_active()
    allowed = not pipeline_active and (deploy.get("phase") or "idle") == "idle"
    return {
        "deployment": deploy,
        "pipeline_active": pipeline_active,
        "current_run": current,
        "deploy_permitted": allowed,
        "detail": (
            "OK — no protected pipeline; deployment may proceed"
            if allowed
            else "Deployment should wait or use release-gate wait-for-idle"
        ),
    }


@router.post("/deployment/reset-failed-gate")
def deployment_reset_failed_gate(user=Depends(require_admin_role)):
    """Operator recovery when deployment_control.phase = failed."""
    ok, msg = reset_failed_to_idle("admin reset")
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    return {"ok": True, "detail": msg}
