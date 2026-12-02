"""Case registration and the pinned model's input choices."""
from __future__ import annotations

from datetime import datetime, timezone
import logging
import sqlite3
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictFloat, StrictInt, model_validator

from app.agents.ml_prediction_agent import load_uhl_serving_bundle
from app.api.auth_dependencies import requires
from app.api.safe_dto import safe_clinical_case_view
from app.security.authz import PERM_RECORD_MTS_CHECKLIST, PERM_VIEW_CLINICAL_CONTENT
from app.security.identity import AuthContext, ROLE_TRIAGE_NURSE
from app.storage.entered_cases import IntakeConflict, register_case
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


def case_entry_available(ctx: AuthContext, request: Request) -> bool:
    return ROLE_TRIAGE_NURSE in ctx.roles and supporting_file_handoff_available(
        ctx, request.client.host if request.client else None,
    )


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
    return {"complaint_categories": categories, "fitted_age_support": age_support,
            "can_register": case_entry_available(ctx, request)}


@router.post("/case-intake/cases", status_code=201)
def create_case(body: CaseIntakeBody, request: Request, response: Response,
                ctx: AuthContext = Depends(requires(PERM_RECORD_MTS_CHECKLIST, "create_case"))):
    if not case_entry_available(ctx, request):
        raise HTTPException(403, "Case entry requires an authorised Triage Nurse workspace.")
    inputs = body.model_dump(mode="json", exclude={"submission_id"}, exclude_none=True)
    inputs["temperature_unit"] = "C"
    actor = {"actor_user_id": ctx.user_id, "actor_display_name": ctx.display_name,
             "actor_role": ROLE_TRIAGE_NURSE, "actor_identity_verified": not ctx.is_demo_stub}
    try:
        case = register_case(str(body.submission_id), inputs, actor)
    except IntakeConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except (OSError, sqlite3.Error) as exc:
        logger.error("Case entry storage unavailable (%s)", type(exc).__name__)
        raise HTTPException(503, "The case could not be saved. Retry with the same details.") from exc
    response.headers["Cache-Control"] = "no-store"
    return safe_clinical_case_view(case["case_uid"], case["source_dataset"], case)
