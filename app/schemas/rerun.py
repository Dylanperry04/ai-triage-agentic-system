"""
Audit record for a live edit-rerun-reassign action: the SAME case is re-run with
edited triage-time vitals, and the previous vs new assignment is recorded along
with which vitals changed and the reason for any escalation/de-escalation.

This models the "same patient ID, changed vitals, new assignment" workflow as a
single explicit, audited action. Research/demo only; not clinical triage.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class VitalChange(BaseModel):
    field: str
    previous: Optional[float] = None
    new: Optional[float] = None
    unit: Optional[str] = None
    previous_source_value: Optional[float] = None
    previous_source_unit: Optional[str] = None
    new_source_value: Optional[float] = None
    new_source_unit: Optional[str] = None


class ScanUploadMetadata(BaseModel):
    """Safe metadata for an optional supporting file.

    The binary file is not stored in the audit log and is not sent to an LLM or
    multimodal model by this schema. Historical storage_ref values pointed
    to a local guarded upload path outside the audit record.
    """

    upload_id: Optional[str] = None
    filename: Optional[str] = None
    content_type: Optional[str] = None
    size_bytes: Optional[int] = None
    sha256: Optional[str] = None
    storage_ref: Optional[str] = None
    analysis_status: str = "metadata_recorded_pending_multimodal_analysis"
    bytes_stored: bool = False


class WorkflowRerunRecord(BaseModel):
    """One edit-rerun-reassign event for a single case_uid."""
    model_config = {"protected_namespaces": ()}

    rerun_id: str
    timestamp_utc: str
    case_uid: str
    workflow_run_id: Optional[str] = None
    source_dataset: Optional[str] = None
    stay_id: Optional[int] = None

    # Previous vs new assignment.
    previous_final_acuity: Optional[int] = None
    new_final_acuity: Optional[int] = None
    previous_category: Optional[str] = None
    new_category: Optional[str] = None
    previous_priority: Optional[int] = None
    new_priority: Optional[int] = None

    # What changed and why.
    changed_vitals: List[VitalChange] = Field(default_factory=list)
    changed_fields: List[str] = Field(default_factory=list)
    previous_chiefcomplaint: Optional[str] = None
    new_chiefcomplaint: Optional[str] = None
    previous_model_complaint_category: Optional[str] = None
    new_model_complaint_category: Optional[str] = None
    updated_context: Optional[str] = None
    information_responses: List[Dict[str, Any]] = Field(default_factory=list)
    scan_uploads: List[ScanUploadMetadata] = Field(default_factory=list)
    movement: Optional[str] = None  # ESCALATION | DE_ESCALATION | NO_CHANGE
    override_applied_new: bool = False
    override_tier_new: Optional[str] = None
    reason: str = ""

    # Actor attribution for the ED Nurse observation/update event.
    performed_by_user_id: Optional[str] = None
    performed_by_display_name: Optional[str] = None
    performed_by_role: Optional[str] = None
    performed_by_identity_verified: bool = False
    auth_source: Optional[str] = None

    requires_clinician_review: bool = True
    app_version: Optional[str] = None
    package_checkpoint: Optional[str] = None

    def model_post_init(self, __context) -> None:
        if self.app_version is None or self.package_checkpoint is None:
            from app.version import APP_VERSION, PACKAGE_CHECKPOINT
            if self.app_version is None:
                object.__setattr__(self, "app_version", APP_VERSION)
            if self.package_checkpoint is None:
                object.__setattr__(self, "package_checkpoint", PACKAGE_CHECKPOINT)


def compute_movement(prev_acuity: Optional[int], new_acuity: Optional[int]) -> Optional[str]:
    """Smaller acuity number = more urgent => escalation."""
    if prev_acuity is None or new_acuity is None:
        return None
    if new_acuity < prev_acuity:
        return "ESCALATION"
    if new_acuity > prev_acuity:
        return "DE_ESCALATION"
    return "NO_CHANGE"
