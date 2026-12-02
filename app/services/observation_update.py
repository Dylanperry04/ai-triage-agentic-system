"""Shared observation provenance, reminder and requested-information transition.

A partial set records exactly which readings were repeated. The existing
case-level reminder means time since any measured vital update, not proof of a
complete set; per-reading timestamps retain the unmeasured items' age.
"""
from app.security.identity import clinical_attribution_role
from app.security.authz import PERM_RECORD_MTS_CHECKLIST

CORE_MEASUREMENTS = ("heartrate", "resprate", "o2sat", "sbp", "dbp", "temperature", "pain")


def changed_vital_summary(previous_triage, changes, *, new_temperature_unit="F"):
    """Keep trends in Fahrenheit and preserve the original readings and units."""
    measurements = []
    for field, value in changes.items():
        previous = previous_triage.get(field)
        change = {"field": field, "previous": previous, "new": value}
        if field == "temperature":
            previous_unit = previous_triage.get("temperature_unit") or "F"
            change.update(unit="F", previous_source_value=previous,
                          previous_source_unit=previous_unit, new_source_value=value,
                          new_source_unit=new_temperature_unit)
            if previous is not None and previous_unit == "C":
                change["previous"] = float(previous) * 9 / 5 + 32
            if value is not None and new_temperature_unit == "C":
                change["new"] = float(value) * 9 / 5 + 32
        measurements.append(change)
    return measurements


def checklist_observation_event(previous_state, previous_triage, changes, revision, temperature_unit):
    if not changes:
        return None
    run_id = previous_state.get("latest_workflow_run_id")
    return {
        "checklist_revision": revision,
        "previous_acuity": previous_state.get("latest_system_acuity") if run_id else None,
        "previous_assessment_at": previous_state.get("latest_assessment_at") if run_id else None,
        "previous_workflow_run_id": run_id,
        "changed_vitals": changed_vital_summary(previous_triage, changes, new_temperature_unit=temperature_unit),
    }


def observation_transition(previous, *, ctx, now, assessed_measurements):
    fields = sorted(set(assessed_measurements) & set(CORE_MEASUREMENTS))
    role = clinical_attribution_role(ctx, PERM_RECORD_MTS_CHECKLIST)
    provenance = dict(previous.get("observation_provenance") or {})
    for field in fields:
        provenance[field] = {"origin": "clinician_entered", "observed_at": now,
            "recorded_at": now, "recorded_by": getattr(ctx, "user_id", None),
            "recorded_by_role": role}
    result = {"observation_provenance": provenance}
    if fields:
        result.update(last_vitals_updated_at=now, last_vitals_checked_at=now,
            last_vitals_assessed_fields=fields, last_vitals_update_scope="partial" if len(fields) < 7 else "complete_set",
            overdue_vitals_alert_active=False, overdue_vitals_acknowledged_at=None)
    return result
