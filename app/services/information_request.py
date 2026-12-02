"""Track responses against each item in the active information request."""

from app.security.authz import PERM_PROVIDE_REQUESTED_INFORMATION
from app.security.identity import clinical_attribution_role
from app.services.observation_update import CORE_MEASUREMENTS


GENERAL_REQUEST_FIELD = "Requested information"
_MEASUREMENT_REQUESTS = {
    "repeat vital signs": frozenset(CORE_MEASUREMENTS),
    "repeat vitals": frozenset(CORE_MEASUREMENTS),
    "heart rate": {"heartrate"},
    "respiratory rate": {"resprate"},
    "oxygen saturation": {"o2sat"},
    "spo2": {"o2sat"},
    "blood pressure": {"sbp", "dbp"},
    "systolic blood pressure": {"sbp"},
    "diastolic blood pressure": {"dbp"},
    "temperature": {"temperature"},
    "pain score": {"pain"},
    "clarify pain score": {"pain"},
}


class InformationRequestConflict(ValueError):
    """The submitted response no longer matches an outstanding request item."""


def pending_request_fields(state):
    if not state.get("request_timestamp") or state.get("information_response_received_at"):
        return []
    if "pending_requested_fields" in state:
        return state["pending_requested_fields"] or []
    return state.get("requested_fields") or [GENERAL_REQUEST_FIELD]


def validate_request_responses(state, request_at, responses):
    if not responses:
        return
    pending = pending_request_fields(state)
    if not pending or request_at != state.get("request_timestamp"):
        raise InformationRequestConflict("The information request changed. Reload the case before responding.")
    if any(response["field"] not in pending for response in responses):
        raise InformationRequestConflict("One or more items are no longer requested. Reload the case before responding.")


def information_response_transition(state, *, ctx, now, explicit=(), measured=(), run_id=None, revision=None):
    """Apply explicit responses or exact matching observations to the active request."""
    pending = pending_request_fields(state)
    if not pending:
        return {}, []
    responses = {response["field"]: dict(response) for response in explicit}
    measured = set(measured)
    for field in pending:
        required = _MEASUREMENT_REQUESTS.get(field.strip().casefold())
        if required and required <= measured and field not in responses:
            responses[field] = {
                "field": field, "status": "provided", "recorded_fields": sorted(required),
            }
    if not responses:
        return {}, []

    role = clinical_attribution_role(ctx, PERM_PROVIDE_REQUESTED_INFORMATION)
    entries = []
    for field in pending:
        if field in responses:
            entry = {
                **responses[field], "recorded_at": now, "recorded_by_role": role,
                "information_response_to_request_at": state["request_timestamp"],
            }
            if run_id is not None:
                entry["workflow_run_id"] = run_id
            if revision is not None:
                entry["mts_checklist_revision"] = revision
            entries.append(entry)
    remaining = [field for field in pending if field not in responses]
    update = {
        "pending_requested_fields": remaining,
        "information_responses": [*(state.get("information_responses") or []), *entries],
    }
    if not remaining:
        target = state.get("requesting_role")
        if target not in {"triage_nurse", "ed_doctor"}:
            target = "ed_doctor" if state.get("escalation_status") in {"requested", "confirmed", "pending"} else "triage_nurse"
        update.update(
            information_response_received_at=now,
            information_response_by_role=role,
            information_response_to_request_at=state["request_timestamp"],
            reassessment_target_role=target,
            reassessment_notification_pending=True,
        )
    return update, entries
