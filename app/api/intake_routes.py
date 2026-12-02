"""Case registration and the pinned model's input choices."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import logging
import sqlite3
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictFloat, StrictInt, model_validator

from app.agents.ml_prediction_agent import load_uhl_serving_bundle
from app.api.auth_dependencies import get_auth_context, requires
from app.api.safe_dto import safe_clinical_case_view
from app.config import settings
from app.security.access_audit import record_access
from app.security.authz import PERM_RECORD_MTS_CHECKLIST, PERM_VIEW_CLINICAL_CONTENT, has_permission
from app.security.identity import (
    AuthContext, AzureTrustedHeaderProvider, ROLE_SECURITY_ADMIN, ROLE_TRIAGE_NURSE,
    credentialed_mimic_active_or_requested,
)
from app.security.redaction import pseudonymous_case_uid
from app.storage.entered_cases import IntakeConflict, entered_case_storage_available, register_case
from app.storage.supporting_files import supporting_file_handoff_available
from ml_training.uhl_synthetic.serving import (
    UHL_PRESENTING_COMPLAINTS, resolve_uhl_presenting_complaint, uhl_complaint_input,
)

router = APIRouter()
logger = logging.getLogger(__name__)


class CaseIntakeBody(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)

    submission_id: UUID
    chiefcomplaint: str = Field(min_length=1, max_length=240)
    model_complaint_category: str | None = Field(default=None, max_length=90)
    arrival_time: AwareDatetime | None = None
    age: StrictInt = Field(ge=0, le=130)
    gender: Literal["M", "F", "N/A"] | None = None
    heartrate: StrictFloat | None = Field(default=None, ge=10, le=350)
    resprate: StrictFloat | None = Field(default=None, ge=2, le=120)
    o2sat: StrictFloat | None = Field(default=None, ge=20, le=100)
    sbp: StrictFloat | None = Field(default=None, ge=20, le=400)
    dbp: StrictFloat | None = Field(default=None, ge=10, le=300)
    temperature: StrictFloat | None = Field(default=None, ge=10, le=46.1)
    pain: StrictFloat | None = Field(default=None, ge=0, le=10)

    @model_validator(mode="after")
    def validate_measurements(self):
        if self.sbp is not None and self.dbp is not None and self.dbp > self.sbp:
            raise ValueError("Diastolic blood pressure must be at or below systolic blood pressure.")
        if self.arrival_time and self.arrival_time > datetime.now(timezone.utc):
            raise ValueError("Arrival time must be in the past or now.")
        if self.model_complaint_category:
            self.model_complaint_category = resolve_uhl_presenting_complaint(self.model_complaint_category)
            uhl_complaint_input(self.chiefcomplaint, self.model_complaint_category)
        return self


def _case_entry_context(ctx: AuthContext, request: Request | None) -> AuthContext | None:
    if (not ctx.authenticated or not entered_case_storage_available()
            or credentialed_mimic_active_or_requested()
            or not has_permission(ctx, PERM_RECORD_MTS_CHECKLIST)):
        return None

    role = next((role for role in (ROLE_TRIAGE_NURSE, ROLE_SECURITY_ADMIN) if role in ctx.roles), None)
    if role is None or (role == ROLE_SECURITY_ADMIN and not ctx.is_demo_stub):
        return None
    client_host = request.client.host if request and request.client else None
    if supporting_file_handoff_available(ctx, client_host):
        return replace(ctx, roles=[role])

    # Keep the existing preview workspace selection, but validate a separate,
    # platform-authenticated subject for this write. A role selection is never
    # evidence of the user's identity or an assignment to a hospital role.
    if (not ctx.is_demo_stub or request is None or not settings.uses_demo_cohort
            or request.headers.get("x-demo-role") != role):
        return None
    principal = AzureTrustedHeaderProvider().get_context(dict(request.headers), hosted_preview=True)
    if not principal.authenticated:
        return None
    return AuthContext(authenticated=True, user_id=principal.user_id, roles=[role], source="azure_preview_entra")


def case_entry_available(ctx: AuthContext, request: Request | None) -> bool:
    return _case_entry_context(ctx, request) is not None


@router.get("/case-intake/options")
def intake_options(request: Request, response: Response,
                   ctx: AuthContext = Depends(requires(PERM_VIEW_CLINICAL_CONTENT, "view_intake_options"))):
    response.headers["Cache-Control"] = "no-store"
    try:
        bundle = load_uhl_serving_bundle()
        fitted = set(bundle["seen_presenting_complaints"])
        categories = [category for category in UHL_PRESENTING_COMPLAINTS if category in fitted]
        age_support = {key: bundle["fitted_age_support"][key] for key in ("minimum", "maximum")}
    except Exception as exc:
        logger.warning("Intake model options unavailable (%s)", type(exc).__name__)
        categories, age_support = [], None
    can_register = case_entry_available(ctx, request)
    return {"complaint_categories": categories, "fitted_age_support": age_support,
            "can_register": can_register, "intake_scope": "preview" if can_register else None}


def _require_case_entry(request: Request, ctx: AuthContext = Depends(get_auth_context)) -> AuthContext:
    actor_context = _case_entry_context(ctx, request)
    if actor_context is None:
        record_access("create_case", "DENIED", ctx, page=request.url.path, detail="intake_unavailable")
        if not ctx.authenticated:
            raise HTTPException(401, "Authentication required.", headers={"WWW-Authenticate": "Bearer"})
        raise HTTPException(403, "Case entry is unavailable in this session.")
    if actor_context.source == "azure_preview_entra":
        actor_context = replace(actor_context, user_id=pseudonymous_case_uid("edtriage-preview-actor", actor_context.user_id))
    record_access("create_case", "ALLOWED", actor_context, page=request.url.path, detail="preview_intake")
    return actor_context


@router.post("/case-intake/cases", status_code=201)
def create_case(body: CaseIntakeBody, response: Response, actor_context: AuthContext = Depends(_require_case_entry)):
    inputs = body.model_dump(mode="json", exclude={"submission_id"}, exclude_none=True)
    inputs["temperature_unit"] = "C"
    actor = {
        "actor_user_id": actor_context.user_id, "actor_display_name": actor_context.display_name,
        "actor_role": actor_context.roles[0], "actor_identity_verified": not actor_context.is_demo_stub,
        "intake_scope": "preview",
    }
    try:
        case = register_case(str(body.submission_id), inputs, actor)
    except IntakeConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except (OSError, sqlite3.Error) as exc:
        logger.error("Case entry storage unavailable (%s)", type(exc).__name__)
        raise HTTPException(503, "The case could not be saved. Retry with the same details.") from exc
    response.headers["Cache-Control"] = "no-store"
    return safe_clinical_case_view(case["case_uid"], case["source_dataset"], case)
