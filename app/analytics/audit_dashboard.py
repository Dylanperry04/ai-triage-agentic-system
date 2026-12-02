"""Audit dashboard normalization, filtering, and aggregation.

The app has several append-only evidence streams: access decisions, workflow
runs, human reviews, workflow reassessments, and workflow-state updates. This
module converts those already-redacted records into one dashboard shape. It does
not expose raw MIMIC identifiers; case filtering is by case_uid unless a legacy
record already contains a safely redacted field.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite
from typing import Any, Iterable, Mapping


def _parse_dt(value: Any) -> datetime | None:
    if not value:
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


def _text(value: Any) -> str:
    return str(value or "").strip()


def _first(*values: Any) -> Any:
    for value in values:
        if value not in (None, "", [], {}):
            return value
    return None


def _boolish(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def _contains(value: Any, needle: str) -> bool:
    if not needle:
        return True
    if isinstance(value, list):
        return any(_contains(item, needle) for item in value)
    return needle.lower() in str(value or "").lower()


def _normalise_roles(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v) for v in value if str(v or "").strip()]
    if value:
        return [str(value)]
    return []


from app.rules.acuity_mts_mapping import acuity_from_text as canonical_acuity  # noqa: E402

# canonical_acuity is re-exported here under its analytics-facing name. The
# implementation lives in app/rules/acuity_mts_mapping.py, which owns the
# acuity<->category table; a local copy would be free to drift from it.


def _record_base(
    *,
    record_kind: str,
    source_record: Mapping[str, Any],
    timestamp: Any,
    case_uid: Any = None,
    source_dataset: Any = None,
    reviewer_role: Any = None,
    reviewer_roles: Any = None,
    action_type: Any = None,
    decision_type: Any = None,
    triage_level: Any = None,
    predicted_category: Any = None,
    escalation_status: Any = None,
    override_status: Any = None,
) -> dict[str, Any]:
    roles = _normalise_roles(reviewer_roles)
    if reviewer_role and reviewer_role not in roles:
        roles.insert(0, str(reviewer_role))
    timestamp_text = _text(timestamp)
    parsed = _parse_dt(timestamp_text)
    return {
        "record_kind": record_kind,
        "timestamp_utc": timestamp_text,
        "timestamp_epoch": parsed.timestamp() if parsed else None,
        "date": parsed.date().isoformat() if parsed else "",
        "case_uid": _text(case_uid),
        "source_dataset": _text(source_dataset),
        "reviewer_role": _text(reviewer_role or (roles[0] if roles else "")),
        "reviewer_roles": roles,
        "action_type": _text(action_type or record_kind),
        "decision_type": _text(decision_type),
        "triage_level": "" if triage_level is None else str(triage_level),
        # Single canonical acuity for grouping/filtering. triage_level keeps the
        # original text for display and for the existing exact-match filter.
        "acuity": canonical_acuity(triage_level),
        "predicted_category": _text(predicted_category),
        "escalation_status": _text(escalation_status),
        "override_status": "yes" if _boolish(override_status) else "no",
        "summary": "",
        "source_record": dict(source_record),
    }


def normalise_audit_records(
    *,
    case_intakes: Iterable[Mapping[str, Any]] = (),
    access_events: Iterable[Mapping[str, Any]] = (),
    workflow_runs: Iterable[Mapping[str, Any]] = (),
    human_reviews: Iterable[Mapping[str, Any]] = (),
    workflow_reruns: Iterable[Mapping[str, Any]] = (),
    workflow_states: Iterable[Mapping[str, Any]] = (),
    mts_records: Iterable[Mapping[str, Any]] = (),
    review_application_states: Iterable[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    from app.schemas.rerun import compute_movement
    from app.services.observation_update import CORE_MEASUREMENTS, checklist_observation_event
    from app.storage.review_outcome import reconcile_review_outcomes
    workflow_states = list(workflow_states)
    committed_runs = {
        (_text(state.get("case_uid")), _text(state.get("latest_workflow_run_id")))
        for state in workflow_states
        if state.get("latest_workflow_run_id")
    }
    checklist_assessments: dict[tuple[str, str], Mapping[str, Any]] = {}
    historical_observations: dict[tuple[str, str], dict[str, Any]] = {}
    previous_states: dict[str, Mapping[str, Any]] = {}
    for state in sorted(workflow_states, key=lambda row: _text(row.get("updated_at_utc"))):
        case_uid = _text(state.get("case_uid"))
        revision = _text(state.get("mts_checklist_revision"))
        action = state.get("last_action")
        observed_at = _text(state.get("updated_at_utc"))
        if revision and action == "ASSESSMENT_RUN" and state.get("latest_workflow_run_id"):
            checklist_assessments.setdefault((case_uid, revision), state)
        if (revision and action == "MTS_CHECKLIST_RECORDED" and "checklist_observation_event" not in state
                and observed_at and observed_at == state.get("last_vitals_updated_at")):
            # Older checklist snapshots stored per-measurement provenance.
            # Recover readings explicitly observed in this event only.
            updates = state.get("latest_triage_updates") or {}
            provenance = state.get("observation_provenance") or {}
            changes = {field: updates[field] for field in CORE_MEASUREMENTS if field in updates
                       and (provenance.get(field) or {}).get("observed_at") == observed_at}
            if changes:
                previous = previous_states.get(case_uid, {})
                historical_observations[case_uid, revision] = checklist_observation_event(
                    previous, previous.get("latest_triage_updates") or {}, changes, revision,
                    updates.get("temperature_unit") or "F",
                )
        previous_states[case_uid] = state
    # Application evidence can cover a longer history than the displayed event
    # window. Display pagination must not decide whether a decision took effect.
    application_states = workflow_states if review_application_states is None else review_application_states

    for intake in case_intakes:
        identity = intake.get("audit_metadata") or {}
        triage = intake.get("triage") or {}
        arrival = (intake.get("edstay") or {}).get("intime")
        input_snapshot = {
            field: triage[field]
            for field in ("age", "temperature", "heartrate", "resprate", "o2sat", "sbp", "dbp", "pain")
            if field in triage
        }
        input_snapshot["presenting_complaint"] = triage.get("chiefcomplaint")
        record = _record_base(
            record_kind="case_intake",
            source_record={
                "arrival_at_utc": arrival,
                "record_origin": intake.get("record_origin"),
                "input_snapshot": input_snapshot,
                "model_complaint_category": triage.get("model_complaint_category"),
                "temperature_unit": triage.get("temperature_unit"),
            },
            timestamp=identity.get("submitted_at_utc"),
            case_uid=intake.get("case_uid"),
            source_dataset=intake.get("source_dataset"),
            reviewer_role=identity.get("actor_role"),
            action_type="case_registered",
        )
        record.update(
            summary="Case registered",
            arrival_at_utc=arrival,
            actor_user_id=identity.get("actor_user_id"),
            actor_display_name=identity.get("actor_display_name"),
            actor_identity_verified=bool(identity.get("actor_identity_verified")),
        )
        records.append(record)

    for evidence in mts_records:
        kind = evidence.get("record_kind", "mts_research_evidence")
        rec = _record_base(record_kind=kind, source_record=evidence,
            timestamp=evidence.get("timestamp_utc"), case_uid=evidence.get("case_uid"),
            source_dataset=evidence.get("source_dataset") or str(evidence.get("case_uid") or "").partition("~")[0],
            reviewer_roles=evidence.get("reviewer_roles"), action_type=kind)
        rec.update(workflow_run_id=evidence.get("workflow_run_id"),
            evidence_id=evidence.get("record_id"), reference_id=evidence.get("reference_id"),
            explanation_id=evidence.get("explanation_id"),
            summary=kind.replace("_", " "), actor_user_id=evidence.get("reviewer_user_id"))
        records.append(rec)

    for event in access_events:
        rec = _record_base(
            record_kind="access_event",
            source_record=event,
            timestamp=event.get("timestamp_utc"),
            case_uid=event.get("case_uid"),
            reviewer_roles=event.get("roles"),
            action_type=event.get("action"),
            decision_type=event.get("decision"),
        )
        rec["summary"] = f"{rec['action_type']} {rec['decision_type']}".strip()
        rec["actor_user_id"] = _text(event.get("user_id"))
        rec["actor_display_name"] = _text(event.get("display_name")) or _text(
            event.get("user_id")
        )
        rec["actor_identity_verified"] = not bool(event.get("is_demo_identity"))
        records.append(rec)

    for run in workflow_runs:
        rec = _record_base(
            record_kind="workflow_run",
            source_record=run,
            timestamp=run.get("timestamp_utc"),
            case_uid=run.get("case_uid"),
            source_dataset=run.get("source_dataset"),
            action_type=run.get("workflow_action") or "workflow_run",
            decision_type=run.get("human_review_status") or "assessment_run",
            triage_level=_first(run.get("final_acuity"), run.get("predicted_mimic_acuity")),
            predicted_category=_first(run.get("final_category"), run.get("mapped_mts_category")),
            escalation_status="pending" if run.get("workflow_action") == "ESCALATE" else "",
            override_status=run.get("override_applied"),
        )
        rec["summary"] = f"Workflow run: acuity {rec['triage_level'] or 'unknown'}"
        rec["workflow_run_id"] = _text(run.get("workflow_run_id"))
        rec["mts_assessment"] = run.get("mts_assessment") or {}
        rec["actor_user_id"] = _text(run.get("performed_by_user_id"))
        rec["actor_display_name"] = _text(run.get("performed_by_display_name"))
        rec["actor_identity_verified"] = bool(run.get("performed_by_identity_verified"))
        rec["actor_type"] = _text(run.get("performed_by_actor_type")) or "human"
        rec["reviewer_role"] = _text(run.get("performed_by_role"))
        rec["assessment_execution_mode"] = _text(run.get("assessment_execution_mode"))
        if rec["assessment_execution_mode"] == "automatic_followup_after_observations":
            rec["assessment_application_verified"] = (
                rec["case_uid"], rec["workflow_run_id"]
            ) in committed_runs
        rec["assessment_triggered_by_user_id"] = _text(
            run.get("assessment_triggered_by_user_id")
        )
        rec["assessment_triggered_by_display_name"] = _text(
            run.get("assessment_triggered_by_display_name")
        )
        rec["assessment_triggered_by_role"] = _text(
            run.get("assessment_triggered_by_role")
        )
        records.append(rec)

    for review in reconcile_review_outcomes(human_reviews, application_states):
        status = _text(review.get("review_status")).upper()
        override = bool(
            review.get("clinician_override")
            or review.get("override_reason")
            or "OVERRIDE" in status
        )
        if status in {"ESCALATION_CONFIRMED"}:
            escalation = "confirmed"
        elif status in {"ESCALATION_REJECTED"}:
            escalation = "rejected"
        elif status in {"ESCALATION_CLOSED", "ESCALATION_RESOLVED"}:
            escalation = "closed"
        elif "ESCALATION" in status:
            escalation = "requested"
        else:
            escalation = ""
        rec = _record_base(
            record_kind="human_review",
            source_record=review,
            timestamp=review.get("created_at_utc"),
            case_uid=review.get("case_uid"),
            source_dataset=review.get("source_dataset"),
            reviewer_role=review.get("reviewer_role"),
            reviewer_roles=review.get("reviewer_roles"),
            action_type=status.lower() or "human_review",
            decision_type=status,
            triage_level=review.get("system_prediction"),
            predicted_category=review.get("clinician_decision"),
            escalation_status=escalation,
            override_status=override,
        )
        rec["summary"] = f"Review: {status or 'UNKNOWN'}"
        rec["actor_user_id"] = _text(review.get("reviewer_user_id"))
        rec["actor_display_name"] = (
            _text(review.get("reviewer_display_name"))
            or _text(review.get("reviewer_user_id"))
        )
        rec["actor_identity_verified"] = bool(review.get("reviewer_identity_verified"))
        # Explicit, direction-labelled override pair. The generic
        # triage_level/predicted_category fields carry OPPOSITE meanings on
        # different record kinds (on a workflow run predicted_category is the
        # model's category; on a human review it is the CLINICIAN's decision),
        # which is how the override panel came to render clinician -> model
        # under a "model -> clinician" heading. These two names cannot be read
        # backwards.
        rec["system_acuity"] = canonical_acuity(review.get("system_prediction"))
        rec["clinician_acuity"] = canonical_acuity(
            review.get("final_clinician_acuity")
            if review.get("final_clinician_acuity") is not None
            else review.get("clinician_override") or review.get("clinician_decision")
        )
        # The acuity the case actually SETTLED on. For an override that is the
        # clinician's value, not the system's -- grouping "decided cases by
        # acuity" on the system prediction counted an overridden case under the
        # acuity the clinician rejected.
        # `override` is the local BOOL computed above, not the "yes"/"no" string
        # that _record_base writes into override_status. Comparing it to "yes"
        # made this branch permanently false, so an overridden case still counted
        # under the acuity the clinician had rejected.
        rec["decided_acuity"] = (
            rec["clinician_acuity"]
            if override and rec["clinician_acuity"] is not None
            else rec["system_acuity"]
        )
        rec["workflow_run_id"] = _text(review.get("workflow_run_id"))
        rec["previous_acuity"] = canonical_acuity(review.get("previous_acuity"))
        rec["final_clinician_acuity"] = canonical_acuity(
            review.get("final_clinician_acuity")
        )
        rec["review_comment"] = _text(review.get("review_comment"))
        rec["override_reason"] = _text(review.get("override_reason"))
        rec["review_outcome"] = review["review_outcome"]
        rec["applied_state_revision"] = review["applied_state_revision"]
        if review["review_outcome"] != "applied":
            # Keep the immutable attempt visible in history while excluding it
            # from completed-decision, override and final-acuity statistics.
            rec["record_kind"] = "human_review_attempt"
            rec["summary"] = f"Review attempt ({review['review_outcome']}): {status or 'UNKNOWN'}"
            rec["decided_acuity"] = None
            rec["escalation_status"] = ""
            rec["override_status"] = "no"
        records.append(rec)

    for rerun in workflow_reruns:
        run_id = _text(rerun.get("workflow_run_id"))
        confirmed = not run_id or (_text(rerun.get("case_uid")), run_id) in committed_runs
        rec = _record_base(
            record_kind="workflow_rerun" if confirmed else "workflow_rerun_attempt",
            source_record=rerun,
            timestamp=rerun.get("timestamp_utc"),
            case_uid=rerun.get("case_uid"),
            source_dataset=rerun.get("source_dataset"),
            action_type="followup_reassessment",
            decision_type=rerun.get("movement"),
            triage_level=rerun.get("new_final_acuity"),
            predicted_category=rerun.get("new_category"),
            override_status=rerun.get("override_applied_new"),
        )
        rec["workflow_run_id"] = run_id
        changed = rerun.get("changed_vitals") or []
        fields = [str((item or {}).get("field")) for item in changed if isinstance(item, dict)]
        rec["changed_fields"] = [field for field in fields if field]
        rec["changed_vitals"] = [item for item in changed if isinstance(item, dict)]
        rec["previous_acuity"] = canonical_acuity(rerun.get("previous_final_acuity"))
        rec["new_acuity"] = canonical_acuity(rerun.get("new_final_acuity"))
        rec["reviewer_role"] = _text(rerun.get("performed_by_role"))
        rec["actor_user_id"] = _text(rerun.get("performed_by_user_id"))
        rec["actor_display_name"] = _text(rerun.get("performed_by_display_name"))
        rec["actor_identity_verified"] = bool(rerun.get("performed_by_identity_verified"))
        rec["summary"] = (
            f"Reassessment: {rec['decision_type'] or 'advisory unavailable'}"
            if confirmed else "Reassessment application could not be verified"
        )
        records.append(rec)

    for state in workflow_states:
        action = state.get("last_action") or state.get("review_status")
        rec = _record_base(
            record_kind="workflow_state",
            source_record=state,
            timestamp=_first(state.get("updated_at_utc"), state.get("review_state_updated_at")),
            case_uid=state.get("case_uid"),
            source_dataset=state.get("source_dataset"),
            reviewer_role=state.get("reviewer_role"),
            action_type=action,
            decision_type=state.get("review_status"),
            triage_level=_first(
                (state.get("escalation_evidence") or {}).get("new_acuity"),
                (state.get("escalation_evidence") or {}).get("previous_acuity"),
            ),
            escalation_status=state.get("escalation_status"),
            override_status="override" in _text(state.get("last_action")).lower(),
        )
        rec["summary"] = f"Workflow state: {rec['decision_type'] or rec['action_type']}"
        # Per-person attribution. Absent on historical rows written before the
        # actor was recorded — those stay unattributed rather than being
        # back-filled from a role, which would invent an actor.
        rec["actor_user_id"] = _text(state.get("actor_user_id"))
        rec["actor_display_name"] = _text(state.get("actor_display_name"))
        rec["actor_identity_verified"] = bool(state.get("actor_identity_verified"))
        rec["assigned_acuity"] = canonical_acuity(state.get("assigned_acuity"))
        action_run_id = state.get("latest_workflow_run_id") if action in {
            "ASSESSMENT_RUN", "FOLLOWUP_REASSESSMENT"
        } else state.get("workflow_run_id") or state.get("latest_workflow_run_id")
        rec["workflow_run_id"] = _text(
            action_run_id
        )
        rec["previous_acuity"] = canonical_acuity(state.get("previous_acuity"))
        rec["final_clinician_acuity"] = canonical_acuity(
            state.get("final_clinician_acuity")
        )
        rec["case_status"] = _text(state.get("case_status"))
        rec["escalation_requested_by_role"] = _text(state.get("escalation_requested_by_role"))
        rec["escalation_confirmed_by_role"] = _text(state.get("escalation_confirmed_by_role"))
        rec["escalation_target_role"] = _text(state.get("escalation_target_role"))
        rec["assigned_staff_role"] = _text(state.get("assigned_staff_role"))
        rec["escalation_requested_at"] = _text(state.get("escalation_requested_at"))
        rec["escalation_confirmed_at"] = _text(state.get("escalation_confirmed_at"))
        rec["escalation_closed_at"] = _text(state.get("escalation_closed_at"))
        rec["escalation_reason"] = _text(state.get("escalation_reason"))
        rec["escalation_evidence"] = state.get("escalation_evidence") or {}
        rec["notification_target_role"] = _text(state.get("notification_target_role"))
        rec["overdue_vitals_responsible_role"] = _text(
            state.get("overdue_vitals_responsible_role")
        )
        rec["overdue_vitals_alert_active"] = _boolish(
            state.get("overdue_vitals_alert_active")
        )
        observation = state.get("checklist_observation_event") or historical_observations.get(
            (rec["case_uid"], _text(state.get("mts_checklist_revision")))
        )
        if action == "MTS_CHECKLIST_RECORDED" and isinstance(observation, dict):
            assessment = checklist_assessments.get(
                (rec["case_uid"], _text(observation.get("checklist_revision"))), {}
            )
            previous = canonical_acuity(observation.get("previous_acuity"))
            current = canonical_acuity(assessment.get("latest_system_acuity"))
            changed_vitals = [change for change in (observation.get("changed_vitals") or [])
                              if isinstance(change, dict) and change.get("field")]
            rec.update(
                reassessment_event=True,
                reassessment_workflow_run_id=assessment.get("latest_workflow_run_id"),
                reassessment_at=assessment.get("latest_assessment_at"),
                reassessment_movement=compute_movement(previous, current),
                previous_workflow_run_id=observation.get("previous_workflow_run_id"),
                previous_assessment_at=observation.get("previous_assessment_at"),
                previous_acuity=previous,
                new_acuity=current,
                changed_vitals=changed_vitals,
                changed_fields=[change["field"] for change in changed_vitals],
            )
        records.append(rec)

    records.sort(key=lambda row: row.get("timestamp_epoch") or 0, reverse=True)
    return records


@dataclass
class AuditFilters:
    start_utc: str | None = None
    end_utc: str | None = None
    patient_or_case: str | None = None
    triage_level: str | None = None
    # Filter on the CANONICAL acuity. triage_level is an exact match against the
    # raw per-record text, so filtering "Acuity 2" that way silently returned
    # only the records whose raw label happened to be "2" and dropped every
    # human review carrying "Very Urgent (Orange)" — the same shape mismatch
    # that split the acuity chart into duplicate slices.
    acuity: int | None = None
    reviewer_role: str | None = None
    decision_type: str | None = None
    action_type: str | None = None
    escalation_status: str | None = None
    override_status: str | None = None
    source_dataset: str | None = None
    case_uid: str | None = None


def filter_audit_records(
    records: Iterable[dict[str, Any]],
    filters: AuditFilters,
) -> list[dict[str, Any]]:
    start_dt = _parse_dt(filters.start_utc)
    end_dt = _parse_dt(filters.end_utc)
    patient = _text(filters.patient_or_case)
    case_uid = _text(filters.case_uid)
    triage = _text(filters.triage_level)
    acuity_filter = canonical_acuity(filters.acuity)
    role = _text(filters.reviewer_role)
    decision = _text(filters.decision_type)
    action = _text(filters.action_type)
    escalation = _text(filters.escalation_status)
    override = _text(filters.override_status).lower()
    dataset = _text(filters.source_dataset)

    out: list[dict[str, Any]] = []
    for rec in records:
        if case_uid and _text(rec.get("case_uid")) != case_uid:
            continue
        rec_dt = _parse_dt(rec.get("timestamp_utc"))
        if start_dt and (rec_dt is None or rec_dt < start_dt):
            continue
        if end_dt and (rec_dt is None or rec_dt > end_dt):
            continue
        if patient and not (
            _contains(rec.get("case_uid"), patient)
            or _contains(rec.get("patient_display_name"), patient)
            or _contains(rec.get("patient_display_label"), patient)
            or _contains(rec.get("encounter_display_label"), patient)
            or _contains(rec.get("display_identifier"), patient)
            or _contains((rec.get("source_record") or {}).get("subject_id"), patient)
        ):
            continue
        if triage and triage.lower() != _text(rec.get("triage_level")).lower():
            continue
        if acuity_filter is not None and rec.get("acuity") != acuity_filter:
            continue
        # Match the PRIMARY acting role only. The role bar groups on
        # reviewer_role, but this filter searched reviewer_roles (every role the
        # user holds), so drilling into "ed_doctor" could return records the
        # ed_doctor bar never counted -- a drill-down showing more than the bar
        # it came from. An action is taken under one role; that is the one that
        # belongs in both.
        if role and not _contains(rec.get("reviewer_role"), role):
            continue
        if decision and not _contains(rec.get("decision_type"), decision):
            continue
        if action and not _contains(rec.get("action_type"), action):
            continue
        if escalation and escalation.lower() != _text(rec.get("escalation_status")).lower():
            continue
        if override and override not in {"any", "all"}:
            wants_yes = override in {"yes", "true", "1", "override", "overridden"}
            if (rec.get("override_status") == "yes") != wants_yes:
                continue
        if dataset and not _contains(rec.get("source_dataset"), dataset):
            continue
        out.append(rec)
    return out


# Any human-submitted review action. Used for "who did work" counts.
_DECISION_STATUSES = {
    "ACCEPTED_AS_PRESENTED", "OVERRIDDEN", "UNCERTAIN", "REJECTED",
    "REQUEST_MORE_INFORMATION", "ESCALATION_REQUIRED", "ESCALATION_CONFIRMED",
    "ESCALATION_REJECTED", "ESCALATION_RESOLVED", "ESCALATION_CLOSED",
    "DISCHARGED", "CASE_CLOSED",
}

# The strict subset that actually SETTLES an acuity. Requesting more
# information, escalating, or discharging is workflow activity, not an acuity
# decision -- counting those in "decided cases by acuity" attributed an acuity
# to cases where none had been agreed.
_ACUITY_SETTLING_STATUSES = {
    "ACCEPTED_AS_PRESENTED",
    "OVERRIDDEN",
    # An ED Doctor resolving an escalation records the final clinical acuity.
    # It is therefore an acuity-settling decision even when the doctor confirms
    # the linked model value rather than changing it.
    "ESCALATION_RESOLVED",
}


def _is_clinician_acuity_override(rec: Mapping[str, Any]) -> bool:
    """Return True only when a human selected a different linked acuity.

    Triage overrides use the explicit OVERRIDDEN status.  ED Doctors use
    ESCALATION_RESOLVED for both confirmation and change, so those rows must be
    compared with the exact linked system acuity.  Merely carrying a reason or
    a rules-engine adjustment does not make an audit row a clinician override.
    """
    if rec.get("record_kind") != "human_review":
        return False
    status = _text(rec.get("decision_type")).upper()
    system = canonical_acuity(rec.get("system_acuity"))
    clinician = canonical_acuity(rec.get("clinician_acuity"))
    if clinician is None:
        return False
    if status == "OVERRIDDEN":
        # The API enforces a different linked acuity for new records. Preserve
        # readability/counting for historical rows that predate that rule.
        return system is None or clinician != system
    return (
        status == "ESCALATION_RESOLVED"
        and system is not None
        and clinician != system
    )


def _decision_records(records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Records that represent a human SUBMITTING a decision.

    Excludes access_event (one row per authorised API request), workflow_run
    (a model assessment, which no human submitted) and workflow_state (the
    derived current state of a case, which would double-count the human_review
    that produced it).
    """
    return [
        rec for rec in records
        if rec.get("record_kind") == "human_review"
        and _text(rec.get("decision_type")).upper() in _DECISION_STATUSES
    ]


