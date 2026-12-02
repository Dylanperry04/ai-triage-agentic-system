"""
Canonical case_uid-keyed API (the final external surface).

All external identifiers are the PSEUDONYMOUS case_uid. Raw stay_id never appears
in a path or a response. Every protected route enforces requires(permission),
returns 401 unauthenticated / 403 unauthorised, audits the decision, and fails
closed in patient-data mode (via the auth dependency + the resolver + guarded
writes).

Routes:
  GET  /cases                          (list, RBAC: view_case)
  GET  /cases/{case_uid}               (one case, RBAC: view_case)
  POST /cases/{case_uid}/assessments   (run ML+rules workflow, RBAC: run_assessment)
  POST /cases/{case_uid}/explanations  (LLM explanation, RBAC: ask_chatbot)
  POST /cases/{case_uid}/multiagent-explanations (AutoGen explanation, RBAC: explain_case_acuity)
  POST /cases/{case_uid}/reviews       (clinician review, RBAC: submit_review)
  POST /cases/{case_uid}/followups     (rerun/compare, RBAC: run_assessment)
  POST /cases/{case_uid}/followups/explanations (LLM explanation of reassessment)
  POST /cases/{case_uid}/followups/multiagent-explanations (explain reassessment)
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import uuid
from functools import wraps
from datetime import datetime, timezone
from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator, model_validator
from starlette.concurrency import run_in_threadpool

from app.api.auth_dependencies import requires, get_auth_context
from app.api import case_resolver
from app.security import authz
from app.security.identity import AuthContext, ROLE_ED_DOCTOR, ROLE_TRIAGE_NURSE, clinical_attribution_role
from app.notifications.models import OBSERVATION_TARGET_ROLE, current_notification_target
from app.schemas.internal import EDTriageCase
from app.agents.orchestrator import run_workflow
from app.security.tool_audit import observe_async_tool, observe_tool, tool_execution
from app.storage.supporting_files import (
    MAX_BYTES as MAX_SUPPORTING_BYTES,
    InvalidSupportingFile, attached_supporting_file_ids, public_supporting_file,
    store_supporting_file, stored_supporting_file, supporting_file_handoff_available,
)

router = APIRouter()
_notification_logger = logging.getLogger("alter.notifications.workflow")
_case_transition_locks_guard = threading.Lock()
_case_transition_locks: Dict[str, threading.RLock] = {}


def _case_transition_lock(case_uid: str) -> threading.RLock:
    key = str(case_uid or "")
    with _case_transition_locks_guard:
        return _case_transition_locks.setdefault(key, threading.RLock())


def _serialized_case_transition(function):
    """Serialize one case's read-check-write transition in the demo process.

    The supported Azure demo profile is one instance/one Uvicorn worker. This
    makes the entire stale-run validation plus append sequence atomic in that
    profile; the append-only JSONL file lock alone only protected individual
    lines and allowed contradictory simultaneous decisions.
    """
    @wraps(function)
    def wrapped(case_uid: str, *args, **kwargs):
        from app.storage.demo_reset_coordination import demo_state_guard

        with demo_state_guard(), _case_transition_lock(case_uid):
            return function(case_uid, *args, **kwargs)
    return wrapped


def _sensitive_audit_mode() -> bool:
    import os
    return (
        os.environ.get("PATIENT_DATA_MODE", "").lower() == "true"
        or os.environ.get("LOCAL_CREDENTIALED_RESEARCH", "").lower() == "true"
    )


def _patient_data_mode() -> bool:
    import os
    return os.environ.get("PATIENT_DATA_MODE", "").lower() == "true"


def _resolve_or_404(case_uid: str) -> case_resolver.ResolvedCase:
    rc = case_resolver.resolve(case_uid)
    if rc is None:
        raise HTTPException(status_code=404, detail=f"case_uid not found: {case_uid}")
    return rc


def _case_state_path():
    from app.config import settings
    return settings.processed_dir / "case_workflow_state.jsonl"


def _latest_workflow_state(case_uid: str) -> Dict[str, Any]:
    from app.storage.jsonl_io import EvidenceIntegrityError

    try:
        from app.storage.case_state_repository import latest_case_state
        return latest_case_state(_case_state_path(), case_uid)
    except EvidenceIntegrityError:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="Workflow state could not be read from the configured state store.",
        ) from exc


def _append_workflow_state(state: Dict[str, Any]) -> Dict[str, Any]:
    from app.storage.case_state_repository import append_case_state
    append_case_state(_case_state_path(), state)
    # The clinical transition is committed first. Notification persistence is a
    # separate reliability boundary: it is idempotent and the reconciler can
    # safely replay it after any transient failure. A notification outage must
    # never roll back or conceal a clinical workflow action.
    try:
        from app.notifications.service import sync_workflow_state

        case_uid = str(state.get("case_uid") or "").strip()
        resolved = case_resolver.resolve(case_uid) if case_uid else None
        sync_workflow_state(state, case=(resolved.case if resolved else None))
    except Exception as exc:
        # Deliberately excludes case identifiers, phone numbers, and message
        # content. Health endpoints and the outbox retry surface the degradation.
        _notification_logger.error(
            "durable notification reconciliation failed error=%s",
            exc.__class__.__name__,
        )
    return state


def _timestamp_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_utc_dt(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _primary_role(ctx: AuthContext, permission: str | None = None) -> Optional[str]:
    return clinical_attribution_role(ctx, permission)


def _actor_identity(ctx: AuthContext) -> Dict[str, Any]:
    """Who performed this action, for per-person attribution.

    The authenticated principal already carries a stable user_id (real SSO
    principal, or ``demo-<slug>`` for a demo persona) — it was simply never
    written onto the decision, so analytics could only ever attribute work to a
    ROLE. Recording it here makes the "who did this" drill-down answerable.

    Honesty about provenance matters more than the attribution itself:
    ``actor_identity_source`` records whether the identity came from real auth
    or from the demo role-switcher, and ``actor_identity_verified`` is False for
    the demo path because the role there is asserted by a client-supplied
    X-Demo-Role header, not proven. A UI must not present an unverified actor
    as if it were an authenticated one.
    """
    user_id = str(getattr(ctx, "user_id", "") or "").strip()
    display = str(getattr(ctx, "display_name", "") or "").strip()
    source = str(getattr(ctx, "source", "") or "").strip() or "unknown"
    verified = bool(getattr(ctx, "authenticated", False)) and not bool(
        getattr(ctx, "is_demo_stub", False)
    )
    out: Dict[str, Any] = {}
    if user_id:
        out["actor_user_id"] = user_id[:128]
        out["actor_display_name"] = (display or user_id)[:128]
        out["actor_identity_source"] = source[:64]
        out["actor_identity_verified"] = verified
    return out


_ESCALATION_REQUEST_STATUSES = {"ESCALATION_REQUIRED", "OVERRIDE_REQUIRED"}
_ESCALATION_CONFIRM_STATUSES = {"ESCALATION_CONFIRMED"}
_ESCALATION_CLOSE_STATUSES = {
    "ESCALATION_REJECTED",
    "ESCALATION_CLOSED",
    "ESCALATION_RESOLVED",
}
_CASE_CLOSE_STATUSES = {"DISCHARGED", "CASE_CLOSED"}
_ACTIVE_ESCALATION_STATES = {"requested", "confirmed"}
_REQUESTED_ESCALATION_STATES = {"requested", "pending"}
_TERMINAL_ESCALATION_STATES = {"rejected", "closed", "resolved"}
_OVERDUE_VITALS_MINUTES = 210
_ESCALATION_RESOLUTION_ROLES = {"ed_doctor", "security_admin"}
_CASE_CLOSE_ROLES = {"ed_doctor", "security_admin"}
_ESCALATION_TARGET_ROLES = {"ed_doctor"}


def _is_case_closed(state: Dict[str, Any]) -> bool:
    status = str(state.get("case_status") or state.get("review_status") or "").lower()
    return status in {"discharged", "closed", "case_closed"} or bool(state.get("discharged_at"))


def _active_escalation_exists(state: Dict[str, Any]) -> bool:
    if not state:
        return False
    if _is_case_closed(state):
        return False
    esc_state = str(state.get("escalation_state") or "").lower()
    esc_status = str(state.get("escalation_status") or "").lower()
    return esc_state in _ACTIVE_ESCALATION_STATES or esc_status in _ACTIVE_ESCALATION_STATES


def _requested_escalation_exists(state: Dict[str, Any]) -> bool:
    if not state or _is_case_closed(state):
        return False
    esc_state = str(state.get("escalation_state") or "").lower()
    esc_status = str(state.get("escalation_status") or "").lower()
    return esc_state in _REQUESTED_ESCALATION_STATES or esc_status in _REQUESTED_ESCALATION_STATES


def _escalation_terminal_state(state: Dict[str, Any]) -> bool:
    esc_state = str(state.get("escalation_state") or "").lower()
    esc_status = str(state.get("escalation_status") or "").lower()
    return esc_state in _TERMINAL_ESCALATION_STATES or esc_status in _TERMINAL_ESCALATION_STATES


def _escalation_confirmed_state(state: Dict[str, Any]) -> bool:
    esc_state = str(state.get("escalation_state") or "").lower()
    esc_status = str(state.get("escalation_status") or "").lower()
    return esc_state == "confirmed" or esc_status == "confirmed"


def _ctx_role_set(ctx: AuthContext) -> set[str]:
    return {str(role) for role in (getattr(ctx, "roles", []) or [])}


def _require_action_permission(
    ctx: AuthContext,
    permission: str,
    action: str,
    *,
    case_uid: str | None = None,
) -> None:
    """Dynamically authorise body-dependent clinical actions and audit them."""
    from app.security.guard import check_and_audit
    allowed = check_and_audit(
        ctx, permission, action, page="/cases/{case_uid}/clinical-action",
        case_uid=case_uid,
    )
    if not allowed:
        raise HTTPException(
            status_code=403,
            detail=f"Role(s) {getattr(ctx, 'roles', None) or 'none'} lack permission '{permission}'.",
        )


_REVIEW_STATUS_PERMISSION = {
    "ACCEPTED_AS_PRESENTED": authz.PERM_ACCEPT_ACUITY,
    "OVERRIDDEN": authz.PERM_OVERRIDE_ACUITY,
    "REQUEST_MORE_INFORMATION": authz.PERM_REQUEST_INFORMATION,
    "UNCERTAIN": authz.PERM_REQUEST_INFORMATION,
    "ESCALATION_REQUIRED": authz.PERM_ESCALATE_CASE,
    "OVERRIDE_REQUIRED": authz.PERM_ESCALATE_CASE,
    "ESCALATION_CONFIRMED": authz.PERM_REVIEW_ESCALATION,
    "ESCALATION_REJECTED": authz.PERM_RESOLVE_ESCALATION,
    "ESCALATION_CLOSED": authz.PERM_RESOLVE_ESCALATION,
    "ESCALATION_RESOLVED": authz.PERM_RESOLVE_ESCALATION,
    "DISCHARGED": authz.PERM_CLOSE_CASE,
    "CASE_CLOSED": authz.PERM_CLOSE_CASE,
}


def _require_review_action_authorised(
    status: str,
    ctx: AuthContext,
    previous_state: Dict[str, Any],
    *,
    case_uid: str,
) -> None:
    permission = _REVIEW_STATUS_PERMISSION.get(status)
    if permission is None:
        raise HTTPException(
            status_code=422,
            detail=f"Review status '{status}' is not a supported clinical workflow action.",
        )
    _require_action_permission(ctx, permission, status.lower(), case_uid=case_uid)
    roles = _ctx_role_set(ctx)
    if not authz.is_demo_admin(ctx):
        roles.discard(authz.ROLE_SECURITY_ADMIN)
    if status in (_ESCALATION_CONFIRM_STATUSES | _ESCALATION_CLOSE_STATUSES):
        if roles.isdisjoint(_ESCALATION_RESOLUTION_ROLES):
            raise HTTPException(
                status_code=403,
                detail=(
                    "Escalation confirmation/resolution requires an ED doctor role."
                ),
            )
    if status in _CASE_CLOSE_STATUSES:
        if roles.isdisjoint(_CASE_CLOSE_ROLES):
            raise HTTPException(
                status_code=403,
                detail="Discharge/close-case requires an ED doctor role.",
            )
    if status in {"ACCEPTED_AS_PRESENTED", "OVERRIDDEN"}:
        active = _active_escalation_exists(previous_state)
        if "triage_nurse" in roles and active and "security_admin" not in roles:
            raise HTTPException(
                status_code=403,
                detail="An active escalation requires the ED Consultant's final acuity decision.",
            )
        if "ed_doctor" in roles and not active and "security_admin" not in roles:
            raise HTTPException(
                status_code=409,
                detail="ED Consultant final acuity actions require an active escalation.",
            )


def _state_revision(state: Dict[str, Any]) -> int:
    try:
        return int(state.get("state_revision") or 0)
    except (TypeError, ValueError):
        return 0


def _merge_workflow_state(
    previous: Dict[str, Any],
    update: Dict[str, Any],
) -> Dict[str, Any]:
    """Merge workflow updates without accidentally clearing active state.

    Workflow state is append-only on disk, so every write stores the current
    snapshot. Reassessment should not de-escalate a previously requested
    escalation unless an explicit escalation resolution/closure action was
    submitted by an authorised reviewer.
    """
    merged = dict(previous or {})
    # These are measurements from a single checklist save rather than current
    # case attributes. Carrying them into later events would duplicate them.
    merged.pop("checklist_observation_event", None)
    history = list(merged.get("escalation_history") or [])
    terminal_review = bool(update.pop("_terminal_review_decision", False))
    supersede_acceptance = bool(update.pop("_supersede_prior_acceptance", False))
    reopen_for_reassessment = bool(update.pop("_reopen_for_reassessment", False))
    # A terminal review decision also resolves any active escalation.
    resolve_escalation = bool(update.pop("_resolve_active_escalation", False)) or (
        terminal_review and _active_escalation_exists(merged)
    )
    close_case = bool(update.get("_close_case", False))
    update.pop("_close_case", None)

    if resolve_escalation and _active_escalation_exists(merged):
        history.append({
            "previous_state": merged.get("escalation_state"),
            "previous_status": merged.get("escalation_status"),
            "target_role": merged.get("escalation_target_role"),
            "reason": merged.get("escalation_reason"),
            "requested_at": merged.get("escalation_requested_at")
            or merged.get("escalation_timestamp"),
            "closed_at": update.get("escalation_closed_at")
            or update.get("discharged_at")
            or update.get("updated_at_utc"),
            "closed_by_role": update.get("reviewer_role"),
            "resolution_status": update.get("escalation_status"),
            "resolution_note": update.get("escalation_resolution_note")
            or update.get("escalation_reason"),
        })

    merged.update(update)
    if history:
        merged["escalation_history"] = history

    if resolve_escalation:
        merged["escalation_required"] = False
        merged["escalation_state"] = str(
            update.get("escalation_status") or "closed"
        ).lower()
    elif _active_escalation_exists(previous) and "escalation_state" not in update:
        for key in (
            "escalation_required",
            "escalation_state",
            "escalation_status",
            "escalation_target_role",
            "escalation_timestamp",
            "escalation_requested_at",
            "escalation_reason",
            "escalation_evidence",
        ):
            if key in previous and key not in merged:
                merged[key] = previous[key]
        merged["escalation_required"] = True

    if supersede_acceptance and previous.get("case_level_clinician_acceptance"):
        # A later escalation makes a prior acceptance non-authoritative. Record
        # the supersession explicitly rather than leaving a contradictory
        # "accepted + escalation_requested" pair with no explanation.
        merged["case_level_clinician_acceptance"] = False
        merged["prior_acceptance_superseded_by_escalation"] = True
        merged["prior_acceptance_superseded_at"] = update.get("updated_at_utc")
        merged["prior_acceptance_by_role"] = previous.get("accepted_by_role")

    if terminal_review:
        # Clear a stale "request more information" so an accepted/overridden
        # case does not carry a dangling info request, and make sure the
        # escalation reads as resolved rather than still-requested.
        for stale in ("requested_fields", "pending_requested_fields", "requesting_role", "request_timestamp", "information_request_note"):
            merged.pop(stale, None)
        if _active_escalation_exists(previous):
            merged["escalation_required"] = False
            merged["escalation_state"] = "resolved_by_review"
            merged["escalation_status"] = "resolved"
            merged["escalation_resolved_by_terminal_review"] = True

    if reopen_for_reassessment:
        # A new exact model run has no clinical label yet. Preserve the old
        # decision in the append-only review history, but do not let its current
        # projection make the reassessed case look final or keep it off the
        # Triage Nurse's queue.
        for stale in (
            "assigned_acuity", "final_clinician_acuity", "new_acuity",
            "assigned_acuity_source", "assigned_acuity_set_at",
        ):
            merged.pop(stale, None)
        if previous.get("case_level_clinician_acceptance"):
            merged["case_level_clinician_acceptance"] = False
        merged["prior_decision_superseded_by_reassessment"] = True
        merged["prior_decision_case_status"] = previous.get("case_status")
        merged["prior_decision_superseded_at"] = update.get("updated_at_utc")

    if close_case:
        # Preserve the disposition chosen by the state builder: CASE_CLOSED
        # (admitted) and DISCHARGED are both terminal but must stay distinct.
        closed_status = str(update.get("case_status") or "discharged")
        merged.update({
            "case_status": closed_status,
            "review_status": str(update.get("review_status") or closed_status),
            "escalation_required": False,
            "escalation_state": "closed",
            "escalation_status": "closed",
            "overdue_vitals_alert_active": False,
            "notifications_suppressed": True,
        })
        merged.pop("pending_requested_fields", None)
        merged.pop("request_timestamp", None)
    merged["state_revision"] = _state_revision(previous or {}) + 1
    return merged


def _case_dict_with_workflow_updates(
    case: Dict[str, Any],
    workflow_state: Dict[str, Any] | None,
) -> Dict[str, Any]:
    case_dict = dict(case or {})
    from app.schemas.mts import current_checklist
    checklist = current_checklist(workflow_state)
    if checklist:
        from app.storage.entered_cases import entered_observation_provenance
        case_dict["mts_checklist"] = checklist
        case_dict["mts_checklist_revision"] = workflow_state.get("mts_checklist_revision")
        case_dict["mts_observation_provenance"] = entered_observation_provenance(case, workflow_state)
        case_dict["mts_recording_metadata"] = {"recorded_at": workflow_state.get("mts_checklist_recorded_at"),
                                              "recorded_by": workflow_state.get("mts_checklist_recorded_by")}
    updates = dict((workflow_state or {}).get("latest_triage_updates") or {})
    if not updates:
        return case_dict
    triage = dict(case_dict.get("triage") or {})
    for key in set(_ALLOWED_FOLLOWUP_VITALS) | {"chiefcomplaint", "model_complaint_category", "temperature_unit"}:
        if key in updates and updates[key] != "":
            value = updates[key]
            # EDTriageCase follows the source UHL/MIMIC contract where pain is
            # a string. Observation forms deliberately normalise numeric input,
            # so convert at the schema boundary whenever persisted updates are
            # reapplied for previews, logged assessments, follow-ups or views.
            if key == "pain" and value is not None:
                try:
                    numeric = float(value)
                    value = str(int(numeric)) if numeric.is_integer() else str(numeric)
                except (TypeError, ValueError):
                    value = str(value)
            triage[key] = value
    if "temperature" in updates and "temperature_unit" not in updates:
        # Legacy follow-up measurements use the Fahrenheit API contract.
        triage["temperature_unit"] = "F"
    case_dict["triage"] = triage
    return case_dict


def _last_vitals_reference_dt(
    rc: case_resolver.ResolvedCase,
    workflow_state: Dict[str, Any],
) -> datetime | None:
    edstay = rc.case.get("edstay") or {}
    audit_meta = rc.case.get("audit_metadata") or {}
    candidates = [
        workflow_state.get("last_vitals_updated_at"),
        workflow_state.get("last_vitals_checked_at"),
        edstay.get("last_vitals_updated_at"),
        edstay.get("last_vitals_checked_at"),
        edstay.get("intime"),
        edstay.get("arrival_time_utc"),
        edstay.get("arrival_time"),
        audit_meta.get("submitted_at_utc"),
        audit_meta.get("submitted_at"),
    ]
    parsed = [dt for dt in (_parse_utc_dt(value) for value in candidates) if dt is not None]
    return max(parsed) if parsed else None


def _vitals_reference_changed_since_ack(
    workflow_state: Dict[str, Any],
    clock_dt: datetime,
) -> bool:
    ack_dt = _parse_utc_dt(workflow_state.get("overdue_vitals_acknowledged_at"))
    if ack_dt is None:
        return True
    for key in ("last_vitals_updated_at", "last_vitals_checked_at"):
        dt = _parse_utc_dt(workflow_state.get(key))
        if dt is not None and dt > ack_dt:
            return True
    ack_ref = _parse_utc_dt(
        workflow_state.get("overdue_vitals_acknowledged_reference_at")
        or workflow_state.get("overdue_vitals_reference_at")
    )
    if ack_ref is None:
        return False
    return abs((clock_dt - ack_ref).total_seconds()) > 1.0


def _canonical_escalation_target(value: Optional[str]) -> Optional[str]:
    if value is None or str(value).strip() == "":
        return None
    target = str(value).strip()
    if target not in _ESCALATION_TARGET_ROLES:
        raise HTTPException(
            status_code=422,
            detail=(
                "Invalid escalation_target_role. Use one of: "
                + ", ".join(sorted(_ESCALATION_TARGET_ROLES))
            ),
        )
    return target


def _overdue_vitals_alert_update(
    rc: case_resolver.ResolvedCase,
    previous_state: Dict[str, Any],
    *,
    now_dt: datetime,
    created_by_role: str,
) -> tuple[Dict[str, Any] | None, str, float | None]:
    """Return an overdue-vitals workflow update when the backend clock is due.

    This is shared by the single-case endpoint and the server-side sweeper so
    both paths enforce the same 210-minute rule, acknowledgement guard, duplicate
    guard, and discharged-case suppression.
    """
    if _is_case_closed(previous_state):
        return None, "case_closed", None
    if previous_state.get("overdue_vitals_alert_active"):
        return None, "already_active", None
    clock_dt = _last_vitals_reference_dt(rc, previous_state)
    if clock_dt is None:
        return None, "missing_vitals_clock", None
    elapsed_minutes = (now_dt - clock_dt).total_seconds() / 60.0
    if elapsed_minutes < _OVERDUE_VITALS_MINUTES:
        return None, "not_due", elapsed_minutes
    if not _vitals_reference_changed_since_ack(previous_state, clock_dt):
        return None, "already_acknowledged_for_current_clock", elapsed_minutes
    now = now_dt.isoformat()
    responsible_role = OBSERVATION_TARGET_ROLE
    return {
        "case_uid": rc.case_uid,
        "source_dataset": rc.source_dataset,
        "updated_at_utc": now,
        "last_action": "OVERDUE_VITALS_ALERT_CREATED",
        "review_status": previous_state.get("review_status")
        or "overdue_vitals_alert_created",
        "overdue_vitals_alert_active": True,
        "overdue_vitals_alert_created_at": now,
        "overdue_vitals_alert_created_by_role": created_by_role,
        "overdue_vitals_responsible_role": responsible_role,
        "overdue_vitals_reference_at": clock_dt.isoformat(),
        "overdue_vitals_elapsed_minutes": round(elapsed_minutes, 1),
        "notification_target_role": responsible_role,
    }, "due", elapsed_minutes


def _sweep_overdue_vitals_once_locked(*, limit: int = 50000) -> Dict[str, Any]:
    """Backend-authoritative overdue-vitals sweep for scheduled execution.

    The sweep acts only on cases that already have workflow state. In a governed
    deployment this should run from the API background sweeper or an external
    Azure Timer/worker against the durable workflow-state table.
    """
    from collections import Counter
    from app.storage.case_state_repository import read_latest_case_states

    limit = max(1, min(int(limit or 50000), 50000))
    now_dt = datetime.now(timezone.utc)
    latest = read_latest_case_states(_case_state_path(), limit=limit)

    reasons: Counter[str] = Counter()
    created: list[str] = []
    errors: list[Dict[str, Any]] = []
    for case_uid, previous_state in latest.items():
        try:
            rc = case_resolver.resolve(case_uid)
            if rc is None:
                reasons["case_not_found"] += 1
                continue
            update, reason, _elapsed = _overdue_vitals_alert_update(
                rc,
                previous_state,
                now_dt=now_dt,
                created_by_role="system_overdue_vitals_sweeper",
            )
            reasons[reason] += 1
            if update is None:
                continue
            _append_workflow_state(_merge_workflow_state(previous_state, update))
            created.append(case_uid)
        except Exception as exc:
            errors.append({"case_uid": case_uid, "error": exc.__class__.__name__})
            if _sensitive_audit_mode():
                raise
    return {
        "status": "completed",
        "checked": len(latest),
        "created": len(created),
        "created_case_uids": created[:100],
        "reason_counts": dict(reasons),
        "errors": errors[:20],
        "limit": limit,
    }


def sweep_overdue_vitals_once(*, limit: int = 50000) -> Dict[str, Any]:
    """Run the sweep without racing a demo reset in the supported demo profile."""
    from app.storage.demo_reset_coordination import demo_state_guard

    with demo_state_guard():
        return _sweep_overdue_vitals_once_locked(limit=limit)


def _multiagent_acuity_explanation_disabled() -> bool:
    return os.environ.get("ALTER_DISABLE_MULTIAGENT_EXPLANATION", "").strip().lower() == "true"


def _require_multiagent_acuity_explanation_enabled(ctx: AuthContext) -> None:
    """Gate for the clinician-facing MULTI-AGENT case-acuity explanation.

    This is the explanation surface on the triage-review screen (right column,
    under the ML estimate). It EXPLAINS the deterministic model/rules output for
    the case the clinician is already reviewing and never decides acuity. It is
    a different feature from the ITD free-text system chatbot
    (_require_patient_explanation_route_enabled / PERM_ASK_CHATBOT), so it is
    NOT disabled with that blanket switch.

    It stays disable-able for a deployment that wants no cloud-LLM calls at all
    via ALTER_DISABLE_MULTIAGENT_EXPLANATION=true; otherwise it is callable by
    the clinical roles that hold PERM_EXPLAIN_CASE_ACUITY. When Azure OpenAI is
    not configured the runner itself returns a clean NOT_CONFIGURED result, so
    no extra gate is needed for that case.
    """
    if _multiagent_acuity_explanation_disabled():
        raise HTTPException(
            status_code=403,
            detail=(
                "The multi-agent case-acuity explanation is disabled for this "
                "deployment (ALTER_DISABLE_MULTIAGENT_EXPLANATION). The "
                "deterministic model/rules evidence remains available."
            ),
        )


def _require_patient_explanation_route_enabled(ctx: AuthContext) -> None:
    """Keep ITD Ask separate from patient-specific explanation APIs.

    The Streamlit UI no longer calls these routes from clinical screens. Leaving
    the endpoints callable by ITD/security_admin would turn the system assistant
    permission into a hidden patient-case chatbot, so the backend refuses by
    default. Tests or explicitly approved debugging can opt in with a narrowly
    named flag.
    """
    import os

    if os.environ.get("ALLOW_PATIENT_EXPLANATION_DEBUG_ROUTE", "").lower() == "true":
        _require_action_permission(ctx, authz.PERM_VIEW_CLINICAL_CONTENT, "debug_clinical_explanation")
        return
    raise HTTPException(
        status_code=403,
        detail=(
            "Patient-specific LLM/AutoGen explanation routes are disabled in the "
            "presentation build. Use the Explainability tab's deterministic "
            "model/rules evidence or the ITD System Assistant for system-only "
            "questions."
        ),
    )


_AI_WORKFLOW_STATE_FIELDS = {
    "latest_workflow_run_id", "workflow_run_id", "latest_assessment_at",
    "checklist_observation_event",
    "latest_system_acuity", "latest_system_prediction", "latest_model_version",
    "latest_model_sha256", "assessment_previous_system_acuity",
    "assessment_new_system_acuity", "advisory_trend", "escalation_evidence",
}

_OPERATIONAL_WORKFLOW_STATE_FIELDS = {
    "case_uid", "source_dataset", "case_status", "review_status", "state_revision",
    "updated_at_utc", "accepted_timestamp", "discharged_at", "assigned_acuity",
    "assigned_acuity_source", "escalation_status", "escalation_state",
    "escalation_target_role", "escalation_requested_at", "escalation_confirmed_at",
    "last_vitals_updated_at", "last_vitals_checked_at", "overdue_vitals_alert_active",
    "notification_target_role", "information_response_received_at", "reassessment_target_role",
}


def _workflow_state_for_caller(
    state: Dict[str, Any], ctx: AuthContext,
) -> Dict[str, Any]:
    """Apply clinical-content and AI-review permissions to operational case responses."""
    filtered = dict(state or {})
    if not authz.has_permission(ctx, authz.PERM_VIEW_CLINICAL_CONTENT):
        return {key: value for key, value in filtered.items() if key in _OPERATIONAL_WORKFLOW_STATE_FIELDS}
    # File access is authorized separately against the current escalation.
    # General case/queue responses never carry the underlying storage paths.
    filtered.pop("scan_uploads", None)
    if authz.has_permission(ctx, authz.PERM_REVIEW_AI_PREDICTION):
        return filtered
    return {
        key: value for key, value in filtered.items()
        if key not in _AI_WORKFLOW_STATE_FIELDS
    }


def _public_case_view(
    rc: case_resolver.ResolvedCase, *, clinical: bool, ctx: AuthContext,
    workflow_state: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """Build a response that never includes raw identifiers or retrospective data.
    Clinical content (triage-time vitals/chief complaint) only when the caller
    holds can_view_clinical_content; otherwise a minimal non-clinical summary."""
    from app.api import safe_dto
    if workflow_state is None:
        workflow_state = _latest_workflow_state(rc.case_uid)
    public_workflow_state = _workflow_state_for_caller(workflow_state, ctx)
    if not clinical:
        out = safe_dto.safe_case_summary(
            rc.case_uid, rc.source_dataset, workflow_state=public_workflow_state)
        out["record_origin"] = rc.case.get("record_origin") or "preloaded"
        out.update(safe_dto.case_source_notice(rc.case))
        return out
    return safe_dto.safe_clinical_case_view(
        rc.case_uid,
        rc.source_dataset,
        _case_dict_with_workflow_updates(rc.case, workflow_state),
        workflow_state=public_workflow_state,
    )


@router.get("/cases")
def list_cases(dataset: Optional[str] = None,
               limit: int = 50, offset: int = 0, q: Optional[str] = None,
               subject_id: Optional[str] = None,
               stay_id: Optional[str] = None,
               acuity_level: Optional[str] = None,
               workflow_status: Optional[str] = None,
               case_status: Optional[str] = None,
               active_state: Optional[str] = None,
               ctx: AuthContext = Depends(requires(authz.PERM_VIEW_CASE, "list_cases"))):
    """List pseudonymous case summaries, PAGINATED. limit is capped server-side
    (see case_resolver.MAX_PAGE_SIZE); offset selects the page. Returns the page
    plus pagination metadata so clients can page without ever requesting an
    unbounded result set."""
    filter_params = {
        "subject_id": subject_id,
        "stay_id": stay_id,
        "acuity_level": acuity_level,
        "workflow_status": workflow_status,
        "case_status": case_status,
        "active_state": active_state,
    }
    active_filters = {k: v for k, v in filter_params.items() if str(v or "").strip()}
    if (q and q.strip() or active_filters) and _patient_data_mode():
        exact_q = str(q or "").strip()
        if exact_q and "~" in exact_q and not active_filters:
            try:
                rc = case_resolver.resolve(exact_q)
            except Exception:
                rc = None
            if rc is not None:
                clinical = authz.has_permission(ctx, authz.PERM_VIEW_CLINICAL_CONTENT)
                return {
                    "cases": [_public_case_view(rc, clinical=clinical, ctx=ctx)],
                    "pagination": {
                        "total": 1,
                        "limit": 1,
                        "offset": 0,
                        "returned": 1,
                        "has_more": False,
                        "next_offset": None,
                        "query": exact_q,
                        "filters": {},
                        "search_mode": "exact_case_uid_patient_mode",
                    },
                }
        raise HTTPException(
            status_code=503,
            detail=(
                "Unindexed /cases search/filter is disabled in PATIENT_DATA_MODE "
                "except exact case_uid lookup. "
                "Wire a database/search-index-backed case query layer before "
                "enabling patient-data search."
            ),
        )
    clinical = authz.has_permission(ctx, authz.PERM_VIEW_CLINICAL_CONTENT)
    cases = case_resolver.list_cases(
        dataset,
        limit=limit,
        offset=offset,
        search=q,
        filters=active_filters or None,
    )
    total = case_resolver.count_cases(dataset, search=q, filters=active_filters or None)
    search_meta = case_resolver.search_metadata(
        dataset, search=q, filters=active_filters or None
    )
    effective_limit = max(0, min(int(limit), case_resolver.MAX_PAGE_SIZE))
    effective_offset = max(0, int(offset))
    next_offset = effective_offset + effective_limit
    has_more = next_offset < total
    if q and search_meta.get("search_truncated"):
        has_more = True
    # Read one consistent snapshot for a page of local cases. In App Service
    # the workflow journal is on a shared mount, so opening and scanning it
    # once per case dominates the work even for a small cohort.
    states = None
    if cases and not _patient_data_mode():
        from app.storage.case_state_repository import read_latest_case_states
        from app.storage.jsonl_io import EvidenceIntegrityError
        try:
            states = read_latest_case_states(_case_state_path())
        except EvidenceIntegrityError:
            raise
        except OSError as exc:
            raise HTTPException(
                status_code=503,
                detail="Workflow state could not be read from the configured state store.",
            ) from exc
    return {
        "cases": [
            _public_case_view(rc, clinical=clinical, ctx=ctx,
                              workflow_state=states.get(rc.case_uid, {}) if states is not None else None)
            for rc in cases
        ],
        "pagination": {
            "total": total,
            "limit": effective_limit,
            "offset": effective_offset,
            "returned": len(cases),
            "has_more": has_more,
            "next_offset": next_offset if next_offset < total else None,
            "query": q or "",
            "filters": active_filters,
            **search_meta,
        },
    }


def _queue_state_label(state: Dict[str, Any]) -> str:
    case_status = str(state.get("case_status") or "").lower()
    review_status = str(state.get("review_status") or "").lower()
    escalation_status = str(state.get("escalation_status") or "").lower()
    if case_status in {"discharged", "closed", "case_closed"} or state.get("discharged_at"):
        return "discharged"
    if escalation_status in {"requested", "pending"}:
        return "escalation_requested"
    if escalation_status == "confirmed":
        return "escalated"
    if "information_requested" in review_status or case_status == "request_more_info":
        return "request_more_info"
    if case_status == "accepted":
        return "accepted"
    if review_status:
        return review_status
    return "new_unreviewed"


@router.get("/workflow/queue")
def workflow_queue(
    status: Optional[str] = None,
    limit: int = 200,
    offset: int = 0,
    ctx: AuthContext = Depends(requires(authz.PERM_VIEW_WORKFLOW_QUEUE, "workflow_queue")),
):
    """Backend-authoritative workflow worklist.

    Cases with persisted workflow state are read from the workflow-state
    repository. A bounded page of cases with no state is added as
    ``new_unreviewed`` for demo/local browsing, but escalated, request-info,
    accepted, discharged, and overdue states come from persisted backend state.
    """
    from collections import Counter
    from app.storage.case_state_repository import read_case_states, read_latest_case_states

    can_view_clinical_content = authz.has_permission(ctx, authz.PERM_VIEW_CLINICAL_CONTENT)
    can_review_ai = can_view_clinical_content and authz.has_permission(ctx, authz.PERM_REVIEW_AI_PREDICTION)

    # The worklist is a retention surface, not a paged feed: an active case that
    # falls outside the window disappears from the queue entirely rather than
    # moving to a second page. A 1000 clamp silently truncated it regardless of
    # what the client asked for.
    limit = max(1, min(int(limit or 200), 5000))
    offset = max(0, int(offset or 0))
    wanted = str(status or "").strip().lower()
    state_read_limit = 50000
    state_read_may_be_truncated = False
    if _patient_data_mode():
        states = read_case_states(_case_state_path(), limit=state_read_limit)
        if len(states) >= state_read_limit:
            raise HTTPException(
                status_code=503,
                detail=(
                    "Workflow queue state read reached the safety cap. Configure an "
                    "indexed durable workflow-state query before presenting the "
                    "patient-data worklist as authoritative."
                ),
            )
        latest = {
            str(state["case_uid"]): state for state in states if state.get("case_uid")
        }
    else:
        latest = read_latest_case_states(_case_state_path())

    rows: list[Dict[str, Any]] = []
    from app.api import safe_dto
    for case_uid, state in latest.items():
        label = _queue_state_label(state)
        if wanted and wanted not in {label, str(state.get("case_status") or "").lower()}:
            continue
        identity_labels: Dict[str, Any] = {}
        if can_view_clinical_content:
            try:
                rc = case_resolver.resolve(case_uid)
                if rc is not None:
                    identity_labels = safe_dto.safe_display_identity(
                        _case_dict_with_workflow_updates(rc.case, state)
                    )
            except Exception:
                identity_labels = {}
        row = {
            "case_uid": case_uid,
            "source_dataset": state.get("source_dataset"),
            **identity_labels,
            "workflow_status": label,
            "case_status": state.get("case_status") or label,
            "review_status": state.get("review_status"),
            # The acuity the last terminal decision settled on. Present so the
            # review queue colours cards from persisted backend state and keeps
            # that colour across reloads until the case is closed.
            "assigned_acuity": _assigned_acuity_for_row(state),
            "assigned_acuity_source": (
                state.get("assigned_acuity_source")
                if state.get("assigned_acuity") is not None
                else ("derived_legacy" if _assigned_acuity_for_row(state) is not None else None)
            ),
            "escalation_status": state.get("escalation_status"),
            "escalation_target_role": state.get("escalation_target_role"),
            "escalation_requested_by_role": state.get("escalation_requested_by_role"),
            "escalation_confirmed_by_role": state.get("escalation_confirmed_by_role"),
            "escalation_requested_at": state.get("escalation_requested_at"),
            "escalation_confirmed_at": state.get("escalation_confirmed_at"),
            "discharged_at": state.get("discharged_at"),
            "last_vitals_updated_at": state.get("last_vitals_updated_at"),
            "last_vitals_checked_at": state.get("last_vitals_checked_at"),
            "overdue_vitals_alert_active": bool(state.get("overdue_vitals_alert_active")),
            "notification_target_role": current_notification_target(state.get("notification_target_role")),
            "information_response_received_at": state.get(
                "information_response_received_at"
            ),
            "reassessment_target_role": state.get("reassessment_target_role"),
            "updated_at_utc": state.get("updated_at_utc"),
        }
        if can_view_clinical_content:
            row["escalation_reason"] = state.get("escalation_reason")
        # The exact current assessment link is required for a Triage Nurse or
        # ED Doctor to act on an off-page notification. Do not expose the model
        # link or estimate to an ED Nurse, whose role is observations only.
        if can_review_ai:
            row.update({
                "latest_workflow_run_id": state.get("latest_workflow_run_id"),
                "latest_system_acuity": state.get("latest_system_acuity"),
                "latest_system_prediction": state.get("latest_system_prediction"),
            })
        rows.append(row)

    # Include a bounded page of never-actioned cases as new/unreviewed outside
    # patient-data mode. Patient-data mode should use an indexed workflow table,
    # not a raw case scan, for the authoritative clinical worklist.
    if (not _patient_data_mode()) and (not wanted or wanted == "new_unreviewed"):
        for rc in case_resolver.list_cases(limit=limit + offset, offset=0):
            if rc.case_uid in latest:
                continue
            if wanted and wanted != "new_unreviewed":
                continue
            rows.append({
                "case_uid": rc.case_uid,
                "source_dataset": rc.source_dataset,
                **(safe_dto.safe_display_identity(rc.case) if can_view_clinical_content else {}),
                "workflow_status": "new_unreviewed",
                "case_status": "new_unreviewed",
                "updated_at_utc": "",
            })

    rows.sort(key=lambda row: str(row.get("updated_at_utc") or ""), reverse=True)
    counts = Counter(str(row.get("workflow_status") or "unknown") for row in rows)
    page = rows[offset:offset + limit]
    return {
        "count": len(page),
        "total": len(rows),
        "limit": limit,
        "offset": offset,
        "has_more": offset + limit < len(rows),
        "summary": dict(counts),
        "state_read_limit": state_read_limit,
        "state_read_may_be_truncated": state_read_may_be_truncated,
        "authoritative": not state_read_may_be_truncated,
        "rows": page,
    }


@router.get("/cases/{case_uid}")
def get_case(case_uid: str,
             ctx: AuthContext = Depends(requires(authz.PERM_VIEW_CASE, "get_case"))):
    rc = _resolve_or_404(case_uid)
    clinical = authz.has_permission(ctx, authz.PERM_VIEW_CLINICAL_CONTENT)
    return _public_case_view(rc, clinical=clinical, ctx=ctx)


def _saved_current_assessment(rc, state, case: EDTriageCase | None = None):
    """Return recorded evidence only while its input, checklist and policy match."""
    from app.config import settings
    from app.schemas.workflow_run import triage_input_fingerprint
    from app.storage.workflow_run_repository import read_workflow_run
    from app.rules.decision_policy import system_identity
    from app.api import safe_dto

    run_id = state.get("latest_workflow_run_id")
    if not run_id or state.get("mts_checklist_requires_assessment"):
        return None
    run = read_workflow_run(settings.processed_dir / "workflow_runs.jsonl", run_id, rc.case_uid, strict=True)
    if not run or not run.get("assessment_response"):
        return None
    if case is None:
        case = EDTriageCase(**_case_dict_with_workflow_updates(rc.case, state))
    if (run.get("triage_input_sha256") != triage_input_fingerprint(case.to_triage_time_input())
            or (run.get("mts_assessment") or {}).get("checklist_revision") != case.mts_checklist_revision
            or (run.get("system_identity") or {}).get("system_policy_sha256") != system_identity()["system_policy_sha256"]):
        return None
    saved = dict(run["assessment_response"])
    if saved.get("case_uid") != rc.case_uid or saved.get("source_dataset") != rc.source_dataset:
        raise HTTPException(503, "Saved assessment identity does not match this case")
    saved.update(workflow_run_id=run_id, assessment_timestamp_utc=run["timestamp_utc"],
                 workflow_state=state, saved_assessment=True)
    safe_dto.assert_no_raw_identifiers(saved)
    return saved


@router.get("/cases/{case_uid}/assessments/current")
@_serialized_case_transition
def current_assessment(case_uid: str,
                       ctx: AuthContext = Depends(requires(authz.PERM_REVIEW_AI_PREDICTION, "view_current_assessment"))):
    """Read the exact current saved result without running inference."""
    rc = _resolve_or_404(case_uid)
    state = _latest_workflow_state(rc.case_uid)
    return {"case_uid": rc.case_uid, "assessment": _saved_current_assessment(rc, state)}


@router.post("/cases/{case_uid}/assessments")
@_serialized_case_transition
def run_assessment(case_uid: str,
                   preview: bool = False,
                   ctx: AuthContext = Depends(requires(authz.PERM_RUN_TRIAGE_ASSESSMENT, "run_assessment")),
                   prefer_saved: bool = False):
    """Run the deterministic assessment workflow for a case.

    ``preview=true`` computes the advisory acuity for read-only purposes (queue
    colouring / ordering) and does NOT write a workflow-run audit record. It is
    used when a UI needs a case's provisional category without recording that a
    clinician reviewed the case — rendering a queue must not create
    review evidence. ``prefer_saved=true`` reuses the current recorded run when
    one matches. In non-preview mode it creates an automatic assessment only
    when the case needs one. An explicit run without either flag stays audited
    as a clinician-initiated assessment.
    """
    rc = _resolve_or_404(case_uid)
    workflow_state = _latest_workflow_state(rc.case_uid)
    case = EDTriageCase(**_case_dict_with_workflow_updates(rc.case, workflow_state))
    if prefer_saved:
        if not authz.has_permission(ctx, authz.PERM_REVIEW_AI_PREDICTION):
            raise HTTPException(403, "Permission is required to view the saved assessment.")
        saved = _saved_current_assessment(rc, workflow_state, case)
        if saved is not None:
            return saved
    if not preview and _is_case_closed(workflow_state):
        raise HTTPException(409, "A closed case cannot receive a new assessment.")
    run_id = None if preview else str(uuid.uuid4())
    with tool_execution("assessment_preview" if preview else "triage_assessment",
                        case_uid=rc.case_uid, workflow_run_id=run_id):
        result = run_workflow(case, include_llm_explanation=False)
    from app.api import safe_dto
    out = safe_dto.safe_assessment_response(
        rc.case_uid, rc.source_dataset, result.model_dump(mode="json"))
    safe_dto.assert_no_raw_identifiers(out)  # final guard
    if preview:
        # Read-only preview: no audit-run record, no compute attribution.
        out["preview"] = True
        return out
    # Persist the exact workflow run before exposing a run identifier. A real
    # assessment without its audit row cannot later be linked safely to a
    # clinician label, so this is fail-closed in every runtime profile.
    from datetime import datetime, timezone
    from app.schemas.workflow_run import build_workflow_run_record, case_intake_scope
    from app.storage.workflow_run_repository import append_workflow_run
    from app.config import settings as _settings
    _rec = build_workflow_run_record(
        result, run_id=run_id,
        timestamp_utc=datetime.now(timezone.utc).isoformat(), ctx=ctx)
    _rec.intake_scope = case_intake_scope(rc.case)
    if prefer_saved:
        _attribute_automatic_assessment(_rec, ctx, "automatic_case_assessment", "ALTER automatic assessment")
    append_workflow_run(_settings.processed_dir / "workflow_runs.jsonl", _rec)
    previous_state = _latest_workflow_state(rc.case_uid)
    system_acuity = _rec.final_acuity or _rec.predicted_mimic_acuity
    system_prediction = _rec.final_category or (
        f"Acuity {system_acuity}" if system_acuity is not None else None
    )
    assessment_state = _append_workflow_state(_merge_workflow_state(
        previous_state,
        {
            "case_uid": rc.case_uid,
            "source_dataset": rc.source_dataset,
            "updated_at_utc": _rec.timestamp_utc,
            "last_action": "ASSESSMENT_RUN",
            "case_status": previous_state.get("case_status") or "new_unreviewed",
            "review_status": (
                "reassessment_complete"
                if previous_state.get("review_status") == "observations_updated_pending_assessment"
                else previous_state.get("review_status") or "assessment_complete"
            ),
            "latest_workflow_run_id": _rec.workflow_run_id,
            "mts_checklist_requires_assessment": False,
            "latest_assessment_at": _rec.timestamp_utc,
            "latest_system_acuity": system_acuity,
            "latest_system_prediction": system_prediction,
            "latest_model_version": _rec.model_version,
            "latest_model_sha256": _rec.model_sha256,
            "assessment_previous_system_acuity": previous_state.get("latest_system_acuity"),
            "assessment_new_system_acuity": system_acuity,
            "assessment_run_by_role": _rec.performed_by_role if prefer_saved else _primary_role(ctx),
            "assessment_execution_mode": _rec.assessment_execution_mode,
            **_actor_identity(ctx),
        },
    ))
    out.update({
        "workflow_run_id": _rec.workflow_run_id,
        "assessment_timestamp_utc": _rec.timestamp_utc,
        "workflow_state": assessment_state,
    })
    return out


def _attribute_automatic_assessment(record, ctx: AuthContext, mode: str, display_name: str,
                                   trigger_permission: str = authz.PERM_RUN_TRIAGE_ASSESSMENT) -> None:
    record.assessment_triggered_by_user_id = record.performed_by_user_id
    record.assessment_triggered_by_display_name = record.performed_by_display_name
    record.assessment_triggered_by_role = _primary_role(ctx, trigger_permission)
    record.assessment_triggered_by_identity_verified = record.performed_by_identity_verified
    record.assessment_trigger_auth_source = record.auth_source
    record.performed_by_user_id = "alter-system"
    record.performed_by_display_name = display_name
    record.performed_by_role = "system"
    record.performed_by_identity_verified = False
    record.performed_by_actor_type = "system"
    record.auth_source = "internal_automatic_workflow"
    record.assessment_execution_mode = mode


class ExplanationRequest(BaseModel):
    question: Optional[str] = None
    workflow_run_id: Optional[str] = Field(default=None, min_length=1, max_length=128)


@router.post("/cases/{case_uid}/explanations")
def explain_case(case_uid: str, body: ExplanationRequest = ExplanationRequest(),
                 ctx: AuthContext = Depends(requires(authz.PERM_ASK_CHATBOT, "explain_case"))):
    _require_patient_explanation_route_enabled(ctx)
    rc = _resolve_or_404(case_uid)
    workflow_state = _latest_workflow_state(rc.case_uid)
    case = EDTriageCase(**_case_dict_with_workflow_updates(rc.case, workflow_state))
    from app.api import safe_dto
    # If the caller supplied a question, screen it through the agent gateway
    # (authorisation already checked above; this adds prompt-injection screening,
    # max-length, rate limiting, and audit). The LLM only EXPLAINS the already-
    # computed result; it cannot assign/alter triage.
    screened_question: Optional[str] = None
    if body.question:
        screened_question = body.question.strip()
        from app.security.agent_gateway import authorise_agent_call
        gate = authorise_agent_call(ctx, action="explain_case",
                                    case_uid=rc.case_uid, user_text=screened_question)
        if not gate.allowed:
            detail = {"reason": gate.reason}
            if gate.rate_limited:
                raise HTTPException(status_code=429, detail="rate limit exceeded")
            if gate.too_long:
                raise HTTPException(status_code=413, detail="question too long")
            raise HTTPException(status_code=400, detail=f"question blocked: {gate.reason}")
    with tool_execution("case_explanation", case_uid=rc.case_uid):
        result = run_workflow(
            case,
            include_llm_explanation=True,
            clinician_question=screened_question,
        )
    out = safe_dto.safe_explanation_response(
        rc.case_uid, rc.source_dataset, result.model_dump(mode="json"))
    safe_dto.assert_no_raw_identifiers(out)
    return out


@router.post("/cases/{case_uid}/multiagent-explanations")
async def multiagent_explain_case(
    case_uid: str,
    body: ExplanationRequest = ExplanationRequest(),
    ctx: AuthContext = Depends(requires(authz.PERM_EXPLAIN_CASE_ACUITY, "multiagent_explain_case")),
):
    screened_question = (body.question or "").strip() or None
    explain_saved_decision = bool(body.workflow_run_id and not screened_question)
    if not explain_saved_decision:
        _require_multiagent_acuity_explanation_enabled(ctx)
    rc = _resolve_or_404(case_uid)
    from app.api import safe_dto

    if body.workflow_run_id:
        from app.config import settings
        from app.storage.workflow_run_repository import read_workflow_run
        try:
            record = read_workflow_run(settings.processed_dir / "workflow_runs.jsonl",
                                       body.workflow_run_id, rc.case_uid)
        except Exception as exc:
            raise HTTPException(status_code=503, detail="Assessment evidence could not be read.") from exc
        evidence = (record or {}).get("explanation_evidence")
        if (not isinstance(evidence, dict) or not evidence
                or evidence.get("case_uid") != rc.case_uid
                or evidence.get("source_dataset") != rc.source_dataset):
            raise HTTPException(status_code=409, detail="Evidence for this assessment is unavailable. Run a new logged assessment.")
    else:
        # Compatibility for existing API clients that request a current-case
        # explanation without displaying a particular recorded assessment.
        workflow_state = _latest_workflow_state(rc.case_uid)
        case = EDTriageCase(**_case_dict_with_workflow_updates(rc.case, workflow_state))
        with tool_execution("explanation_preview", case_uid=rc.case_uid):
            result = run_workflow(case, include_llm_explanation=False)
        evidence = safe_dto.safe_multiagent_evidence(
            rc.case_uid, rc.source_dataset, result.model_dump(mode="json"))
    safe_dto.assert_no_raw_identifiers(evidence)

    from app.security.agent_gateway import authorise_agent_call
    gate = authorise_agent_call(
        ctx,
        action="multiagent_explain_case",
        case_uid=rc.case_uid,
        user_text=screened_question or "",
        evidence=evidence,
        required_permission=authz.PERM_EXPLAIN_CASE_ACUITY,
    )
    if not gate.allowed:
        if gate.rate_limited:
            raise HTTPException(status_code=429, detail="rate limit exceeded")
        if gate.too_long:
            raise HTTPException(status_code=413, detail="question too long")
        raise HTTPException(status_code=400, detail=f"question blocked: {gate.reason}")

    if explain_saved_decision:
        from app.agents.recorded_explanation import recorded_decision_facts
        from app.agents.autogen_multi_agent_team import run_recorded_decision_team
        from app.ml.decision_drivers import saved_model_drivers
        from app.notifications.tool_receipt import runtime_versions

        with tool_execution("decision_explanation", case_uid=rc.case_uid, workflow_run_id=body.workflow_run_id):
            model_drivers = await run_in_threadpool(saved_model_drivers, record)
            try:
                facts = recorded_decision_facts(gate.minimised_evidence or {}, model_drivers)
            except (TypeError, ValueError, AttributeError, OverflowError) as exc:
                raise HTTPException(status_code=409, detail="Saved decision evidence is inconsistent or incomplete.") from exc
            async with observe_async_tool("autogen.explanation_team",
                                          versions=runtime_versions("autogen-agentchat", "autogen-core", "autogen-ext")) as receipt:
                generation = ({"status": "DISABLED", "reason": "operator_disabled"} if _multiagent_acuity_explanation_disabled()
                              else await run_recorded_decision_team(facts))
                out = safe_dto.safe_recorded_explanation_response(rc.case_uid, rc.source_dataset, facts, generation)
                receipt.update(status=out["generation_status"].lower(), reason_code=out["generation_reason"])
        if model_drivers:
            out["model_driver_evidence"] = model_drivers
    else:
        from app.agents.autogen_multi_agent_team import run_case_uid_team_explanation
        with tool_execution("case_explanation", case_uid=rc.case_uid, workflow_run_id=body.workflow_run_id):
            team_result = await run_case_uid_team_explanation(
                rc.case_uid,
                gate.minimised_evidence or evidence,
                screened_question,
            )
        status = str(team_result.get("status") or "")
        if status in ("SAFETY_FAIL", "ERROR"):
            reason = "multiagent_safety_filter_failed" if status == "SAFETY_FAIL" else "multiagent_team_failed"
            raise HTTPException(
                status_code=502,
                detail={"reason": reason, "safety_failures": team_result.get("safety_failures") or []},
            )
        out = safe_dto.safe_multiagent_explanation_response(rc.case_uid, rc.source_dataset, team_result)
    if body.workflow_run_id:
        out["workflow_run_id"] = body.workflow_run_id
    safe_dto.assert_no_raw_identifiers(out)
    if body.workflow_run_id and not _sensitive_audit_mode():
        from app.constants import DATASET_SOURCE
        if rc.source_dataset == DATASET_SOURCE:
            from app.storage.mts_repository import save_explanation
            try:
                out["explanation_id"] = save_explanation(rc.case_uid, body.workflow_run_id, out)
            except Exception as exc:
                raise HTTPException(503, "Explanation could not be saved for audit/review") from exc
    return out


class ReviewBody(BaseModel):
    action_id: Optional[str] = Field(default=None, min_length=1, max_length=128)
    review_status: str
    workflow_run_id: Optional[str] = None
    review_comment: str = ""
    clinician_decision: Optional[str] = None
    clinician_override: Optional[str] = None
    override_reason: Optional[str] = None
    system_prediction: Optional[str] = None
    requested_fields: list[str] = Field(default_factory=list)
    escalation_target_role: Optional[str] = None
    final_clinician_acuity: Optional[int] = Field(default=None, ge=1, le=5)
    assessment_exception_reason: Optional[str] = Field(default=None, max_length=1000)

    @field_validator("assessment_exception_reason")
    @classmethod
    def _check_assessment_exception(cls, value):
        from app.security.redaction import redact_text
        return redact_text(value.strip()) if value else None

    @field_validator("review_status")
    @classmethod
    def _check_status(cls, v: str) -> str:
        from app.schemas.review import _ALLOWED_REVIEW_STATUSES
        up = (v or "").strip().upper()
        if up not in _ALLOWED_REVIEW_STATUSES:
            raise ValueError(
                f"Invalid review_status '{v}'. Allowed: {sorted(_ALLOWED_REVIEW_STATUSES)}")
        return up

    @field_validator("review_comment")
    @classmethod
    def _check_comment(cls, v: str) -> str:
        from app.schemas.review import _MAX_COMMENT_LEN
        from app.security.redaction import redact_text
        v = v or ""
        if len(v) > _MAX_COMMENT_LEN:
            raise ValueError(f"review_comment too long (max {_MAX_COMMENT_LEN})")
        return redact_text(v)

    @field_validator(
        "clinician_decision", "clinician_override", "override_reason",
        "system_prediction", "escalation_target_role",
    )
    @classmethod
    def _check_short_text(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        from app.schemas.review import _MAX_OVERRIDE_LEN
        from app.security.redaction import redact_text
        if len(v) > _MAX_OVERRIDE_LEN:
            raise ValueError(f"review field too long (max {_MAX_OVERRIDE_LEN})")
        return redact_text(v)

    @field_validator("requested_fields")
    @classmethod
    def _check_requested_fields(cls, v: list[str]) -> list[str]:
        from app.security.redaction import redact_text
        out = []
        seen = set()
        for item in v or []:
            value = redact_text(str(item or "").strip())[:120]
            key = value.casefold()
            if value and key not in seen:
                out.append(value)
                seen.add(key)
        return out[:20]

    @field_validator("action_id")
    @classmethod
    def _check_action_id(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        value = str(v).strip()
        if not re.fullmatch(r"[A-Za-z0-9._:~-]{1,128}", value):
            raise ValueError("action_id must use the safe identifier alphabet")
        return value


from app.rules.acuity_mts_mapping import acuity_from_text as _acuity_from_text  # noqa: E402


def _text_or_empty(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _assigned_acuity_for_row(state: Dict[str, Any]) -> Optional[int]:
    """Acuity for a decided case, falling back to legacy record fields.

    assigned_acuity is only written by decisions taken since it was introduced.
    Decisions recorded before that still carry the clinician's override text or
    the accepted system prediction, so the acuity IS recoverable -- reading only
    the new field left every historical card grey and showing "acuity pending",
    which is a backward-compatibility gap, not a styling one.

    Derivation is read-only and never written back: the stored record stays
    exactly as it was recorded, and the row reports source "derived_legacy" so a
    reviewer can tell a reconstructed value from a recorded one.
    """
    direct = state.get("assigned_acuity")
    if direct is not None:
        parsed = _acuity_from_text(direct)
        if parsed is not None:
            return parsed
    status = str(state.get("review_status") or state.get("last_action") or "").upper()
    if status == "OVERRIDDEN":
        for key in ("clinician_override_decision", "clinician_override", "clinician_decision"):
            parsed = _acuity_from_text(state.get(key))
            if parsed is not None:
                return parsed
    for key in ("system_prediction", "clinician_override_decision", "clinician_decision"):
        parsed = _acuity_from_text(state.get(key))
        if parsed is not None:
            return parsed
    return None


def _review_workflow_state(
    rc: case_resolver.ResolvedCase,
    body: ReviewBody,
    ctx: AuthContext,
) -> Dict[str, Any]:
    status = (body.review_status or "").upper()
    now = _timestamp_utc()
    role = _primary_role(ctx, _REVIEW_STATUS_PERMISSION[status])
    state: Dict[str, Any] = {
        "case_uid": rc.case_uid,
        "source_dataset": rc.source_dataset,
        "updated_at_utc": now,
        "last_action": status,
        "review_status": status.lower(),
        "review_state_updated_at": now,
        "reviewer_role": role,
        "workflow_run_id": body.workflow_run_id,
        "previous_acuity": _acuity_from_text(body.system_prediction),
        "reassessment_notification_pending": False,
        **_actor_identity(ctx),
    }
    # Persist the acuity this decision settled on, so the review queue can
    # colour a card from backend state instead of from browser-session memory.
    # An override's acuity is the CLINICIAN's chosen category; otherwise it is
    # the system prediction the clinician accepted. Never guessed: if neither
    # field carries a readable acuity the key is simply absent and the card
    # renders as pending.
    assigned = None
    if status in {"ACCEPTED_AS_PRESENTED", "OVERRIDDEN", "ESCALATION_RESOLVED"}:
        assigned = body.final_clinician_acuity
    if assigned is None and status == "OVERRIDDEN":
        assigned = _acuity_from_text(body.clinician_override or body.clinician_decision)
    if assigned is None and status == "ACCEPTED_AS_PRESENTED":
        assigned = _acuity_from_text(body.system_prediction)
    if assigned is not None:
        state["assigned_acuity"] = assigned
        state["final_clinician_acuity"] = assigned
        state["new_acuity"] = assigned
        state["assigned_acuity_source"] = (
            "clinician_override"
            if status == "OVERRIDDEN"
            else "ed_doctor_final"
            if status == "ESCALATION_RESOLVED"
            else "system_prediction_accepted"
        )
        state["assigned_acuity_set_at"] = now
    if status == "ACCEPTED_AS_PRESENTED":
        state.update({
            "case_status": "accepted",
            "case_level_clinician_acceptance": True,
            "accepted_timestamp": now,
            "accepted_by_role": role,
            "acceptance_scope": "individual_case_review_only",
            # A clinician accepting the case as presented is a terminal review
            # decision: it closes any open escalation and clears a pending
            # request-for-info so the case cannot sit in two states at once.
            "_terminal_review_decision": True,
        })
    if status == "OVERRIDDEN":
        # An override IS the clinician's decision: the case leaves the triage
        # queue and moves to the review board like an acceptance does, and it
        # likewise closes any open escalation / request-for-info.
        state.update({
            "case_status": "overridden",
            "overridden_at": now,
            "overridden_by_role": role,
            "clinician_override_decision": body.clinician_override or body.clinician_decision,
            "_terminal_review_decision": True,
        })
    if status == "UNCERTAIN":
        state.update({
            "case_status": "uncertain",
            "uncertain_at": now,
            "uncertain_by_role": role,
        })
    if status == "REQUEST_MORE_INFORMATION":
        from app.security.redaction import redact_text
        from app.services.information_request import GENERAL_REQUEST_FIELD
        fields = list(body.requested_fields) or [GENERAL_REQUEST_FIELD]
        state.update({
            "case_status": "request_more_info",
            "review_status": "information_requested",
            "requested_fields": fields,
            "pending_requested_fields": fields,
            "requesting_role": role,
            "request_timestamp": now,
            "information_request_note": redact_text(body.review_comment or ""),
            "information_response_received_at": None,
            "information_response_by_role": None,
            "information_response_to_request_at": None,
            "information_responses": [],
        })
    if status in _ESCALATION_REQUEST_STATUSES:
        target_role = _canonical_escalation_target(
            body.escalation_target_role
        ) or "ed_doctor"
        state.update({
            "case_status": "escalation_requested",
            "escalation_required": True,
            "escalation_state": "requested",
            "escalation_status": "requested",
            "escalation_target_role": target_role,
            "assigned_staff_role": target_role,
            "escalation_timestamp": now,
            "escalation_requested_at": now,
            "escalation_requested_by_role": role,
            "escalation_reason": (
                body.override_reason
                or body.review_comment
                or "Reviewer requested escalation."
            ),
            "escalation_evidence": {
                "review_status": status,
                "system_prediction": body.system_prediction,
                "clinician_decision": body.clinician_decision,
            },
            # If the case had already been accepted, this escalation supersedes
            # that acceptance — the merge marks the prior acceptance non-current
            # so the case is not left reading as both accepted and escalated
            # without an explicit supersede record.
            "_supersede_prior_acceptance": True,
        })
    if status in _ESCALATION_CONFIRM_STATUSES:
        state.update({
            "case_status": "escalated",
            "review_status": "escalation_confirmed",
            "escalation_required": True,
            "escalation_state": "confirmed",
            "escalation_status": "confirmed",
            "escalation_confirmed_at": now,
            "escalation_confirmed_by_role": role,
            "escalation_confirmation_note": body.review_comment,
        })
    if status in _ESCALATION_CLOSE_STATUSES:
        resolution = status.replace("ESCALATION_", "").lower()
        state.update({
            "case_status": f"escalation_{resolution}",
            "review_status": f"escalation_{resolution}",
            "escalation_required": False,
            "escalation_state": resolution,
            "escalation_status": resolution,
            "escalation_closed_at": now,
            "escalation_closed_by_role": role,
            "escalation_resolution_note": body.review_comment,
            "_resolve_active_escalation": True,
        })
        if body.final_clinician_acuity is not None:
            changed_model_acuity = (
                _acuity_from_text(body.system_prediction) is not None
                and body.final_clinician_acuity
                != _acuity_from_text(body.system_prediction)
            )
            state.update({
                "assigned_acuity": body.final_clinician_acuity,
                "final_clinician_acuity": body.final_clinician_acuity,
                "new_acuity": body.final_clinician_acuity,
                "assigned_acuity_source": "ed_doctor_final",
                "assigned_acuity_set_at": now,
                "doctor_changed_model_acuity": changed_model_acuity,
                "override_reason": (
                    body.override_reason or body.review_comment
                    if changed_model_acuity else None
                ),
            })
    if status in _CASE_CLOSE_STATUSES:
        # DISCHARGED and CASE_CLOSED are both terminal, but they are different
        # dispositions (home vs admitted). Persist them distinctly — collapsing
        # CASE_CLOSED into "discharged" misrepresented admitted patients.
        admitted = status == "CASE_CLOSED"
        state.update({
            "case_status": "case_closed" if admitted else "discharged",
            "review_status": "case_closed" if admitted else "discharged",
            "closed_disposition": "admitted" if admitted else "discharged",
            "closed_at": now,
            "closed_by_role": role,
            "escalation_closed_at": now,
            "escalation_status": "closed",
            "escalation_state": "closed",
            "_resolve_active_escalation": True,
            "_close_case": True,
        })
        if not admitted:
            state.update({
                "discharged_at": now,
                "discharged_by_role": role,
                "discharge_reason": body.review_comment or body.override_reason,
            })
    return state


def _review_retry(case_uid, body, ctx, current, review, payload_hash, actor_hash):
    """Reapply an authorized, persisted review only to its original revision."""
    from app.storage.case_state_repository import has_applied_review

    if review.case_uid != case_uid or review.action_actor_sha256 != actor_hash:
        raise HTTPException(409, "action_id was already used for another clinical action")
    if review.action_payload_sha256 != payload_hash:
        raise HTTPException(409, "action_id was already used with a different clinical action")
    _require_action_permission(
        ctx, _REVIEW_STATUS_PERMISSION[body.review_status], body.review_status.lower(), case_uid=case_uid,
    )
    if review.base_state_revision is None or not review.workflow_state_update:
        raise HTTPException(503, "The recorded review lacks recovery evidence.")
    base = review.base_state_revision
    revision = _state_revision(current)
    if current.get("last_review_id") == review.review_id and revision >= base + 1:
        if _patient_data_mode() and revision == base + 1 and not has_applied_review(
            _case_state_path(), case_uid=case_uid, review_id=review.review_id, revision=revision,
        ):
            # The durable point update may have committed before its audit row.
            # Both writes are keyed, so replaying this exact revision is safe.
            current = _append_workflow_state(current)
    elif revision == base and current.get("latest_workflow_run_id") == review.workflow_run_id:
        current = _append_workflow_state(_merge_workflow_state(current, dict(review.workflow_state_update)))
    elif not has_applied_review(
        _case_state_path(), case_uid=case_uid, review_id=review.review_id, revision=base + 1,
    ):
        raise HTTPException(409, "The recorded review could not be applied because the workflow has advanced.")
    return {
        "review_id": review.review_id,
        "case_uid": case_uid,
        "status": "already_recorded",
        "workflow_state": current,
    }


@router.post("/cases/{case_uid}/reviews")
@_serialized_case_transition
def submit_review(case_uid: str, body: ReviewBody,
                  ctx: AuthContext = Depends(requires(authz.PERM_VIEW_CASE, "submit_review_identity"))):
    rc = _resolve_or_404(case_uid)
    # Reviewer identity comes from the AUTHENTICATED context, never the client.
    from app.schemas.review import HumanReviewRecord
    from app.storage.human_review_repository import append_human_review, read_review_for_action
    from app.config import settings
    from datetime import datetime, timezone
    from uuid import uuid4

    status = (body.review_status or "").upper()
    # A reason is required only for a genuine override or an explicitly uncertain
    # decision (item C). "Request more information" is a routing action, not an
    # override, so it does not require an override reason.
    override_like = (
        bool(body.clinician_override)
        or status in ("OVERRIDDEN", "OVERRIDE", "UNCERTAIN", "OVERRIDE_REQUIRED")
    )
    if override_like and not body.override_reason:
        raise HTTPException(status_code=422,
                            detail="override_reason is required for an override/uncertain decision")
    previous_state = _latest_workflow_state(rc.case_uid)
    action_id = str(body.action_id or "").strip()
    action_payload = body.model_dump(mode="json", exclude={"action_id"})
    action_payload_hash = hashlib.sha256(
        json.dumps(action_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    review_path = settings.processed_dir / "human_reviews.jsonl"
    review_id = str(uuid4())
    action_actor_hash = None
    if action_id:
        # Case-scoped deterministic identity also gives durable storage a point
        # lookup after a request fails between evidence and state writes.
        review_id = "review-" + hashlib.sha256(f"{rc.case_uid}/{action_id}".encode("utf-8")).hexdigest()
        actor = [getattr(ctx, "source", None), getattr(ctx, "user_id", None)]
        if getattr(ctx, "is_demo_stub", False):
            actor.append(sorted(_ctx_role_set(ctx)))
        action_actor_hash = hashlib.sha256(json.dumps(actor).encode("utf-8")).hexdigest()
        persisted_review = read_review_for_action(
            review_path, review_id=review_id, case_uid=rc.case_uid, action_id=action_id,
        )
        if persisted_review and persisted_review.action_payload_sha256:
            return _review_retry(
                rc.case_uid, body, ctx, previous_state, persisted_review, action_payload_hash, action_actor_hash,
            )
        if persisted_review and (
            persisted_review.review_id != previous_state.get("last_review_id")
            or action_id != previous_state.get("last_action_id")
        ):
            raise HTTPException(409, "This legacy action_id is already recorded against an earlier case state.")
    if action_id and action_id == str(previous_state.get("last_action_id") or ""):
        # Legacy records predate the review journal fields. Verify stored actor
        # and action permission before returning their existing response.
        _require_action_permission(
            ctx, _REVIEW_STATUS_PERMISSION[status], status.lower(), case_uid=rc.case_uid,
        )
        if not previous_state.get("actor_user_id") or previous_state["actor_user_id"] != getattr(ctx, "user_id", None):
            raise HTTPException(409, "action_id was already used for another clinical action")
        if action_payload_hash != str(previous_state.get("last_action_payload_hash") or ""):
            raise HTTPException(
                status_code=409,
                detail="action_id was already used with a different clinical action",
            )
        existing_review_id = str(previous_state.get("last_review_id") or "")
        if existing_review_id:
            return {
                "review_id": existing_review_id,
                "case_uid": rc.case_uid,
                "status": "already_recorded",
                "workflow_state": previous_state,
            }
    _require_review_action_authorised(
        status, ctx, previous_state, case_uid=rc.case_uid,
    )
    if _is_case_closed(previous_state):
        raise HTTPException(
            status_code=409,
            detail="case is discharged/closed and cannot receive further clinical workflow actions",
        )
    expected_run_id = str(previous_state.get("latest_workflow_run_id") or "").strip()
    supplied_run_id = str(body.workflow_run_id or "").strip()
    if not supplied_run_id:
        raise HTTPException(
            status_code=422,
            detail="workflow_run_id is required so the action is linked to the exact assessment reviewed",
        )
    if not expected_run_id or supplied_run_id != expected_run_id:
        raise HTTPException(
            status_code=409,
            detail="workflow_run_id is stale, unknown, or belongs to a different current assessment",
        )
    if (
        status in {"ACCEPTED_AS_PRESENTED", "OVERRIDDEN"}
        and str(previous_state.get("decision_finalized_workflow_run_id") or "") == supplied_run_id
    ):
        raise HTTPException(
            status_code=409,
            detail="the current assessment already has a final triage decision",
        )
    if status in _ESCALATION_REQUEST_STATUSES and _active_escalation_exists(previous_state):
        raise HTTPException(
            status_code=409,
            detail="an escalation is already active for the current case",
        )
    system_acuity = _acuity_from_text(previous_state.get("latest_system_acuity"))
    trusted_system_prediction = previous_state.get("latest_system_prediction")
    final_acuity = body.final_clinician_acuity
    completion_status = None
    if status == "ACCEPTED_AS_PRESENTED":
        if body.clinician_override or body.override_reason:
            raise HTTPException(422, "Use the override action to assign a different acuity.")
        from app.constants import DATASET_SOURCE
        if rc.source_dataset == DATASET_SOURCE:
            linked = _saved_current_assessment(rc, previous_state)
            if linked is None:
                raise HTTPException(409, "The saved assessment is out of date. Reassess the case before confirming.")
            mts_trace = linked.get("mts_assessment") or {}
            completion_status = mts_trace.get("status", "awaiting_nurse_checklist")
            complete = mts_trace.get("assessment_complete", completion_status == "research_category_requires_clinician_review")
            if not complete and len((body.assessment_exception_reason or "").strip()) < 5:
                raise HTTPException(422, "MTS assessment is pending input. Resolve the outstanding findings or record an assessment exception reason (at least 5 characters). Urgent escalation remains available.")
            system_acuity = _acuity_from_text(linked.get("final_acuity"))
            trusted_system_prediction = linked.get("final_category") or (
                f"Acuity {system_acuity}" if system_acuity is not None else None
            )
        if system_acuity is None:
            raise HTTPException(status_code=409, detail="the linked assessment has no usable system acuity")
        final_acuity = system_acuity
        trusted_system_prediction = trusted_system_prediction or f"Acuity {system_acuity}"
    elif status == "OVERRIDDEN":
        if final_acuity is None:
            final_acuity = _acuity_from_text(body.clinician_override or body.clinician_decision)
        if final_acuity is None:
            raise HTTPException(status_code=422, detail="final_clinician_acuity (1-5) is required for an override")
        if system_acuity is not None and final_acuity == system_acuity:
            raise HTTPException(status_code=422, detail="an override must differ from the linked system acuity")
    elif status == "ESCALATION_RESOLVED" and final_acuity is None:
        final_acuity = _acuity_from_text(body.clinician_decision)
        if final_acuity is None:
            raise HTTPException(status_code=422, detail="final_clinician_acuity (1-5) is required to resolve an escalation")
    if status in _ESCALATION_CONFIRM_STATUSES:
        if _escalation_confirmed_state(previous_state):
            raise HTTPException(
                status_code=409,
                detail="escalation is already confirmed for this case",
            )
        if not _requested_escalation_exists(previous_state):
            raise HTTPException(
                status_code=409,
                detail="no requested escalation exists for this case",
            )
        if not (body.review_comment or body.override_reason):
            raise HTTPException(
                status_code=422,
                detail="a confirmation/resolution note is required for escalation workflow actions",
            )
    if status in _ESCALATION_CLOSE_STATUSES:
        if _escalation_terminal_state(previous_state):
            raise HTTPException(
                status_code=409,
                detail="escalation is already resolved/closed for this case",
            )
        if not _active_escalation_exists(previous_state):
            raise HTTPException(
                status_code=409,
                detail="no active escalation exists for this case",
            )
        if not (body.review_comment or body.override_reason):
            raise HTTPException(
                status_code=422,
                detail="a confirmation/resolution note is required for escalation workflow actions",
            )

    doctor_changed_model_acuity = (
        status == "ESCALATION_RESOLVED"
        and system_acuity is not None
        and final_acuity is not None
        and final_acuity != system_acuity
    )
    effective_override_reason = body.override_reason
    if status == "ESCALATION_RESOLVED" and not doctor_changed_model_acuity:
        effective_override_reason = None
    if doctor_changed_model_acuity and not effective_override_reason:
        # The escalation-resolution note is already mandatory and is the ED
        # Doctor's reason for changing the linked model acuity. Store it in the
        # structured override field as well so monitoring/export counts and
        # provenance do not silently omit doctor-made changes.
        effective_override_reason = body.review_comment

    rec = HumanReviewRecord(
        review_id=review_id,
        action_id=action_id or None,
        action_payload_sha256=action_payload_hash if action_id else None,
        action_actor_sha256=action_actor_hash,
        base_state_revision=_state_revision(previous_state),
        workflow_run_id=supplied_run_id,
        stay_id=rc.stay_id,                       # redacted before persistence
        source_dataset=rc.source_dataset,
        case_uid=rc.case_uid,
        reviewer_user_id=getattr(ctx, "user_id", None),
        reviewer_display_name=(
            getattr(ctx, "display_name", None) or getattr(ctx, "user_id", None)
        ),
        # False for demo personas: X-Demo-Role/X-Demo-User are client-supplied
        # presentation identities, not authenticated proof of who acted.
        reviewer_identity_verified=bool(getattr(ctx, "authenticated", False))
        and not bool(getattr(ctx, "is_demo_stub", False)),
        reviewer_email_or_pseudonym=getattr(ctx, "email", None) or getattr(ctx, "user_id", None),
        reviewer_roles=list(getattr(ctx, "roles", []) or []),
        auth_source=getattr(ctx, "source", None),
        reviewer_role=_primary_role(ctx, _REVIEW_STATUS_PERMISSION[status]),
        review_status=body.review_status,
        review_comment=body.review_comment,
        system_prediction=(
            str(trusted_system_prediction) if trusted_system_prediction is not None
            else (f"Acuity {system_acuity}" if system_acuity is not None else None)
        ),
        clinician_decision=(str(trusted_system_prediction) if status == "ACCEPTED_AS_PRESENTED"
                            else body.clinician_decision),
        clinician_override=body.clinician_override,
        override_reason=effective_override_reason,
        previous_acuity=system_acuity,
        assessment_exception_reason=body.assessment_exception_reason,
        assessment_completion_status=completion_status,
        final_clinician_acuity=final_acuity,
        action_type=status.lower(),
        created_at_utc=datetime.now(timezone.utc).isoformat(),
    )
    trusted_body = body.model_copy(update={
        "system_prediction": rec.system_prediction,
        "final_clinician_acuity": final_acuity,
        "override_reason": effective_override_reason,
    })
    state_update = _review_workflow_state(rc, trusted_body, ctx)
    state_update.update({
        "last_action_id": action_id,
        "last_action_payload_hash": action_payload_hash,
        "last_review_id": rec.review_id,
        "assessment_exception_reason": body.assessment_exception_reason,
        "assessment_completion_status": completion_status,
    })
    if status in {"ACCEPTED_AS_PRESENTED", "OVERRIDDEN", "ESCALATION_RESOLVED"}:
        state_update["decision_finalized_workflow_run_id"] = supplied_run_id
    rec.workflow_state_update = dict(state_update)
    # Save the authorized transition with the review first. A retry can finish
    # projecting this exact event instead of creating a second review.
    append_human_review(review_path, rec)
    workflow_state = _append_workflow_state(
        _merge_workflow_state(previous_state, state_update)
    )
    return {
        "review_id": rec.review_id,
        "case_uid": rc.case_uid,
        "status": "recorded",
        "workflow_state": workflow_state,
    }


# key -> (min, max) inclusive plausible ranges for triage-time vitals.
_ALLOWED_FOLLOWUP_VITALS = {
    # Lower bounds are plausible-but-survivable minimums: a recorded 0 for a
    # perfusing vital is missing/erroneous data, not an observation, and must be
    # rejected rather than persisted and fed to the model. Ranges stay wide
    # enough for genuine peri-arrest physiology (HR 20, SBP 40, SpO2 40).
    "heartrate": (10.0, 350.0),
    "resprate": (2.0, 120.0),
    "o2sat": (20.0, 100.0),
    "sbp": (20.0, 400.0),
    "dbp": (10.0, 300.0),
    "temperature": (50.0, 115.0),   # Fahrenheit range (MIMIC default unit)
    "pain": (0.0, 10.0),            # 0 = no pain is a valid observation
}
class InformationResponseBody(BaseModel):
    field: str = Field(min_length=1, max_length=120)
    status: Literal["provided", "unavailable"]
    note: str = Field(min_length=1, max_length=500)

    @field_validator("field", "note")
    @classmethod
    def _checked_text(cls, value: str) -> str:
        from app.security.redaction import redact_text
        value = redact_text(value.strip())
        if not value:
            raise ValueError("Record a result or a reason.")
        return value


class FollowupBody(BaseModel):
    # A follow-up reruns the case with updated TRIAGE-TIME vitals to compare
    # acuity. Only an allow-list of vital keys is accepted, each numeric and
    # within a plausible physiological range; unknown keys or out-of-range values
    # are rejected rather than blindly merged onto the case.
    updated_vitals: Dict[str, Any] = Field(default_factory=dict)
    updated_temperature_unit: Literal["C", "F"] | None = None
    expected_observations_at: Optional[str] = Field(default=None, max_length=80)
    updated_complaint: Optional[str] = Field(default=None, max_length=240)
    updated_model_complaint_category: Optional[str] = Field(default=None, max_length=90)
    updated_context: Optional[str] = Field(default=None, max_length=1000)
    information_request_at: Optional[str] = Field(default=None, max_length=80)
    information_responses: list[InformationResponseBody] = Field(default_factory=list, max_length=20)
    scan_uploads: list[Dict[str, Any]] = Field(default_factory=list)

    @field_validator("information_responses")
    @classmethod
    def _unique_responses(cls, value: list[InformationResponseBody]) -> list[InformationResponseBody]:
        if len({item.field for item in value}) != len(value):
            raise ValueError("Record each requested item once.")
        return value

    @model_validator(mode="after")
    def _validate_updated_vitals(self):
        if self.updated_temperature_unit is not None and "temperature" not in self.updated_vitals:
            raise ValueError("A temperature unit requires a temperature measurement.")
        clean: Dict[str, Any] = {}
        for key, value in self.updated_vitals.items():
            if key not in _ALLOWED_FOLLOWUP_VITALS:
                raise ValueError(
                    f"Unknown vital '{key}'. Allowed: {sorted(_ALLOWED_FOLLOWUP_VITALS)}")
            if isinstance(value, bool):
                raise ValueError(f"Vital '{key}' must be a measurement, not a Boolean")
            try:
                num = float(value)
            except (TypeError, ValueError):
                raise ValueError(f"Vital '{key}' must be numeric, got {value!r}")
            lo, hi = _ALLOWED_FOLLOWUP_VITALS[key]
            scale = ""
            if key == "temperature":
                scale = f" °{self.temperature_unit}"
                if self.temperature_unit == "C":
                    lo, hi = (lo - 32) * 5 / 9, (hi - 32) * 5 / 9
            if not (lo <= num <= hi):
                raise ValueError(
                    f"Vital '{key}'={num} out of plausible range [{lo:.4g}, {hi:.4g}]{scale}")
            clean[key] = num
        self.updated_vitals = clean
        return self

    @property
    def temperature_unit(self) -> Literal["C", "F"]:
        # Existing callers without a unit submit Fahrenheit.
        return self.updated_temperature_unit or "F"

    @field_validator("updated_complaint", "updated_context")
    @classmethod
    def _validate_followup_text(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        text = str(v).strip()
        return text or None

    @field_validator("updated_model_complaint_category")
    @classmethod
    def _validate_model_category(cls, value: Optional[str]) -> Optional[str]:
        from ml_training.uhl_synthetic.serving import resolve_uhl_presenting_complaint
        return resolve_uhl_presenting_complaint(value) if value else None

    @property
    def model_category_supplied(self) -> bool:
        return "updated_model_complaint_category" in self.model_fields_set

    @property
    def complaint_update(self) -> bool:
        return bool(self.updated_complaint) or self.model_category_supplied

    @field_validator("scan_uploads")
    @classmethod
    def _validate_scan_uploads(cls, v: list[Dict[str, Any]]) -> list[Dict[str, Any]]:
        if not v:
            return []
        if len(v) > 5:
            raise ValueError("At most 5 supporting scan/image metadata entries are accepted.")
        out = []
        for item in v:
            if not isinstance(item, dict):
                raise ValueError("Each scan upload entry must be metadata object.")
            filename = str(item.get("filename") or "").split("/")[-1].split("\\")[-1].strip()[:128]
            if not filename:
                raise ValueError(
                    "scan upload metadata requires a non-empty filename.")
            clean = {
                "upload_id": str(item.get("upload_id") or "")[:64],
                "filename": filename,
                "content_type": str(item.get("content_type") or "")[:100],
                "size_bytes": item.get("size_bytes"),
                "sha256": str(item.get("sha256") or "")[:128],
                "storage_ref": str(item.get("storage_ref") or "")[:240],
                "analysis_status": str(
                    item.get("analysis_status") or "metadata_recorded_pending_multimodal_analysis"
                )[:100],
                "bytes_stored": bool(item.get("bytes_stored") is True),
            }
            if not clean["upload_id"]:
                clean.pop("upload_id")
            if not clean["storage_ref"]:
                clean.pop("storage_ref")
            if clean["size_bytes"] is not None:
                try:
                    size = int(clean["size_bytes"])
                except (TypeError, ValueError):
                    raise ValueError("scan upload size_bytes must be numeric.")
                if size < 0 or size > MAX_SUPPORTING_BYTES:
                    raise ValueError("scan upload metadata exceeds 50MB per file limit.")
                clean["size_bytes"] = size
            out.append(clean)
        return out


class FollowupExplanationBody(FollowupBody):
    question: Optional[str] = None


def _run_followup_workflows(
    rc,
    updated_vitals: Dict[str, Any],
    updated_complaint: Optional[str] = None,
    *,
    updated_model_complaint_category: Optional[str] = None,
    model_category_supplied: bool = False,
    updated_temperature_unit: Literal["C", "F"] = "F",
):
    previous_state = _latest_workflow_state(rc.case_uid)
    base_case_dict = _case_dict_with_workflow_updates(rc.case, previous_state)
    new_case_dict = dict(base_case_dict)
    triage = dict(new_case_dict.get("triage") or {})
    if updated_vitals:
        # The triage model types `pain` as a string (MIMIC stores it as text),
        # but the followup validator normalises it to a number. Coerce it back
        # to a string when merging so rebuilding EDTriageCase does not fail on a
        # pain-inclusive reassessment.
        merged_vitals = dict(updated_vitals)
        if "pain" in merged_vitals and merged_vitals["pain"] is not None:
            pain_val = merged_vitals["pain"]
            merged_vitals["pain"] = str(int(pain_val)) if float(pain_val).is_integer() else str(pain_val)
        triage.update(merged_vitals)
        if "temperature" in merged_vitals:
            triage["temperature_unit"] = updated_temperature_unit
    if updated_complaint:
        triage["chiefcomplaint"] = updated_complaint
    if updated_complaint or model_category_supplied:
        triage["model_complaint_category"] = updated_model_complaint_category
        from ml_training.uhl_synthetic.serving import UhlServingContractError, uhl_complaint_input
        try:
            uhl_complaint_input(triage.get("chiefcomplaint"), updated_model_complaint_category)
        except UhlServingContractError as exc:
            raise HTTPException(422, str(exc)) from exc
    if {"sbp", "dbp"} <= updated_vitals.keys() and updated_vitals["dbp"] > updated_vitals["sbp"]:
        raise HTTPException(422, "Diastolic blood pressure must be at or below systolic blood pressure.")
    if updated_vitals or updated_complaint or model_category_supplied:
        # A structured change supersedes the earlier checklist. The new
        # assessment and the persisted case must agree on which evidence is current.
        for field in ("mts_checklist", "mts_checklist_revision", "mts_observation_provenance", "mts_recording_metadata"):
            new_case_dict.pop(field, None)
    new_case_dict["triage"] = triage
    with tool_execution("reassessment_baseline", case_uid=rc.case_uid):
        prev_result = run_workflow(EDTriageCase(**base_case_dict), include_llm_explanation=False)
    new_result = run_workflow(EDTriageCase(**new_case_dict), include_llm_explanation=False)
    from app.services.observation_update import changed_vital_summary
    return prev_result, new_result, changed_vital_summary(
        base_case_dict.get("triage") or {}, updated_vitals, new_temperature_unit=updated_temperature_unit,
    )


def _followup_input_arguments(body: FollowupBody) -> dict:
    arguments = {}
    if body.model_category_supplied:
        arguments.update(updated_model_complaint_category=body.updated_model_complaint_category,
                         model_category_supplied=True)
    if body.updated_temperature_unit is not None:
        arguments["updated_temperature_unit"] = body.temperature_unit
    return arguments


def _final_acuity_from_workflow(result) -> Any:
    faa = result.model_dump(mode="json").get("final_acuity_assessment") or {}
    return faa.get("final_acuity")


@router.post("/cases/{case_uid}/supporting-uploads")
async def upload_supporting_scan(
    case_uid: str,
    request: Request,
    file: UploadFile = File(...),
    ctx: AuthContext = Depends(requires(
        authz.PERM_PROVIDE_REQUESTED_INFORMATION, "upload_supporting_scan"
    )),
):
    if ROLE_TRIAGE_NURSE not in _ctx_role_set(ctx):
        raise HTTPException(403, "The Triage Nurse attaches supporting files.")
    _require_supporting_file_profile(request, ctx)
    rc = _resolve_or_404(case_uid)
    previous_state = _latest_workflow_state(rc.case_uid)
    if _is_case_closed(previous_state):
        raise HTTPException(
            status_code=409,
            detail="case is discharged/closed and cannot receive supporting files",
        )
    try:
        with tool_execution("upload_supporting_file", case_uid=rc.case_uid,
                            workflow_run_id=previous_state.get("latest_workflow_run_id")):
            async with observe_async_tool("supporting_files.store") as receipt:
                stored = await run_in_threadpool(
                    store_supporting_file, rc.case_uid, file.file, file.filename or "",
                    (file.content_type or "application/octet-stream").lower(),
                )
                receipt["attachment_ref"] = stored["upload_id"]
                return stored
    except InvalidSupportingFile as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
    finally:
        await file.close()


def _require_supporting_file_profile(request: Request, ctx: AuthContext):
    if _patient_data_mode():
        raise HTTPException(503, "Supporting files require durable clinical storage in patient-data mode.")
    if not supporting_file_handoff_available(ctx, request.client.host if request.client else None):
        raise HTTPException(403, "Hosted file handoff requires verified staff sign-in.")


def _supporting_file_access(case_uid: str, request: Request, ctx: AuthContext):
    roles = _ctx_role_set(ctx)
    can_record = ROLE_TRIAGE_NURSE in roles and authz.has_permission(ctx, authz.PERM_PROVIDE_REQUESTED_INFORMATION)
    can_review = ROLE_ED_DOCTOR in roles and authz.has_permission(ctx, authz.PERM_REVIEW_ESCALATION)
    if not (can_record or can_review):
        raise HTTPException(403, "Supporting files are restricted to clinical handoff.")
    _require_supporting_file_profile(request, ctx)
    rc = _resolve_or_404(case_uid)
    state = _latest_workflow_state(rc.case_uid)
    if not can_record and (not _active_escalation_exists(state)
                           or state.get("escalation_target_role") not in {None, "", "ed_doctor"}):
        raise HTTPException(404, "No supporting file handoff for this case.")
    return rc.case_uid, state


@router.get("/cases/{case_uid}/supporting-uploads")
def list_supporting_files(
    case_uid: str, request: Request, response: Response,
    ctx: AuthContext = Depends(requires(authz.PERM_VIEW_CLINICAL_CONTENT, "list_supporting_files")),
):
    canonical_uid, state = _supporting_file_access(case_uid, request, ctx)
    attached = attached_supporting_file_ids(state)
    files = []
    for upload_id in attached:
        stored = stored_supporting_file(canonical_uid, upload_id)
        if stored:
            files.append(public_supporting_file(stored[0]))
    response.headers["Cache-Control"] = "private, no-store"
    return {"files": files, "unavailable_count": len(attached) - len(files)}


@router.get("/cases/{case_uid}/supporting-uploads/{upload_id}")
def download_supporting_file(
    case_uid: str, upload_id: str, request: Request,
    ctx: AuthContext = Depends(requires(authz.PERM_VIEW_CLINICAL_CONTENT, "download_supporting_file")),
):
    canonical_uid, state = _supporting_file_access(case_uid, request, ctx)
    with tool_execution("consultant_file_handoff", case_uid=canonical_uid,
                        workflow_run_id=state.get("latest_workflow_run_id")):
        with observe_tool("supporting_files.download") as receipt:
            stored = (stored_supporting_file(canonical_uid, upload_id)
                      if upload_id in attached_supporting_file_ids(state) else None)
            if not stored:
                raise HTTPException(404, "The file is unavailable for this case.")
            record, path = stored
            try:
                with path.open("rb") as file:
                    digest = hashlib.file_digest(file, "sha256").hexdigest()
            except OSError as exc:
                raise HTTPException(503, "The supporting file could not be read.") from exc
            if digest != record.get("sha256"):
                raise HTTPException(503, "The supporting file could not be verified.")
            receipt.update(status="verified_for_download", attachment_ref=upload_id)
            return FileResponse(path, filename=record["filename"], media_type="application/octet-stream",
                                headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


def _verify_followup_uploads(case_uid: str, uploads: list[dict]) -> list[dict]:
    verified = []
    for item in uploads:
        if item["bytes_stored"]:
            stored = stored_supporting_file(case_uid, item.get("upload_id", ""))
            if not stored:
                raise HTTPException(422, "A supporting upload could not be verified for this case.")
            verified.append(stored[0])
        else:
            # Retain historical metadata-only follow-ups without creating a download.
            verified.append({key: value for key, value in item.items()
                             if key in {"filename", "content_type", "size_bytes", "bytes_stored"}} | {
                                 "analysis_status": "metadata_recorded_pending_multimodal_analysis",
                             })
    return verified


@router.post("/cases/{case_uid}/followups")
@_serialized_case_transition
def followup_case(case_uid: str, body: FollowupBody, request: Request,
                  ctx: AuthContext = Depends(requires(authz.PERM_VIEW_CASE, "followup_case_identity"))):
    from app.services.information_request import (
        InformationRequestConflict, information_response_transition, validate_request_responses,
    )
    if body.updated_vitals:
        _require_action_permission(ctx, authz.PERM_UPDATE_VITALS, "update_vitals", case_uid=case_uid)
    if body.scan_uploads or body.complaint_update or body.updated_context or body.information_responses:
        _require_action_permission(
            ctx,
            authz.PERM_PROVIDE_REQUESTED_INFORMATION,
            "provide_requested_information",
            case_uid=case_uid,
        )
    rc = _resolve_or_404(case_uid)
    previous_state = _latest_workflow_state(rc.case_uid)
    if _is_case_closed(previous_state):
        raise HTTPException(
            status_code=409,
            detail="case is discharged/closed and cannot be reassessed",
        )
    if ("expected_observations_at" in body.model_fields_set
            and body.expected_observations_at != previous_state.get("latest_triage_updates_at")):
        raise HTTPException(409, "The case observations changed. Reload the case before recording results.")
    responses = [item.model_dump(mode="json") for item in body.information_responses]
    try:
        validate_request_responses(previous_state, body.information_request_at, responses)
    except InformationRequestConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    if not (body.updated_vitals or body.complaint_update or body.updated_context or body.scan_uploads or responses):
        raise HTTPException(
            status_code=422,
            detail="Provide updated vitals, complaint/context, or scan metadata for reassessment.",
        )
    if body.scan_uploads:
        if any(item["bytes_stored"] for item in body.scan_uploads):
            if ROLE_TRIAGE_NURSE not in _ctx_role_set(ctx):
                raise HTTPException(403, "The Triage Nurse attaches supporting files.")
            _require_supporting_file_profile(request, ctx)
        body.scan_uploads = _verify_followup_uploads(rc.case_uid, body.scan_uploads)
    new_workflow_run_id = str(uuid.uuid4())
    with tool_execution("reassessment", case_uid=rc.case_uid, workflow_run_id=new_workflow_run_id):
        prev_result, new_result, changed_vitals = _run_followup_workflows(
            rc, body.updated_vitals, body.updated_complaint, **_followup_input_arguments(body))
    prev_a, new_a = (
        _final_acuity_from_workflow(prev_result),
        _final_acuity_from_workflow(new_result),
    )
    # The automatic recomputation caused by new observations is a real model
    # assessment. Persist its exact UHL input row and make it the current linked
    # run, otherwise the next Triage Nurse or ED Consultant action would be attached
    # to the stale pre-observation assessment.
    import uuid as _uuid
    from datetime import datetime, timezone
    from app.config import settings as _settings
    from app.schemas.workflow_run import build_workflow_run_record, case_intake_scope
    from app.storage.workflow_run_repository import append_workflow_run

    now = datetime.now(timezone.utc).isoformat()
    request_update, response_entries = information_response_transition(
        previous_state, ctx=ctx, now=now, explicit=responses,
        measured=body.updated_vitals, run_id=new_workflow_run_id,
    )
    new_run_record = build_workflow_run_record(
        new_result, new_workflow_run_id, now, ctx=ctx,
    )
    new_run_record.intake_scope = case_intake_scope(rc.case)
    observation_permission = authz.PERM_UPDATE_VITALS if body.updated_vitals else authz.PERM_PROVIDE_REQUESTED_INFORMATION
    actor_role = _primary_role(ctx, observation_permission)
    _attribute_automatic_assessment(new_run_record, ctx, "automatic_followup_after_observations",
                                    "ALTER automatic reassessment", observation_permission)
    try:
        append_workflow_run(
            _settings.processed_dir / "workflow_runs.jsonl", new_run_record,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="Updated observations could not be linked to a durable assessment record.",
        ) from exc
    from app.api import safe_dto
    changed_fields = list(body.updated_vitals.keys())
    if body.updated_complaint:
        changed_fields.append("chiefcomplaint")
    if body.model_category_supplied:
        changed_fields.append("model_complaint_category")
    if body.updated_context:
        changed_fields.append("clinician_supplied_context")
    if response_entries:
        changed_fields.append("information_responses")
    if body.scan_uploads:
        changed_fields.append("supporting_scan_metadata")
    out = safe_dto.safe_followup_response(
        rc.case_uid,
        prev_a,
        new_a,
        changed_fields=changed_fields,
        changed_vitals=changed_vitals,
    )
    # Be explicit about what actually drove the recomputation. The deterministic
    # rules engine and ML model operate on structured triage fields (vitals,
    # complaint); free-text clinical context and scan metadata are RECORDED with
    # the case but do not themselves recompute the acuity. Say so, so a
    # context-only submission is not mistaken for a vitals-driven reassessment.
    recomputed = bool(body.updated_vitals) or body.complaint_update
    out["additional_information"] = {
        "updated_complaint_supplied": bool(body.updated_complaint),
        "updated_model_complaint_category_supplied": body.model_category_supplied,
        "updated_context_supplied": bool(body.updated_context),
        "information_response_count": len(response_entries),
        "information_request_complete": bool(request_update.get("information_response_received_at")),
        "scan_upload_count": len(body.scan_uploads),
        "scan_analysis_status": (
            "metadata_recorded_pending_multimodal_analysis" if body.scan_uploads else None
        ),
        "acuity_recomputed_from_structured_inputs": recomputed,
        "context_and_scan_are_recorded_not_scored": bool(
            body.updated_context or body.scan_uploads or responses
        ),
        "reassessment_note": (
            "Acuity recomputed from updated vitals/complaint."
            if recomputed
            else "Supporting observations or test results were recorded. The displayed acuity uses the current structured triage inputs."
        ),
    }
    safe_dto.assert_no_raw_identifiers(out)
    workflow_state = None
    # Persist a rerun audit record (redacted, guarded, fail-closed).
    try:
        from app.schemas.rerun import (
            ScanUploadMetadata,
            WorkflowRerunRecord,
            VitalChange,
            compute_movement,
        )
        from app.storage.rerun_repository import append_rerun
        base_case_dict = _case_dict_with_workflow_updates(rc.case, previous_state)
        base_triage = base_case_dict.get("triage") or {}
        changed = [VitalChange(**vital) for vital in changed_vitals]
        _rec = WorkflowRerunRecord(
            rerun_id=str(_uuid.uuid4()),
            timestamp_utc=now,
            case_uid=rc.case_uid, source_dataset=rc.source_dataset, stay_id=rc.stay_id,
            workflow_run_id=new_workflow_run_id,
            previous_final_acuity=prev_a, new_final_acuity=new_a,
            previous_category=None, new_category=None,
            changed_vitals=changed,
            changed_fields=changed_fields,
            previous_chiefcomplaint=base_triage.get("chiefcomplaint"),
            new_chiefcomplaint=body.updated_complaint,
            previous_model_complaint_category=base_triage.get("model_complaint_category"),
            new_model_complaint_category=body.updated_model_complaint_category if body.complaint_update else base_triage.get("model_complaint_category"),
            updated_context=body.updated_context,
            information_responses=response_entries,
            scan_uploads=[ScanUploadMetadata(**item) for item in body.scan_uploads],
            movement=compute_movement(prev_a, new_a),
            reason=out["change"],
            performed_by_user_id=getattr(ctx, "user_id", None),
            performed_by_display_name=(
                getattr(ctx, "display_name", None) or getattr(ctx, "user_id", None)
            ),
            performed_by_role=actor_role,
            performed_by_identity_verified=bool(getattr(ctx, "authenticated", False))
            and not bool(getattr(ctx, "is_demo_stub", False)),
            auth_source=getattr(ctx, "source", None))
        append_rerun(_settings.processed_dir / "workflow_reruns.jsonl", _rec)
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="Updated observations could not be linked to the reassessment history. Try again.",
        ) from exc
    advisory_deteriorated = out.get("change_direction") == "escalation"
    reassessment_target = str(previous_state.get("requesting_role") or "").strip()
    if reassessment_target not in {"triage_nurse", "ed_doctor"}:
        reassessment_target = (
            "ed_doctor" if _active_escalation_exists(previous_state) else "triage_nurse"
        )
    workflow_state_payload = {
        "case_uid": rc.case_uid,
        "source_dataset": rc.source_dataset,
        "updated_at_utc": now,
        "last_action": "FOLLOWUP_REASSESSMENT",
        "review_status": (
            "reassessment_complete_escalation_still_active"
            if _active_escalation_exists(previous_state)
            else "reassessment_complete"
        ),
        "latest_workflow_run_id": new_workflow_run_id,
        "latest_assessment_at": now,
        "latest_system_acuity": new_run_record.final_acuity or new_run_record.predicted_mimic_acuity,
        "latest_system_prediction": (
            f"Acuity {new_run_record.final_acuity or new_run_record.predicted_mimic_acuity}"
            if (new_run_record.final_acuity or new_run_record.predicted_mimic_acuity) is not None
            else None
        ),
        "latest_model_version": new_run_record.model_version,
        "latest_model_sha256": new_run_record.model_sha256,
        "mts_checklist_requires_assessment": False,
        "assessment_run_by_role": "system",
        "assessment_triggered_by_role": actor_role,
        "assessment_execution_mode": "automatic_followup_after_observations",
        "changed_fields": changed_fields,
        "changed_vitals": changed_vitals,
        "additional_information": out["additional_information"],
        "reassessment_target_role": reassessment_target,
        "advisory_trend": (
            "deteriorating" if advisory_deteriorated
            else "improving" if out.get("change_direction") == "de-escalation"
            else "unchanged"
        ),
        **_actor_identity(ctx),
    }
    previous_case_status = str(previous_state.get("case_status") or "").lower()
    if not _active_escalation_exists(previous_state):
        if previous_case_status == "request_more_info":
            # Keep the request context visible until the reviewing clinician
            # makes the new decision; information_response_received_at below
            # distinguishes supplied from still awaited.
            workflow_state_payload["case_status"] = "request_more_info"
        else:
            workflow_state_payload.update({
                "case_status": "reopened",
                "_reopen_for_reassessment": True,
            })
    latest_triage_updates = dict(previous_state.get("latest_triage_updates") or {})
    if body.updated_vitals:
        latest_triage_updates.update(body.updated_vitals)
        if "temperature" in body.updated_vitals:
            latest_triage_updates["temperature_unit"] = body.temperature_unit
    if body.updated_complaint:
        latest_triage_updates["chiefcomplaint"] = body.updated_complaint
    if body.complaint_update:
        latest_triage_updates["model_complaint_category"] = body.updated_model_complaint_category
    if recomputed:
        workflow_state_payload.update({
            "latest_triage_updates": latest_triage_updates,
            "latest_triage_updates_at": now,
        })
    if body.updated_context:
        from app.security.redaction import redact_text
        workflow_state_payload["supporting_information"] = {
            "note": redact_text(body.updated_context),
            "recorded_at": now,
        }
    attachment_refs = []
    if body.scan_uploads:
        # Keep each verified upload linked when subsequent observations arrive.
        current_ids = set(attached_supporting_file_ids(previous_state))
        existing = [item for item in (previous_state.get("scan_uploads") or [])
                    if isinstance(item, dict) and item.get("upload_id") in current_ids]
        for item in body.scan_uploads:
            upload_id = item.get("upload_id")
            if not upload_id or upload_id not in current_ids:
                existing.append(item)
                if upload_id:
                    current_ids.add(upload_id)
                    attachment_refs.append(upload_id)
        workflow_state_payload["scan_uploads"] = existing
    from app.services.observation_update import observation_transition
    workflow_state_payload.update(observation_transition(previous_state, ctx=ctx, now=now,
        assessed_measurements=body.updated_vitals))
    workflow_state_payload.update(request_update)
    workflow_state = _append_workflow_state(
        _merge_workflow_state(previous_state, workflow_state_payload)
    )
    if attachment_refs:
        with tool_execution("save_supporting_files", case_uid=rc.case_uid, workflow_run_id=new_workflow_run_id):
            for upload_id in attachment_refs:
                with observe_tool("supporting_files.attach") as receipt:
                    receipt.update(status="attached", attachment_ref=upload_id)
    if _active_escalation_exists(workflow_state):
        out.update({
            "escalation_required": True,
            "escalation_status": workflow_state.get("escalation_status"),
            "escalation_state": workflow_state.get("escalation_state"),
            "escalation_target_role": workflow_state.get("escalation_target_role"),
            "escalation_timestamp": workflow_state.get("escalation_timestamp"),
            "escalation_reason": out.get("change_summary"),
            "escalation_evidence": workflow_state.get("escalation_evidence"),
            "workflow_state": workflow_state,
        })
    else:
        out["advisory_deteriorated"] = advisory_deteriorated
        out["workflow_state"] = workflow_state
    out["review_target_role"] = workflow_state.get("reassessment_target_role") or reassessment_target
    if not authz.has_permission(ctx, authz.PERM_REVIEW_AI_PREDICTION):
        # A save permission does not itself grant access to the model evidence.
        for key in (
            "previous_acuity", "previous_manchester_equivalent", "new_acuity",
            "new_manchester_equivalent", "change", "change_direction",
            "change_summary", "advisory_deteriorated", "escalation_reason",
            "escalation_evidence",
        ):
            out.pop(key, None)
        out["workflow_state"] = _workflow_state_for_caller(workflow_state, ctx)
        out["ai_advisory_visible"] = False
        out["result_summary"] = (
            "Observations saved. The automatic reassessment is ready for the "
            + ("ED Consultant." if reassessment_target == "ed_doctor" else "Triage Nurse.")
        )
    else:
        out["ai_advisory_visible"] = True
    safe_dto.assert_no_raw_identifiers(out)
    return out


@router.post("/cases/{case_uid}/vitals/mark-overdue-alert")
@_serialized_case_transition
def mark_overdue_vitals_alert(
    case_uid: str,
    ctx: AuthContext = Depends(
        requires(authz.PERM_ACKNOWLEDGE_OVERDUE_VITALS, "mark_overdue_vitals_alert")
    ),
):
    """Persist creation of an overdue-vitals staff notification once."""
    rc = _resolve_or_404(case_uid)
    previous_state = _latest_workflow_state(rc.case_uid)
    if _is_case_closed(previous_state):
        raise HTTPException(
            status_code=409,
            detail="case is discharged/closed; overdue-vitals notifications are disabled",
        )
    if previous_state.get("overdue_vitals_alert_active"):
        return {
            "case_uid": rc.case_uid,
            "status": "already_active",
            "workflow_state": previous_state,
        }
    now_dt = datetime.now(timezone.utc)
    update, reason, elapsed_minutes = _overdue_vitals_alert_update(
        rc,
        previous_state,
        now_dt=now_dt,
        created_by_role=_primary_role(ctx) or "unknown",
    )
    if reason == "missing_vitals_clock":
        raise HTTPException(
            status_code=422,
            detail=(
                "Cannot create overdue-vitals alert because the backend cannot "
                "verify the last vitals check/update time."
            ),
        )
    if reason == "not_due":
        raise HTTPException(
            status_code=409,
            detail=(
                "Vitals are not yet overdue by the 210-minute backend rule "
                f"(elapsed_minutes={(elapsed_minutes or 0.0):.1f})."
            ),
        )
    if reason == "already_acknowledged_for_current_clock":
        raise HTTPException(
            status_code=409,
            detail=(
                "This overdue-vitals notification has already been acknowledged "
                "for the current vitals clock. It will not be recreated until "
                "vitals are checked or updated."
            ),
        )
    if update is None:
        raise HTTPException(status_code=409, detail=f"overdue-vitals alert not created: {reason}")
    workflow_state = _append_workflow_state(
        _merge_workflow_state(
            previous_state,
            update,
        )
    )
    return {
        "case_uid": rc.case_uid,
        "status": "created",
        "workflow_state": workflow_state,
    }


@router.post("/workflow/overdue-vitals/sweep")
def sweep_overdue_vitals_alerts(
    limit: int = 50000,
    ctx: AuthContext = Depends(
        # The sweep WRITES alert state; a read-only workflow permission
        # (governance auditor) must not be able to mutate cases.
        requires(authz.PERM_ACKNOWLEDGE_OVERDUE_VITALS, "sweep_overdue_vitals_alerts")
    ),
):
    return sweep_overdue_vitals_once(limit=limit)


@router.post("/cases/{case_uid}/vitals/acknowledge-overdue")
def acknowledge_overdue_vitals(
    case_uid: str,
    ctx: AuthContext = Depends(
        requires(authz.PERM_ACKNOWLEDGE_OVERDUE_VITALS, "acknowledge_overdue_vitals")
    ),
):
    """Acknowledge an overdue-vitals notification without mutating triage data.

    Updating vitals via the reassessment endpoint clears the alert clock. This
    endpoint records that responsible staff saw the overdue-vitals notification,
    suppressing duplicate visible alerts until vitals are next updated.
    """
    return acknowledge_overdue_vitals_event(case_uid, expected_reference=None, ctx=ctx)


@_serialized_case_transition
def acknowledge_overdue_vitals_event(
    case_uid: str,
    *,
    expected_reference: str | None,
    durable_target_role: str | None = None,
    ctx: AuthContext,
) -> Dict[str, Any]:
    """Idempotently acknowledge exactly one overdue-vitals event clock."""
    from app.notifications.models import canonical_time_key

    rc = _resolve_or_404(case_uid)
    previous_state = _latest_workflow_state(rc.case_uid)
    if _is_case_closed(previous_state):
        raise HTTPException(
            status_code=409,
            detail="case is discharged/closed; overdue-vitals notifications are disabled",
        )
    clock_dt = _last_vitals_reference_dt(rc, previous_state)
    current_reference = str(
        previous_state.get("overdue_vitals_reference_at")
        or (clock_dt.isoformat() if clock_dt is not None else "")
    ).strip()
    acknowledged_reference = str(
        previous_state.get("overdue_vitals_acknowledged_reference_at") or ""
    ).strip()
    expected = canonical_time_key(expected_reference) if expected_reference else (
        canonical_time_key(current_reference) if current_reference else ""
    )
    durable_due = bool(
        expected_reference
        and clock_dt is not None
        and canonical_time_key(clock_dt) == expected
        and (datetime.now(timezone.utc) - clock_dt).total_seconds()
        >= _OVERDUE_VITALS_MINUTES * 60
    )
    if not previous_state.get("overdue_vitals_alert_active"):
        if expected and acknowledged_reference:
            try:
                if canonical_time_key(acknowledged_reference) == expected:
                    return {
                        "case_uid": rc.case_uid, "status": "acknowledged",
                        "workflow_state": previous_state, "idempotent": True,
                    }
            except (TypeError, ValueError):
                pass
        # A Service Bus schedule can materialise the durable bell item exactly
        # at 210 minutes before the five-minute workflow sweep persists its
        # legacy active flag. The durable route already verified the immutable
        # notification and role; accept that exact, still-current, backend-due
        # clock so the single acknowledgement command remains convergent.
        if not durable_due:
            raise HTTPException(
                status_code=409,
                detail="no active overdue-vitals notification exists for this exact event",
            )
    if not current_reference or canonical_time_key(current_reference) != expected:
        raise HTTPException(
            status_code=409,
            detail="the overdue-vitals event clock changed; refresh notifications and retry",
        )
    # The alert is raised FOR a specific role and acknowledging it clears the
    # alert for everyone. A broadly authorised workflow role could therefore
    # silence a notification addressed to a different role, and the staff member
    # actually responsible would never see it. Enforce the target the sweeper
    # recorded; only clear it if you are who it was raised for.
    target_role = current_notification_target(
        previous_state.get("notification_target_role") or durable_target_role
    )
    actor_role = clinical_attribution_role(ctx, authz.PERM_ACKNOWLEDGE_OVERDUE_VITALS)
    if target_role and actor_role != target_role:
        raise HTTPException(
            status_code=403,
            detail=(
                f"this overdue-vitals notification is assigned to '{target_role}'; "
                f"'{actor_role or 'unknown role'}' cannot acknowledge it"
            ),
        )
    now = _timestamp_utc()
    workflow_state = _append_workflow_state(
        _merge_workflow_state(
            previous_state,
            {
                "case_uid": rc.case_uid,
                "source_dataset": rc.source_dataset,
                "updated_at_utc": now,
                "last_action": "OVERDUE_VITALS_ACKNOWLEDGED",
                "review_status": previous_state.get("review_status")
                or "overdue_vitals_acknowledged",
                "overdue_vitals_alert_active": False,
                "overdue_vitals_acknowledged_at": now,
                "overdue_vitals_acknowledged_by_role": _primary_role(ctx),
                "overdue_vitals_acknowledged_reference_at": (
                    current_reference
                ),
            },
        )
    )
    return {
        "case_uid": rc.case_uid,
        "status": "acknowledged",
        "workflow_state": workflow_state,
        "idempotent": False,
    }


@router.post("/cases/{case_uid}/followups/explanations")
def followup_explain_case(
    case_uid: str,
    body: FollowupExplanationBody,
    ctx: AuthContext = Depends(requires(authz.PERM_ASK_CHATBOT, "followup_explain_case")),
):
    _require_patient_explanation_route_enabled(ctx)
    if not body.updated_vitals and not body.complaint_update:
        raise HTTPException(
            status_code=422,
            detail="updated vitals or an updated complaint is required before follow-up explanation.",
        )
    rc = _resolve_or_404(case_uid)
    from app.api import safe_dto

    with tool_execution("reassessment_preview", case_uid=rc.case_uid):
        prev_result, new_result, changed_vitals = _run_followup_workflows(
            rc, body.updated_vitals, body.updated_complaint, **_followup_input_arguments(body))
    evidence = safe_dto.safe_followup_multiagent_evidence(
        rc.case_uid,
        rc.source_dataset,
        prev_result.model_dump(mode="json"),
        new_result.model_dump(mode="json"),
        changed_fields=(
            list(body.updated_vitals.keys())
            + (["chiefcomplaint"] if body.updated_complaint else [])
            + (["model_complaint_category"] if body.model_category_supplied else [])
        ),
        changed_vitals=changed_vitals,
    )
    safe_dto.assert_no_raw_identifiers(evidence)

    screened_question = (
        body.question.strip()
        if body.question and body.question.strip()
        else "Why did the acuity change or stay the same after the edited vitals?"
    )
    from app.security.agent_gateway import authorise_agent_call
    gate = authorise_agent_call(
        ctx,
        action="followup_explain_case",
        case_uid=rc.case_uid,
        user_text=screened_question,
        evidence=evidence,
    )
    if not gate.allowed:
        if gate.rate_limited:
            raise HTTPException(status_code=429, detail="rate limit exceeded")
        if gate.too_long:
            raise HTTPException(status_code=413, detail="question too long")
        raise HTTPException(status_code=400, detail=f"question blocked: {gate.reason}")

    from app.agents.llm_explanation_agent import run_llm_explanation
    with tool_execution("followup_explanation", case_uid=rc.case_uid):
        explanation = run_llm_explanation(
            gate.minimised_evidence or evidence,
            clinician_question=screened_question,
        )
    out = safe_dto.safe_followup_explanation_response(
        rc.case_uid,
        rc.source_dataset,
        explanation.model_dump(mode="json"),
        evidence,
    )
    safe_dto.assert_no_raw_identifiers(out)
    return out


@router.post("/cases/{case_uid}/followups/multiagent-explanations")
async def followup_multiagent_explain_case(
    case_uid: str,
    body: FollowupExplanationBody,
    ctx: AuthContext = Depends(
        requires(authz.PERM_EXPLAIN_CASE_ACUITY, "followup_multiagent_explain_case")
    ),
):
    _require_multiagent_acuity_explanation_enabled(ctx)
    if not body.updated_vitals and not body.complaint_update:
        raise HTTPException(
            status_code=422,
            detail="updated vitals or an updated complaint is required before follow-up explanation.",
        )
    rc = _resolve_or_404(case_uid)
    from app.api import safe_dto

    with tool_execution("reassessment_preview", case_uid=rc.case_uid):
        prev_result, new_result, changed_vitals = _run_followup_workflows(
            rc, body.updated_vitals, body.updated_complaint, **_followup_input_arguments(body))
    evidence = safe_dto.safe_followup_multiagent_evidence(
        rc.case_uid,
        rc.source_dataset,
        prev_result.model_dump(mode="json"),
        new_result.model_dump(mode="json"),
        changed_fields=(
            list(body.updated_vitals.keys())
            + (["chiefcomplaint"] if body.updated_complaint else [])
            + (["model_complaint_category"] if body.model_category_supplied else [])
        ),
        changed_vitals=changed_vitals,
    )
    safe_dto.assert_no_raw_identifiers(evidence)

    screened_question = (
        body.question.strip()
        if body.question and body.question.strip()
        else "Why did the acuity change or stay the same after the edited vitals?"
    )
    from app.security.agent_gateway import authorise_agent_call
    gate = authorise_agent_call(
        ctx,
        action="followup_multiagent_explain_case",
        case_uid=rc.case_uid,
        user_text=screened_question,
        evidence=evidence,
        required_permission=authz.PERM_EXPLAIN_CASE_ACUITY,
    )
    if not gate.allowed:
        if gate.rate_limited:
            raise HTTPException(status_code=429, detail="rate limit exceeded")
        if gate.too_long:
            raise HTTPException(status_code=413, detail="question too long")
        raise HTTPException(status_code=400, detail=f"question blocked: {gate.reason}")

    from app.agents.autogen_multi_agent_team import run_case_uid_team_explanation
    with tool_execution("followup_explanation", case_uid=rc.case_uid):
        team_result = await run_case_uid_team_explanation(
            rc.case_uid,
            gate.minimised_evidence or evidence,
            screened_question,
        )
    status = str(team_result.get("status") or "")
    if status == "SAFETY_FAIL":
        raise HTTPException(
            status_code=502,
            detail={
                "reason": "multiagent_safety_filter_failed",
                "safety_failures": team_result.get("safety_failures") or [],
            },
        )
    if status == "ERROR":
        raise HTTPException(
            status_code=502,
            detail={
                "reason": "multiagent_team_failed",
                "safety_failures": team_result.get("safety_failures") or [],
            },
        )

    out = safe_dto.safe_multiagent_explanation_response(
        rc.case_uid, rc.source_dataset, team_result)
    safe_dto.assert_no_raw_identifiers(out)
    return out


def _old_followup_return():
    return None
