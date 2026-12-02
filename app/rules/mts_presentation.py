"""Staff-facing checklist status derived from the exact assessment trace."""

from app.rules.mts_assessment import MEASURED_DISCRIMINATOR_FIELDS
from app.rules.mts_catalog import CHARTS, catalog_hash


_RULE_LABELS = {rule["id"]: rule["label"] for chart in CHARTS.values() for rule in chart["rules"]}


def describe_mts_checklist(trace: dict | None) -> dict | None:
    if not trace or not trace.get("status"):
        return None

    empty = {"state": "pending_input", "pending_discriminators": [], "confirm_flowchart": False}
    if trace.get("assessment_complete") is True:
        return {**empty, "state": "complete"}
    if trace["status"] in {"select_another_flowchart", "vomiting_blood_requires_flowchart_review"}:
        return {**empty, "state": "pending_flowchart", "select_another_flowchart": True}

    if trace["status"] == "awaiting_nurse_checklist":
        proposed = (trace.get("flowchart_proposal") or {}).get("flowchart_id")
        chart = CHARTS.get(proposed) if trace.get("catalog_sha256") == catalog_hash() else None
        if not chart:
            return {**empty, "state": "pending_flowchart"}
        return {**empty, "confirm_flowchart": True, "flowchart_label": chart["name"],
                "pending_discriminators": [
                    {"id": rule["id"], "label": rule["label"], "state": "not_recorded"}
                    for rule in chart["rules"] if rule.get("applicability") != "paediatric"
                ]}

    unresolved = trace.get("unresolved_discriminators") or trace.get("unresolved_earlier_discriminators") or []
    conflicts = trace.get("conflicting_observations") or []
    observations = trace.get("observations") or {}
    pending = []
    for rule_id in dict.fromkeys([*conflicts, *unresolved]):
        label = _RULE_LABELS.get(rule_id)
        if not label:
            continue
        fields = (rule_id, *MEASURED_DISCRIMINATOR_FIELDS.get(rule_id, ()))
        states = {(observations.get(field) or {}).get("state") for field in fields}
        if rule_id in conflicts:
            state = "needs_clarification"
        elif "repeat_pending" in states:
            state = "repeat_pending"
        elif "unavailable" in states:
            state = "unavailable"
        else:
            state = "not_recorded"
        pending.append({"id": rule_id, "label": label, "state": state})
    return {**empty, "pending_discriminators": pending}


def checklist_status_sentence(summary: dict) -> str:
    if summary["state"] == "complete":
        return "MTS checklist complete."
    if summary["state"] == "pending_flowchart":
        return ("MTS checklist pending selection of another flowchart." if summary.get("select_another_flowchart")
                else "MTS checklist pending flowchart selection.")
    count = len(summary["pending_discriminators"])
    sentence = f"MTS checklist pending input for {count} {'discriminator' if count == 1 else 'discriminators'}." if count else "MTS checklist pending input."
    if summary.get("confirm_flowchart"):
        sentence += f" Confirm the proposed {summary['flowchart_label']} flowchart."
    return sentence