def _actor_breakdown(records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per-person decision counts, plus an explicit unattributed bucket."""
    # Count SUBMITTED reviews, not workflow_state rows. One submitted decision
    # writes several state records (current snapshot, history row, later
    # reassessment/notification/escalation updates), so counting state rows gave
    # a person several "decisions" for one review and could never reconcile
    # against the role totals, which are computed from reviews.
    review_rows = _decision_records(records)
    rows = [rec for rec in review_rows if _text(rec.get("actor_user_id"))]
    counts: Counter = Counter()
    names: dict[str, str] = {}
    roles: dict[str, str] = {}
    verified: dict[str, bool] = {}
    for rec in rows:
        uid = _text(rec.get("actor_user_id"))
        counts[uid] += 1
        names.setdefault(uid, _text(rec.get("actor_display_name")) or uid)
        roles.setdefault(uid, _text(rec.get("reviewer_role")))
        verified[uid] = verified.get(uid, True) and bool(rec.get("actor_identity_verified"))
    unattributed = sum(1 for rec in review_rows if not _text(rec.get("actor_user_id")))
    out = [
        {
            "actor_user_id": uid,
            "label": names[uid],
            "reviewer_role": roles.get(uid, ""),
            "identity_verified": verified.get(uid, False),
            "count": count,
        }
        for uid, count in counts.most_common()
    ]
    if unattributed:
        out.append({
            "actor_user_id": "",
            "label": "Unattributed (recorded before actor capture)",
            "reviewer_role": "",
            "identity_verified": False,
            "count": unattributed,
        })
    return out


def _acuity_settling_records(records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        rec for rec in records
        if rec.get("record_kind") == "human_review"
        and _text(rec.get("decision_type")).upper() in _ACUITY_SETTLING_STATUSES
    ]


def _acuity_breakdown(records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    counts = Counter(
        rec.get("decided_acuity") for rec in records
        if rec.get("decided_acuity") in (1, 2, 3, 4, 5)
    )
    return [
        {"acuity": acuity, "label": f"Acuity {acuity}", "count": counts[acuity]}
        for acuity in sorted(counts)
    ]


def _breakdown(records: Iterable[dict[str, Any]], field: str) -> list[dict[str, Any]]:
    counts = Counter(_text(rec.get(field)) or "Unknown" for rec in records)
    return [{"label": key, "count": count} for key, count in counts.most_common()]


def _latest_workflow_state_records(records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    latest_ts: dict[str, float] = {}
    for rec in records:
        if rec.get("record_kind") != "workflow_state":
            continue
        case_uid = _text(rec.get("case_uid"))
        if not case_uid:
            continue
        ts = rec.get("timestamp_epoch")
        ts_num = float(ts) if isinstance(ts, (int, float)) else -1.0
        if case_uid not in latest or ts_num >= latest_ts.get(case_uid, -1.0):
            latest[case_uid] = rec
            latest_ts[case_uid] = ts_num
    return list(latest.values())


_TREND_VITALS = {
    "temperature": ("Temperature", "°F"),
    "heartrate": ("Heart rate", "bpm"),
    "resprate": ("Respiratory rate", "/min"),
    "o2sat": ("SpO₂", "%"),
    "sbp": ("Systolic BP", "mmHg"),
    "dbp": ("Diastolic BP", "mmHg"),
    "pain": ("Pain", "/10"),
}


def _trend_measurement(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return numeric if isfinite(numeric) else None


def _trend_baseline(record: Mapping[str, Any]) -> dict[str, float]:
    source = record.get("source_record") or {}
    snapshot = source.get("input_snapshot") or {}
    if not isinstance(snapshot, Mapping):
        return {}
    temperature_unit = snapshot.get("temperature_unit") or source.get("temperature_unit") or "F"
    values = {}
    for field in _TREND_VITALS:
        value = _trend_measurement(snapshot.get(field))
        if value is not None:
            if field == "temperature" and _text(temperature_unit).upper() in {"C", "°C"}:
                value = round(value * 9 / 5 + 32, 6)
            values[field] = value
    return values


def _patient_reassessment_trends(
    records: Iterable[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Build pseudonymous observation/advisory series from rerun audit rows.

    These are model-advisory movements, not verified clinical outcomes. Sparse
    or malformed legacy vital changes are ignored field-by-field.
    """
    grouped: dict[str, list[dict[str, Any]]] = {}
    snapshots: dict[str, list[dict[str, Any]]] = {}
    for rec in records:
        case_uid = _text(rec.get("case_uid"))
        if not case_uid:
            continue
        kind = rec.get("record_kind")
        if kind == "case_intake":
            grouped.setdefault(case_uid, [])
        if kind in {"case_intake", "workflow_run"} and rec.get("assessment_application_verified") is not False:
            snapshots.setdefault(case_uid, []).append(rec)
        if kind == "workflow_rerun":
            fields = (rec.get("source_record") or {}).get("changed_fields") or rec.get("changed_fields") or ()
            # A request response consisting solely of text or an attachment
            # belongs in the journey. It is not a repeated vital observation
            # or a reassessment on different structured inputs.
            if not rec.get("changed_vitals") and fields and not {
                "chiefcomplaint", "model_complaint_category",
            }.intersection(fields):
                continue
        if kind == "workflow_rerun" or rec.get("reassessment_event"):
            grouped.setdefault(case_uid, []).append(rec)
    output: list[dict[str, Any]] = []
    summary = Counter()
    for case_uid, events in grouped.items():
        events.sort(key=lambda item: item.get("timestamp_epoch") or 0)
        seen_events = set()
        unique_events = []
        for event in events:
            source = event.get("source_record") or {}
            event_key = _text(
                event.get("reassessment_workflow_run_id")
                or source.get("workflow_run_id") or source.get("rerun_id")
                or (source.get("checklist_observation_event") or {}).get("checklist_revision")
                or source.get("mts_checklist_revision")
            )
            if event_key and event_key in seen_events:
                continue
            if event_key:
                seen_events.add(event_key)
            unique_events.append(event)
        events = unique_events

        case_snapshots = sorted(snapshots.get(case_uid, ()), key=lambda row: row.get("timestamp_epoch") or 0)
        intake = next((row for row in case_snapshots if row["record_kind"] == "case_intake"), None)
        first_event_epoch = events[0].get("timestamp_epoch") if events else None
        first_run = next((row for row in case_snapshots
                          if row["record_kind"] == "workflow_run"
                          and (first_event_epoch is None or (row.get("timestamp_epoch") or 0) < first_event_epoch)), None)
        baseline = intake or first_run
        if not events and baseline is None:
            continue
        advisory_points: list[dict[str, Any]] = []
        vital_series = {
            field: [{"sequence": 0, "timestamp_utc": baseline.get("timestamp_utc"), "value": value,
                     "point_type": "initial_observations"}]
            for field, value in _trend_baseline(baseline or {}).items()
        }
        movement_events: list[dict[str, Any]] = []
        if events:
            previous = canonical_acuity(events[0].get("previous_acuity"))
            if previous is not None:
                advisory_points.append({
                    "sequence": 0,
                    "timestamp_utc": events[0].get("previous_assessment_at"),
                    "acuity": previous,
                    "point_type": "before_first_reassessment",
                })
        elif first_run and first_run.get("acuity") is not None:
            advisory_points.append({
                "sequence": 0,
                "timestamp_utc": first_run.get("timestamp_utc"),
                "acuity": first_run["acuity"],
                "point_type": "initial_assessment",
            })
        for index, event in enumerate(events, start=1):
            movement = _text(
                event.get("reassessment_movement") if event.get("reassessment_event") else event.get("decision_type")
            ).upper()
            direction = (
                "deteriorating" if movement == "ESCALATION"
                else "improving" if movement in {"DE_ESCALATION", "DE-ESCALATION"}
                else "unchanged" if movement == "NO_CHANGE"
                else "insufficient_data"
            )
            new_acuity = canonical_acuity(event.get("new_acuity"))
            advisory_points.append({
                "sequence": index,
                "timestamp_utc": event.get("reassessment_at") or event.get("timestamp_utc"),
                "acuity": new_acuity,
                "point_type": "reassessment",
            })
            safe_changes = []
            for change in event.get("changed_vitals") or []:
                if not isinstance(change, dict):
                    continue
                field = _text(change.get("field"))
                if field not in _TREND_VITALS:
                    continue
                previous_value = _trend_measurement(change.get("previous"))
                new_value = _trend_measurement(change.get("new"))
                if new_value is None and (change.get("new") is not None or "new" not in change):
                    continue
                if previous_value is not None and not vital_series.get(field):
                    vital_series.setdefault(field, []).append({
                        "sequence": index - 1,
                        "timestamp_utc": None,
                        "value": previous_value,
                        "point_type": "previous",
                    })
                if new_value is not None or vital_series.get(field):
                    vital_series.setdefault(field, []).append({
                        "sequence": index,
                        "timestamp_utc": event.get("timestamp_utc"),
                        "value": new_value,
                        "point_type": "updated",
                    })
                safe_changes.append({
                    "field": field,
                    "previous": previous_value,
                    "new": new_value,
                })
            movement_events.append({
                "timestamp_utc": event.get("timestamp_utc"),
                "previous_acuity": canonical_acuity(event.get("previous_acuity")),
                "new_acuity": new_acuity,
                "direction": direction,
                "changed_vitals": safe_changes,
            })
        latest_direction = movement_events[-1]["direction"] if movement_events else "insufficient_data"
        if events:
            summary[latest_direction] += 1
        identity = events[-1] if events else first_run or baseline
        output.append({
            "case_uid": case_uid,
            "patient_display_name": identity.get("patient_display_name"),
            "patient_display_label": identity.get("patient_display_label"),
            "encounter_display_label": identity.get("encounter_display_label"),
            "display_identifier": identity.get("display_identifier"),
            "latest_direction": latest_direction,
            "reassessment_count": len(events),
            "latest_recorded_at": identity.get("timestamp_utc"),
            "advisory_acuity_series": advisory_points,
            "vital_series": [
                {
                    "field": field,
                    "label": _TREND_VITALS[field][0],
                    "unit": _TREND_VITALS[field][1],
                    "points": points,
                }
                for field, points in vital_series.items()
            ],
            "events": movement_events,
        })
    output.sort(key=lambda item: _text(item["latest_recorded_at"]), reverse=True)
    return output[:250], {
        "deteriorating": summary["deteriorating"],
        "improving": summary["improving"],
        "unchanged": summary["unchanged"],
        "insufficient_data": summary["insufficient_data"],
        "patients_with_reassessments": sum(summary.values()),
    }


def aggregate_audit_dashboard(records: list[dict[str, Any]]) -> dict[str, Any]:
    latest_states = _latest_workflow_state_records(records)
    total_reviews = sum(1 for rec in records if rec.get("record_kind") == "human_review")
    escalations = sum(1 for rec in records if _text(rec.get("escalation_status")))
    clinical_records = [rec for rec in records if rec.get("record_kind") != "access_event"]

    def _unique_case_count(source: Iterable[dict[str, Any]]) -> int:
        case_uids = {_text(rec.get("case_uid")) for rec in source if _text(rec.get("case_uid"))}
        without_case_uid = sum(1 for rec in source if not _text(rec.get("case_uid")))
        return len(case_uids) + without_case_uid

    # An override is a PERSON rejecting the system's acuity and choosing another.
    # Counting override_status=="yes" across every record kind counted two things
    # that are not that:
    #   * a workflow run carrying override_applied=True, which is the
    #     deterministic vitals rule adjusting the model -- nobody overrode anything;
    #   * an UNCERTAIN review, which requires an override_reason but selects no
    #     clinician acuity, so nothing was overridden either.
    # Both inflated the KPI on cases where no clinician override happened.
    # Count exact clinician override submissions, not unique patients. A patient
    # can legitimately have more than one reassessment and each linked decision
    # is a separate auditable/model-monitoring event.
    overrides = sum(
        1 for rec in clinical_records if _is_clinician_acuity_override(rec)
    )
    accepted = _unique_case_count(
        rec for rec in [*clinical_records, *latest_states]
        if _text(rec.get("decision_type")).upper() == "ACCEPTED_AS_PRESENTED"
        or _text(rec.get("case_status")).lower() == "accepted"
        or _text((rec.get("source_record") or {}).get("case_status")).lower() == "accepted"
    )
    request_info = _unique_case_count(
        rec for rec in [*clinical_records, *latest_states]
        if "REQUEST_MORE_INFORMATION" in _text(rec.get("decision_type")).upper()
        or "information_requested" in _text(rec.get("decision_type")).lower()
        or _text(rec.get("case_status")).lower() == "request_more_info"
    )
    workflow_source = latest_states or records
    open_escalations = sum(
        1 for rec in workflow_source
        if _text(rec.get("escalation_status")).lower() in {"requested", "pending"}
    )
    confirmed_escalations = sum(
        1 for rec in workflow_source
        if _text(rec.get("escalation_status")).lower() == "confirmed"
    )
    closed_escalations = sum(
        1 for rec in workflow_source
        if _text(rec.get("escalation_status")).lower()
        in {"closed", "rejected", "resolved"}
    )
    discharged = sum(
        1 for rec in workflow_source
        if _text(rec.get("case_status")).lower() in {"discharged", "closed", "case_closed"}
        or _text(rec.get("decision_type")).upper() in {"DISCHARGED", "CASE_CLOSED"}
    )
    overdue_vitals = sum(
        1 for rec in workflow_source if _boolish(rec.get("overdue_vitals_alert_active"))
    )
    active_cases = sum(
        1
        for rec in latest_states
        if _text(rec.get("case_status")).lower() not in {"discharged", "closed", "case_closed"}
    )
    escalation_worklist: list[dict[str, Any]] = []
    request_to_confirm_minutes: list[float] = []
    now = datetime.now(timezone.utc)
    for rec in latest_states:
        status = _text(rec.get("escalation_status")).lower()
        if status not in {"requested", "pending", "confirmed", "closed", "rejected", "resolved"}:
            continue
        requested_at = _parse_dt(rec.get("escalation_requested_at"))
        confirmed_at = _parse_dt(rec.get("escalation_confirmed_at"))
        closed_at = _parse_dt(rec.get("escalation_closed_at"))
        if requested_at and confirmed_at:
            request_to_confirm_minutes.append(
                max(0.0, (confirmed_at - requested_at).total_seconds() / 60.0)
            )
        awaiting_until = confirmed_at or closed_at or now
        awaiting_minutes = (
            max(0.0, (awaiting_until - requested_at).total_seconds() / 60.0)
            if requested_at else None
        )
        evidence = rec.get("escalation_evidence") or {}
        drivers = []
        if isinstance(evidence, dict):
            for key, value in evidence.items():
                if value not in (None, "", [], {}):
                    drivers.append(str(key))
        if rec.get("overdue_vitals_alert_active"):
            drivers.append("overdue_vitals")
        escalation_worklist.append({
            "case_uid": rec.get("case_uid"),
            "triage_level": rec.get("triage_level"),
            "escalation_status": status,
            "case_status": rec.get("case_status"),
            "requested_by_role": rec.get("escalation_requested_by_role"),
            "confirmed_by_role": rec.get("escalation_confirmed_by_role"),
            "target_role": rec.get("escalation_target_role") or rec.get("assigned_staff_role"),
            "requested_at": rec.get("escalation_requested_at"),
            "confirmed_at": rec.get("escalation_confirmed_at"),
            "closed_at": rec.get("escalation_closed_at"),
            "minutes_awaiting_confirmation": (
                round(awaiting_minutes, 1) if awaiting_minutes is not None else None
            ),
            "reason": rec.get("escalation_reason"),
            "drivers": sorted(set(drivers)),
            "final_outcome": rec.get("case_status") or status,
        })
    avg_request_to_confirmation = (
        sum(request_to_confirm_minutes) / len(request_to_confirm_minutes)
        if request_to_confirm_minutes else None
    )
    timeline_counts = Counter(rec.get("date") or "Unknown" for rec in records)
    timeline = [
        {"date": key, "count": timeline_counts[key]}
        for key in sorted(timeline_counts.keys())
    ]
    patient_trends, patient_trend_summary = _patient_reassessment_trends(records)
    return {
        "summary": {
            "total_entries": len(records),
            "total_reviews": total_reviews,
            "escalations": escalations,
            "escalation_event_count": escalations,
            "overrides": overrides,
            # The top KPI counts every submitted workflow action (accept,
            # override, request-info, escalate, discharge, close, uncertain),
            # while the acuity donut counts only accept+override. Presenting both
            # as "clinical decisions" described two different populations under
            # one name. This is the donut's population, exposed so the UI can
            # label each number for what it actually is.
            # This must reconcile exactly with the acuity donut below. Each
            # accepted/overridden/final-doctor review is tied to one exact model
            # assessment; collapsing by case made the KPI smaller than the chart
            # whenever a patient had a reassessment.
            "acuity_decisions": len(_acuity_settling_records(records)),
            "accepted_cases": accepted,
            "request_more_info_actions": request_info,
            "open_escalations": open_escalations,
            "confirmed_escalations": confirmed_escalations,
            "closed_escalations": closed_escalations,
            "discharged_cases": discharged,
            "overdue_vitals_alerts": overdue_vitals,
            "active_cases": active_cases,
            "unique_cases_with_workflow_state": len(latest_states),
            "average_escalation_request_to_confirmation_minutes": (
                round(avg_request_to_confirmation, 1)
                if avg_request_to_confirmation is not None else None
            ),
        },
        "timeline": timeline,
        "by_triage_level": _breakdown(records, "triage_level"),
        # Acuity distribution grouped on the CANONICAL acuity, so one clinical
        # acuity is one slice regardless of which record shape produced it.
        # Restricted to clinical decisions (the number a reviewer would expect
        # to reconcile against "Clinical decisions"), not every workflow run.
        "by_acuity": _acuity_breakdown(_acuity_settling_records(records)),
        # Submitted clinical decisions per role. by_reviewer_role counts EVERY
        # audit record including per-request access events, which is a very
        # different quantity and must not be presented as workload.
        "by_reviewer_role_decisions": _breakdown(
            _decision_records(records), "reviewer_role"
        ),
        # Who actually submitted the work, for the role drill-down. Only rows
        # that carry a recorded actor appear; unattributed rows are counted
        # separately so the total is never quietly wrong.
        "by_actor": _actor_breakdown(records),
        "by_predicted_category": _breakdown(records, "predicted_category"),
        "by_reviewer_role": _breakdown(records, "reviewer_role"),
        "by_action_type": _breakdown(records, "action_type"),
        "by_decision_type": _breakdown(records, "decision_type"),
        "by_case_uid": _breakdown(records, "case_uid")[:25],
        "by_escalation_status": _breakdown(records, "escalation_status"),
        "by_override_status": _breakdown(records, "override_status"),
        "by_source_dataset": _breakdown(records, "source_dataset"),
        "escalation_worklist": escalation_worklist[:250],
        "patient_trends": patient_trends,
        "patient_trend_summary": patient_trend_summary,
    }


def dashboard_payload(
    records: Iterable[dict[str, Any]],
    filters: AuditFilters | None = None,
    *,
    limit: int = 1000,
) -> dict[str, Any]:
    all_records = list(records)
    filtered = filter_audit_records(all_records, filters or AuditFilters())
    # Aggregate over the WHOLE filtered set. `limit` bounds the row detail sent
    # to the client, not the statistics: previously the slice happened first, so
    # every KPI, donut, bar and timeline silently described only the newest
    # `limit` records while the UI presented them as the totals for the window.
    aggregations = aggregate_audit_dashboard(filtered)
    page = filtered[: max(1, min(int(limit), 5000))]
    return {
        "filters": (filters or AuditFilters()).__dict__,
        "count": len(page),
        "matched": len(filtered),
        "aggregations_cover_all_matched": True,
        "total_unfiltered": len(all_records),
        "aggregations": aggregations,
        "entries": [
            {k: v for k, v in rec.items() if k != "source_record"}
            for rec in page
        ],
    }
