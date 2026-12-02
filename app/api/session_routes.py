"""Frontend session and UI-access helpers.

These endpoints let Streamlit render identity/permission state without importing
the backend security modules directly. Protected clinical actions still use their
own resource endpoints; this surface is only for presentation gating and
backend-authoritative audit of tab/page access.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from app.api.auth_dependencies import get_auth_context, requires
from app.api.intake_routes import case_entry_available
from app.security import authz
from app.security.access_audit import record_access
from app.security.identity import (
    ALL_ROLES,
    AuthContext,
    ROLE_ED_DOCTOR,
    ROLE_TRIAGE_NURSE,
    azure_supervisor_demo_mode,
    demo_role_switcher_allowed,
    local_credentialed_research_mode,
)
from app.storage.supporting_files import supporting_file_handoff_available

router = APIRouter()


def _ctx_payload(ctx: AuthContext) -> Dict[str, Any]:
    return {
        "authenticated": bool(ctx.authenticated),
        "user_id": ctx.user_id,
        "display_name": ctx.display_name,
        "roles": list(ctx.roles or []),
        "display_roles": authz.display_roles_for(ctx),
        "source": ctx.source,
        "is_demo_identity": bool(ctx.is_demo_stub),
        "permissions": sorted(authz.permissions_for(ctx)),
        "visible_tabs": authz.visible_tabs_for(ctx),
        "role_display_names": {
            role: authz.role_display_name(role)
            for role in sorted(ALL_ROLES)
        },
    }


@router.get("/auth/session")
def auth_session(ctx: AuthContext = Depends(get_auth_context), request: Request = None,
                 response: Response = None) -> Dict[str, Any]:
    """Return the backend-resolved session/permission view for the frontend."""
    import os

    if response is not None:
        response.headers["Cache-Control"] = "no-store"
    patient = os.environ.get("PATIENT_DATA_MODE", "").lower() == "true"
    auth_provider = os.environ.get("AUTH_PROVIDER", "demo").lower()
    local_research = local_credentialed_research_mode()
    azure_demo = azure_supervisor_demo_mode()
    demo_role_switcher_available = demo_role_switcher_allowed()
    if demo_role_switcher_available and azure_demo:
        demo_role_switcher_label = (
            "Local role selector - identity not verified"
        )
    elif demo_role_switcher_available:
        demo_role_switcher_label = "Local role selector - identity not verified"
    elif local_research:
        demo_role_switcher_label = "Role selector disabled - local credentialed research"
    else:
        demo_role_switcher_label = "Local role selector disabled"
    if patient:
        demo_role_switcher_reason = "disabled in PATIENT_DATA_MODE"
    elif local_research:
        demo_role_switcher_reason = (
            "Role switching disabled in local credentialed research mode. "
            "To change role, set LOCAL_RESEARCH_ROLE and restart the backend."
        )
    elif os.environ.get("TRUSTED_AUTH_PROXY", "").lower() == "true":
        demo_role_switcher_reason = "disabled behind trusted authentication proxy"
    elif demo_role_switcher_available:
        demo_role_switcher_reason = "enabled for the local role-selection profile only"
    else:
        demo_role_switcher_reason = "disabled by configuration"
    client_host = request.client.host if request and request.client else None
    return {
        **_ctx_payload(ctx),
        "all_roles": sorted(ALL_ROLES),
        "all_role_options": [
            {"role": role, "label": "ED Consultants" if role == ROLE_ED_DOCTOR else authz.role_display_name(role)}
            for role in (ROLE_TRIAGE_NURSE, *sorted(ALL_ROLES - {ROLE_TRIAGE_NURSE}))
        ],
        "demo_role_switcher_available": demo_role_switcher_available,
        "demo_role_switcher_label": demo_role_switcher_label,
        "demo_role_switcher_reason": demo_role_switcher_reason,
        "local_role_change_instruction": (
            "Set LOCAL_RESEARCH_ROLE to triage_nurse, ed_doctor, security_admin, or "
            "governance_auditor, then restart the backend."
            if local_research
            else ""
        ),
        "azure_supervisor_demo_mode": azure_demo,
        "real_authentication": not bool(ctx.is_demo_stub),
        "supporting_file_handoff_available": supporting_file_handoff_available(ctx, client_host),
        "can_register_case": case_entry_available(ctx, request),
        "logout_url": "/.auth/logout?post_logout_redirect_uri=%2F" if (
            ctx.authenticated and ctx.source == "azure_trusted_header" and not ctx.is_demo_stub) else None,
        "current_mode": (
            "patient_data"
            if patient
            else "local_credentialed_research"
            if local_research
            else "azure_role_switcher_demo"
            if azure_demo
            else "public_demo"
        ),
    }


@router.get("/auth/triage-link")
def tenant_gated_triage_link(
    request: Request,
    ctx: AuthContext = Depends(
        requires(authz.PERM_VIEW_WORKFLOW_QUEUE, "tenant_triage_link")
    ),
) -> Dict[str, Any]:
    """Tenant/auth-aware entry point for the triage UI.

    Azure App Service Authentication should enforce Microsoft Entra sign-in
    before this request reaches FastAPI. The backend still performs its own RBAC
    check, audits the request, and returns the canonical UI/API endpoints without
    exposing secrets or raw patient identifiers.
    """
    import os

    base_url = str(request.base_url).rstrip("/")
    trusted_proxy = os.environ.get("TRUSTED_AUTH_PROXY", "").lower() == "true"
    auth_required = (
        os.environ.get("AUTH_REQUIRED", "").lower() == "true"
        or os.environ.get("PATIENT_DATA_MODE", "").lower() == "true"
    )
    tenant_locked = trusted_proxy and auth_required and not bool(ctx.is_demo_stub)
    return {
        "status": "ok",
        "triage_url": f"{base_url}/triage",
        "triage_queue_endpoint": f"{base_url}/workflow/queue",
        "session_endpoint": f"{base_url}/auth/session",
        "authenticated": bool(ctx.authenticated),
        "tenant_locked": tenant_locked,
        "trusted_auth_proxy": trusted_proxy,
        "auth_required": auth_required,
        "auth_source": ctx.source,
        "is_demo_identity": bool(ctx.is_demo_stub),
        "user_id": ctx.user_id,
        "display_name": ctx.display_name,
        "roles": list(ctx.roles or []),
        "display_roles": authz.display_roles_for(ctx),
        "required_permission": authz.PERM_VIEW_WORKFLOW_QUEUE,
        "access_model": (
            "Microsoft Entra / App Service Authentication"
            if tenant_locked
            else "demo_or_unlocked_profile"
        ),
    }


@router.get("/triage", include_in_schema=False)
def tenant_gated_triage_entry(
    ctx: AuthContext = Depends(
        requires(authz.PERM_VIEW_WORKFLOW_QUEUE, "tenant_triage_entry")
    ),
) -> RedirectResponse:
    """Canonical human-facing entry point for the triage application."""
    del ctx
    return RedirectResponse(
        url="/",
        status_code=303,
        headers={"Cache-Control": "no-store"},
    )

class UiAccessCheck(BaseModel):
    permission: Optional[str] = None
    action: str = Field(max_length=128)
    page: str = Field(max_length=128)
    detail: str = Field(default="", max_length=512)


@router.post("/auth/ui-access")
def ui_access_check(
    body: UiAccessCheck,
    ctx: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    """Check and audit a frontend page/tab access decision on the backend."""
    if body.permission:
        allowed = bool(ctx.authenticated and authz.has_permission(ctx, body.permission))
        detail = body.detail or ("ui_permission_allowed" if allowed else "ui_permission_denied")
    else:
        allowed = bool(ctx.authenticated)
        detail = body.detail or ("ui_access_allowed" if allowed else "ui_access_denied")
    record_access(
        action=body.action,
        decision="ALLOWED" if allowed else "DENIED",
        ctx=ctx,
        page=body.page,
        permission=body.permission,
        detail=detail,
    )
    return {
        "allowed": allowed,
        "permission": body.permission,
        "action": body.action,
        "page": body.page,
        **_ctx_payload(ctx),
    }
