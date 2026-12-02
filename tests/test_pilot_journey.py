import csv
import io

from app.analytics.audit_dashboard import AuditFilters, dashboard_payload, filter_audit_records, normalise_audit_records
from app.analytics.audit_journey_export import audit_journey_csv_bytes
from app.security.redaction import redact_for_log


def test_observation_evidence_links_preserve_run_uuids_only():
    run = "53472342-883a-46bc-b237-0293a69f45a8"
    evidence = redact_for_log({
        "previous_workflow_run_id": run,
        "reassessment_workflow_run_id": run,
        "notes": "53472342883",
        "nested": {"previous_workflow_run_id": "53472342883"},
    })
    assert evidence["previous_workflow_run_id"] == evidence["reassessment_workflow_run_id"] == run
    assert "53472342883" not in repr(evidence)


def test_case_intake_and_assessment_export_for_exact_encounter():
    case = {
        "case_uid": "uhl~case-x",
        "source_dataset": "uhl",
        "record_origin": "staff_entered",
        "edstay": {"intime": "2026-11-30T09:00:00+00:00"},
        "triage": {"chiefcomplaint": "Chest discomfort", "heartrate": 95},
        "audit_metadata": {
            "submitted_at_utc": "2026-11-30T09:05:12+00:00",
            "actor_role": "triage_nurse",
            "actor_display_name": "Triage operator",
        },
    }
    other_case = {**case, "case_uid": "uhl~case-xy"}
    records = normalise_audit_records(
        case_intakes=[case, other_case],
        workflow_runs=[{
            "case_uid": case["case_uid"], "workflow_run_id": "run-1",
            "timestamp_utc": "2026-11-30T09:05:50+00:00",
        }],
    )
    filters = AuditFilters(case_uid=case["case_uid"])
    dashboard = dashboard_payload(records, filters)
    assert dashboard["matched"] == 2
    assert dashboard["entries"][1]["action_type"] == "case_registered"
    assert dashboard["entries"][1]["actor_display_name"] == "Triage operator"

    content = audit_journey_csv_bytes(filter_audit_records(records, filters))
    rows = list(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))))
    assert [row["case_uid"] for row in rows] == [case["case_uid"]] * 2
    assert rows[0]["timestamp_utc"] == case["audit_metadata"]["submitted_at_utc"]
    assert rows[0]["source.arrival_at_utc"] == case["edstay"]["intime"]
    assert rows[0]["presenting_complaint"] == "Chest discomfort"
    assert rows[0]["heartrate"] == "95"
    assert rows[1]["workflow_run_id"] == "run-1"
