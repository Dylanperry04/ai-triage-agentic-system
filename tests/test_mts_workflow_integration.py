"""Real application integration; temporary clinical assertions are test fixtures only."""
import pytest
from fastapi.testclient import TestClient
from app.config import settings
from app.main import app
from app.data_pipeline.uhl_repository import get_case_repository
from app.rules.mts_catalog import VERSION, catalog_hash


@pytest.fixture
def client(monkeypatch, tmp_path):
    # Configuration tests reload app.config, replacing its singleton. Bind the
    # current instance at execution time so full-suite runs stay isolated too.
    import sys
    from app.config import settings as current_settings
    monkeypatch.setattr(sys.modules[__name__], "settings", current_settings)
    monkeypatch.setattr("app.api.status_routes.settings", current_settings)
    monkeypatch.setattr("app.config.settings.processed_dir", tmp_path)
    monkeypatch.setenv("AUTH_MODE", "demo")
    for name in ("PATIENT_DATA_MODE", "LOCAL_CREDENTIALED_RESEARCH", "TRUSTED_AUTH_PROXY"):
        monkeypatch.setenv(name, "false")
    return TestClient(app)


def headers(role="triage_nurse"):
    return {"X-Demo-Role": role, "X-Demo-User": "test-observer"}


def uid():
    return next(c["case_uid"] for c in get_case_repository(settings).list_cases()["cases"]
                if c["triage"]["chiefcomplaint"].casefold() == "chest pain")


def checklist(client, case):
    response = client.get(f"/cases/{case}/mts-checklist", headers=headers()).json()
    return {"catalog_version": VERSION, "catalog_sha256": catalog_hash(),
            "flowchart_id": "chest_pain", "flowchart_confirmed": True,
            "expected_revision": response["revision"], "expected_observations_at": response["observations_at"],
            "observations": {"shock": {"state": "assessed", "value": True}}}


def test_nursing_checklist_is_in_exact_run_and_audit_then_can_only_raise_recommendation(client):
    case = uid()
    first = client.post(f"/cases/{case}/assessments", headers=headers()).json()
    body = checklist(client, case)
    saved = client.post(f"/cases/{case}/mts-checklist", headers=headers(), json=body)
    assert saved.status_code == 200, saved.text
    stale = client.post(f"/cases/{case}/mts-checklist", headers=headers(), json=body)
    assert stale.status_code == 409
    response = client.post(f"/cases/{case}/assessments", headers=headers())
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["final_acuity"] == 1
    assert result["final_acuity"] <= first["final_acuity"]
    trace = result["mts_assessment"]
    assert trace["priority"] is None and not trace["assessment_complete"]
    assert trace["candidate_priority"] == 1
    assert trace["unresolved_earlier_discriminators"] == ["airway_compromise", "inadequate_breathing"]
    assert result["mts_assessment"]["matched_discriminators"] == ["shock"]
    from app.storage.workflow_run_repository import read_workflow_run
    row = read_workflow_run(settings.processed_dir / "workflow_runs.jsonl", result["workflow_run_id"], case)
    assert row["mts_assessment"] == result["mts_assessment"]
    assert row["explanation_evidence"]["mts_assessment"] == result["mts_assessment"]
    state = client.get(f"/cases/{case}", headers=headers()).json()["workflow_state"]
    assert state["mts_checklist_requires_assessment"] is False


def test_opening_a_case_saves_one_automatic_run_per_observation_version(client):
    from app.storage.workflow_run_repository import read_workflow_runs

    case = uid()
    path = settings.processed_dir / "workflow_runs.jsonl"
    automatic = f"/cases/{case}/assessments?prefer_saved=true"
    preview = client.post(automatic + "&preview=true", headers=headers()).json()
    assert preview["preview"] is True
    assert not path.exists()
    assert client.post(automatic, headers=headers("ed_nurse")).status_code == 403
    first = client.post(automatic, headers=headers()).json()
    reopened = client.post(automatic, headers=headers()).json()
    assert first["workflow_run_id"] == reopened["workflow_run_id"]
    assert reopened["saved_assessment"] is True
    assert reopened["workflow_state"]["assessment_run_by_role"] == "system"
    saved = client.post(f"/cases/{case}/mts-checklist", headers=headers(), json=checklist(client, case))
    assert saved.status_code == 200
    after_edit = client.post(automatic, headers=headers()).json()
    assert after_edit["workflow_run_id"] != first["workflow_run_id"]
    assert client.post(automatic, headers=headers()).json()["workflow_run_id"] == after_edit["workflow_run_id"]
    audit = read_workflow_runs(path, strict=True)
    assert len(audit) == 2
    for run in audit:
        assert run.assessment_execution_mode == "automatic_case_assessment"
        assert run.performed_by_actor_type == "system"
        assert run.assessment_triggered_by_role == "triage_nurse"
        assert run.assessment_triggered_by_user_id


def test_explanation_lists_only_pending_discriminators_and_updates_on_repeat(client, monkeypatch):
    monkeypatch.setenv("ALTER_DISABLE_MULTIAGENT_EXPLANATION", "true")
    case = uid()
    automatic = f"/cases/{case}/assessments?prefer_saved=true"
    initial = client.post(automatic, headers=headers()).json()
    proposal = initial["mts_checklist_summary"]
    assert proposal["confirm_flowchart"] is True
    assert proposal["flowchart_label"] == "Chest pain"
    assert any(item["label"] == "Airway compromise" for item in proposal["pending_discriminators"])
    body = checklist(client, case)
    body["observations"].update(
        airway_compromise={"state": "repeat_pending"},
        inadequate_breathing={"state": "assessed", "value": False},
    )
    saved = client.post(f"/cases/{case}/mts-checklist", headers=headers(), json=body)
    assert saved.status_code == 200
    pending = client.post(automatic, headers=headers()).json()
    endpoint = f"/cases/{case}/multiagent-explanations"
    explanation = client.post(endpoint, headers=headers(), json={"workflow_run_id": pending["workflow_run_id"]}).json()
    assert explanation["mts_checklist_summary"] == pending["mts_checklist_summary"]
    assert explanation["mts_checklist_summary"]["pending_discriminators"] == [
        {"id": "airway_compromise", "label": "Airway compromise", "state": "repeat_pending"}
    ]
    assert "MTS checklist pending input for 1 discriminator." in explanation["final_explanation"]
    assert "clinician review is required" not in explanation["final_explanation"].lower()
    assert "incomplete" not in explanation["final_explanation"].lower()
    body = saved.json()["checklist"]
    body["observations"]["airway_compromise"] = {"state": "assessed", "value": False}
    assert client.post(f"/cases/{case}/mts-checklist", headers=headers(), json=body).status_code == 200
    completed = client.post(automatic, headers=headers()).json()
    explanation = client.post(endpoint, headers=headers(), json={"workflow_run_id": completed["workflow_run_id"]}).json()
    assert explanation["mts_checklist_summary"]["state"] == "complete"
    assert explanation["mts_checklist_summary"]["pending_discriminators"] == []
    assert "MTS checklist complete." in explanation["final_explanation"]


def test_repeat_pending_does_not_satisfy_requested_information_and_results_preserve_saved_checklist(client):
    from app.api.case_routes import _append_workflow_state
    case = uid()
    _append_workflow_state({"case_uid": case, "case_status": "request_more_info", "requesting_role": "ed_doctor",
        "request_timestamp": "2026-10-01T10:00:00+00:00", "requested_fields": ["Blood test results"],
        "last_vitals_updated_at": "2026-10-01T09:00:00+00:00"})
    body = checklist(client, case)
    body["observations"] = {"airway_compromise": {"state": "repeat_pending"}}
    saved = client.post(f"/cases/{case}/mts-checklist", headers=headers(), json=body)
    assert saved.status_code == 200
    state = client.get(f"/cases/{case}", headers=headers()).json()["workflow_state"]
    assert state["case_status"] == "request_more_info"
    assert not state.get("information_response_received_at")
    assert state["last_vitals_updated_at"] == "2026-10-01T09:00:00+00:00"
    request = client.post(f"/cases/{case}/followups", headers=headers(), json={
        "updated_context": "Blood test result recorded at 10:15.",
    })
    assert request.status_code == 200, request.text
    state = request.json()["workflow_state"]
    assert state["information_response_by_role"] == "triage_nurse"
    assert state["reassessment_target_role"] == "ed_doctor"
    assert state["supporting_information"]["note"] == "Blood test result recorded at 10:15."
    assert request.json()["additional_information"]["acuity_recomputed_from_structured_inputs"] is False
    current = client.get(f"/cases/{case}/mts-checklist", headers=headers()).json()
    assert current["checklist"]["observations"]["airway_compromise"]["state"] == "repeat_pending"
    assert current["revision"] == saved.json()["revision"]
    assert current["observations_at"] == saved.json()["checklist"]["expected_observations_at"]
    run = client.get(f"/cases/{case}/mts-assessment", headers=headers("ed_doctor"),
                     params={"workflow_run_id": state["latest_workflow_run_id"]}).json()
    assert run["mts_assessment"]["observations"]["airway_compromise"]["state"] == "repeat_pending"


def test_consultant_observation_handoff_waits_for_exact_assessment(client, monkeypatch, tmp_path):
    monkeypatch.setenv("NOTIFICATION_BACKEND", "sqlite")
    monkeypatch.setenv("NOTIFICATION_SQLITE_PATH", str(tmp_path / "handoff.sqlite3"))
    monkeypatch.setenv("SMS_ENABLED", "false")
    monkeypatch.setenv("SMS_PUBLISH_ENABLED", "false")
    case = uid()
    automatic = f"/cases/{case}/assessments?prefer_saved=true"
    initial = client.post(automatic, headers=headers()).json()
    review_url = f"/cases/{case}/reviews"
    escalation = client.post(review_url, headers=headers(), json={
        "review_status": "ESCALATION_REQUIRED", "workflow_run_id": initial["workflow_run_id"],
        "review_comment": "Senior assessment requested.",
    })
    assert escalation.status_code == 200, escalation.text
    requested = client.post(review_url, headers=headers("ed_doctor"), json={
        "review_status": "REQUEST_MORE_INFORMATION", "workflow_run_id": initial["workflow_run_id"],
        "requested_fields": ["Repeat vital signs"], "review_comment": "Repeat the respiratory rate.",
    })
    assert requested.status_code == 200, requested.text
    state = client.get(f"/cases/{case}", headers=headers()).json()["workflow_state"]
    assert state["information_request_note"] == "Repeat the respiratory rate."
    nurse_notices = client.get("/notifications", headers=headers()).json()["notifications"]
    assert any(n["case_uid"] == case and n["kind"] == "information_request" for n in nurse_notices)
    body = checklist(client, case)
    body["observations"] = {"resprate": {"state": "assessed", "value": 21}}
    update = client.post(f"/cases/{case}/mts-checklist", headers=headers(), json=body)
    assert update.status_code == 200, update.text

    def consultant_receipts():
        return [n for n in client.get("/notifications", headers=headers("ed_doctor")).json()["notifications"]
                if n["case_uid"] == case and n["kind"] == "triage_review"]

    assert consultant_receipts() == []
    after = client.post(automatic, headers=headers()).json()
    assert after["workflow_run_id"] != initial["workflow_run_id"]
    assert after["workflow_state"]["reassessment_target_role"] == "ed_doctor"
    assert after["workflow_state"]["escalation_status"] == "requested"
    assert len(consultant_receipts()) == 1
    client.post(automatic, headers=headers()).raise_for_status()
    assert len(consultant_receipts()) == 1


def test_saved_explanation_records_verified_drivers_from_the_actual_model(client, monkeypatch):
    from app.ml.decision_drivers import METHOD, saved_model_drivers
    from app.storage.mts_repository import read_records
    from app.storage.workflow_run_repository import read_workflow_run

    case = uid()
    result = client.post(f"/cases/{case}/assessments?prefer_saved=true", headers=headers()).json()
    run_id = result["workflow_run_id"]
    saved = read_workflow_run(settings.processed_dir / "workflow_runs.jsonl", run_id, case, strict=True)
    decision = saved["explanation_evidence"]["ml_research_estimate"]
    assert decision["available"] is True

    async def verify_payload(facts):
        assert facts["model_drivers"].required is True
        return {"status": "PASS", "fact_ids": [key for key, fact in facts.items() if fact.required]}

    monkeypatch.delenv("ALTER_DISABLE_MULTIAGENT_EXPLANATION", raising=False)
    monkeypatch.setattr("app.agents.autogen_multi_agent_team.run_recorded_decision_team", verify_payload)
    response = client.post(f"/cases/{case}/multiagent-explanations", headers=headers(), json={"workflow_run_id": run_id})
    assert response.status_code == 200, response.text
    explanation = response.json()
    drivers = explanation["model_driver_evidence"]
    assert drivers["method"] == METHOD
    assert drivers["selected_acuity"] == decision["predicted_mimic_acuity"]
    assert drivers["comparison_acuity"] != drivers["selected_acuity"]
    assert drivers["drivers"] and all(item["value"] == saved["input_snapshot"][item["field"]] for item in drivers["drivers"])
    assert "in the model" in explanation["final_explanation"].lower()
    audit = next(row for row in read_records("mts_explanation") if row["record_id"] == explanation["explanation_id"])
    assert audit["workflow_run_id"] == run_id
    assert audit["model_driver_evidence"] == drivers
    decision["mimic_acuity_probabilities"]["3"] += 0.02
    assert saved_model_drivers(saved) is None


@pytest.mark.parametrize("role", ["researcher", "ed_nurse", "governance_auditor", "ed_doctor"])
def test_roles_without_nursing_observation_permission_cannot_change_checklists(client, role):
    case = uid()
    response = client.post(f"/cases/{case}/mts-checklist", json=checklist(client, case), headers=headers(role))
    assert response.status_code == 403


def test_explicit_unavailable_measurement_clears_previous_source_value(client):
    case = uid()
    body = checklist(client, case)
    body["observations"] = {"o2sat": {"state": "unavailable", "value": None}}
    assert client.post(f"/cases/{case}/mts-checklist", headers=headers(), json=body).status_code == 200
    current = client.get(f"/cases/{case}", headers=headers()).json()
    assert "o2sat" not in current["triage"]
    result = client.post(f"/cases/{case}/assessments?preview=true", headers=headers()).json()
    assert "o2sat" in result["critical_missing_vitals"]


def test_reference_is_frozen_separate_from_predictions_and_unblinded_labels_are_excluded(client):
    case = uid()
    assessment = client.post(f"/cases/{case}/assessments", headers=headers()).json()
    body = {"case_uid": case, "workflow_run_id": assessment["workflow_run_id"],
        "reference_flowchart": "chest_pain", "reference_category": 2,
        "reference_discriminators": ["cardiac_pain"],
        "reference_method": "unblinded_clinician_review", "reference_provenance": "Explicit test annotation; not real clinical evidence"}
    response = client.post("/research/mts/references", json=body, headers=headers("ed_doctor"))
    assert response.status_code == 200, response.text
    report = client.get("/research/mts/evaluation", headers=headers("governance_auditor")).json()
    assert report["reference_cases"] == 0
    assert report["flowchart_selection"]["accuracy"] is None
    body["reference_method"] = "independent_clinician_review"
    assert client.post("/research/mts/references", json=body, headers=headers("ed_doctor")).status_code == 200
    report = client.get("/research/mts/evaluation", headers=headers("governance_auditor")).json()
    assert report["reference_cases"] == 1
    assert report["flowchart_selection"]["accuracy"] == 1
    assert report["unsupported_clinical_claims"]["explanations_with_unsupported_claims"] is None
    body["reference_discriminators"] = ["invented_discriminator"]
    assert client.post("/research/mts/references", json=body, headers=headers("ed_doctor")).status_code == 422


def test_changed_general_observations_invalidate_checklist_but_preserve_prior_trace(client):
    from app.api.case_routes import _append_workflow_state, _latest_workflow_state
    from app.storage.workflow_run_repository import read_workflow_run
    case = uid()
    assert client.post(f"/cases/{case}/mts-checklist", headers=headers(), json=checklist(client, case)).status_code == 200
    assessment = client.post(f"/cases/{case}/assessments", headers=headers()).json()
    state = _latest_workflow_state(case)
    state.update(latest_triage_updates_at="2026-10-29T23:59:59+00:00", latest_triage_updates={"heartrate": 85})
    _append_workflow_state(state)
    current = client.get(f"/cases/{case}/mts-checklist", headers=headers()).json()
    assert current["checklist"] is None
    assert current["previous_checklist_requires_reassessment"] is True
    preview = client.post(f"/cases/{case}/assessments?preview=true", headers=headers()).json()
    assert preview["mts_assessment"]["status"] == "awaiting_nurse_checklist"
    previous = read_workflow_run(settings.processed_dir / "workflow_runs.jsonl", assessment["workflow_run_id"], case)
    assert previous["mts_assessment"]["matched_discriminators"] == ["shock"]


def test_checklist_rejects_concurrent_general_observation_change(client):
    from app.api.case_routes import _append_workflow_state, _latest_workflow_state
    case = uid()
    body = checklist(client, case)
    state = _latest_workflow_state(case)
    _append_workflow_state({**state, "case_uid": case, "latest_triage_updates_at": "2026-10-29T23:59:59+00:00"})
    assert client.post(f"/cases/{case}/mts-checklist", headers=headers(), json=body).status_code == 409


@pytest.mark.parametrize("profile", ["PATIENT_DATA_MODE", "LOCAL_CREDENTIALED_RESEARCH"])
def test_demo_research_storage_fails_closed_in_protected_profiles(client, monkeypatch, profile):
    monkeypatch.setenv(profile, "true")
    from app.storage.mts_repository import read_records, append_record
    with pytest.raises(RuntimeError, match="not enabled"):
        read_records("mts_reference")
    with pytest.raises(RuntimeError, match="not enabled"):
        append_record("mts_reference", {})


def test_changed_presenting_complaint_uses_current_proposal_when_saving(client):
    from app.api.case_routes import _append_workflow_state, _latest_workflow_state
    case = uid()
    _append_workflow_state({**_latest_workflow_state(case), "case_uid": case,
        "latest_triage_updates": {"chiefcomplaint": "shortness of breath"},
        "latest_triage_updates_at": "2026-10-29T20:00:00+00:00"})
    body = checklist(client, case)
    body.update(flowchart_id="shortness_of_breath_adults", observations={})
    response = client.post(f"/cases/{case}/mts-checklist", headers=headers(), json=body)
    assert response.status_code == 200, response.text


def test_source_recorded_measurements_cannot_be_fabricated(client):
    case = uid()
    body = checklist(client, case)
    body["observations"] = {"heartrate": {"state": "source_recorded", "value": 1}}
    assert client.post(f"/cases/{case}/mts-checklist", headers=headers(), json=body).status_code == 422
    source = client.get(f"/cases/{case}/mts-checklist", headers=headers()).json()["source_triage"]
    body["observations"]["heartrate"]["value"] = source["heartrate"]
    body["observations"]["temperature"] = {"state": "source_recorded", "value": (source["temperature"] - 32) * 5 / 9}
    assert client.post(f"/cases/{case}/mts-checklist", headers=headers(), json=body).status_code == 200


def test_explanation_review_binds_exact_saved_text_and_counts_each_explanation(client):
    from app.storage.mts_repository import save_explanation
    case = uid()
    result = client.post(f"/cases/{case}/assessments", headers=headers()).json()
    run = result["workflow_run_id"]
    first = save_explanation(case, run, {"final_explanation": "First test explanation.", "status": "test_fixture"})
    second = save_explanation(case, run, {"final_explanation": "Second test explanation.", "status": "test_fixture"})
    body = {"case_uid": case, "workflow_run_id": run, "reference_flowchart": "chest_pain",
            "reference_category": 2, "reference_method": "independent_clinician_review",
            "reference_provenance": "Test reference only; no clinical evaluation asserted",
            "explanation_reviewed": True, "explanation_id": "missing-id"}
    assert client.post("/research/mts/references", headers=headers(), json=body).status_code == 409
    for explanation_id, claims in ((first, ["Unsupported test symptom"]), (second, [])):
        body.update(explanation_id=explanation_id, unsupported_claims=claims)
        assert client.post("/research/mts/references", headers=headers(), json=body).status_code == 200
    report = client.get("/research/mts/evaluation", headers=headers("governance_auditor")).json()
    assert report["reference_cases"] == 1
    assert report["unsupported_clinical_claims"]["reviewed_explanations"] == 2
    assert report["unsupported_clinical_claims"]["explanations_with_unsupported_claims"] == 1
    assert report["unsupported_clinical_claims"]["unreviewed_explanations"] == 0


def test_mts_audit_metadata_survives_without_bypassing_identifier_redaction():
    from app.security.redaction import redact_for_log
    from uuid import uuid4
    revision = str(uuid4())
    digest = catalog_hash()
    row = redact_for_log({"checklist_revision": revision, "record_id": revision,
                          "explanation_id": revision, "catalog_sha256": digest,
                          "notes": "Contact nurse@example.org", "name": "Patient Name"})
    assert row["checklist_revision"] == row["record_id"] == row["explanation_id"] == revision
    assert row["catalog_sha256"] == digest
    assert "name" not in row and "nurse@example.org" not in row["notes"]
    unsafe = redact_for_log({"explanation_id": "nurse@example.org", "catalog_sha256": "9" * 64})
    assert "nurse@example.org" not in unsafe["explanation_id"]
    assert "9" * 64 not in unsafe["catalog_sha256"]
    # A valid UUID can contain no hexadecimal letters; it is still opaque
    # metadata rather than a raw numeric identifier and must round-trip.
    numeric_uuid = "12345678-1234-4123-8123-123456789012"
    assert redact_for_log({"record_id": numeric_uuid})["record_id"] == numeric_uuid


def test_missing_ml_preserves_red_finding_and_mts_evaluation(client):
    case = uid()
    body = checklist(client, case)
    body['observations']['airway_compromise'] = {'state': 'assessed', 'value': False}
    body['observations']['inadequate_breathing'] = {'state': 'assessed', 'value': False}
    body['observations']['o2sat'] = {'state': 'unavailable', 'value': None}
    assert client.post(f'/cases/{case}/mts-checklist', headers=headers(), json=body).status_code == 200
    result = client.post(f'/cases/{case}/assessments', headers=headers()).json()
    assert result['final_acuity'] == 1
    assert result['mts_assessment']['recommendation_basis'] == 'documented_safety_or_mts_floor_without_ml'
    assert result['mts_assessment']['priority'] == 1
    reference = {'case_uid': case, 'workflow_run_id': result['workflow_run_id'],
        'reference_flowchart': 'chest_pain', 'reference_category': 1, 'reference_discriminators': ['shock'],
        'reference_method': 'independent_clinician_review', 'reference_provenance': 'Unit test reference only'}
    saved = client.post('/research/mts/references', headers=headers('ed_doctor'), json=reference)
    assert saved.status_code == 200, saved.text
    metrics = client.get('/research/mts/evaluation', headers=headers('governance_auditor')).json()['by_presenting_complaint']['all']
    assert metrics['mts_category']['evaluated_cases'] == metrics['final_category']['evaluated_cases'] == 1
    assert metrics['ml_category']['evaluated_cases'] == 0


@pytest.mark.parametrize(("ml", "shock", "o2sat", "before", "after", "mts_effect", "vital_effect"), [
    (4, True, 97, 4, 1, True, False),
    (4, False, 89, 2, 2, False, True),
    (1, True, 97, 1, 1, False, False),
    (4, False, 97, 4, 4, False, False),
    (None, True, None, None, 1, True, False),
])
def test_recorded_contributions_agree_across_outputs(
    client, monkeypatch, ml, shock, o2sat, before, after, mts_effect, vital_effect
):
    from app.schemas.workflow import MLPredictionResult
    from app.storage.workflow_run_repository import read_workflow_run

    monkeypatch.setattr("app.agents.orchestrator.run_ml_prediction", lambda _: MLPredictionResult(
        prediction_available=ml is not None, predicted_mimic_acuity=ml,
    ))
    case = uid()
    body = checklist(client, case)
    body["observations"]["shock"]["value"] = shock
    body["observations"]["o2sat"] = (
        {"state": "assessed", "value": o2sat} if o2sat is not None
        else {"state": "unavailable", "value": None}
    )
    saved = client.post(f"/cases/{case}/mts-checklist", headers=headers(), json=body)
    assert saved.status_code == 200, saved.text
    result = client.post(f"/cases/{case}/assessments", headers=headers()).json()
    trace = result["mts_assessment"]
    safety = result["discriminator_evidence"]
    assert result["final_acuity"] == after
    assert trace["escalation_applied"] is mts_effect
    assert trace["advisory_before_mts"] == before
    assert safety["override_applied"] is vital_effect
    pathway = safety["pathway"]
    assert pathway["kind"] == "structured_mts"
    assert pathway["affects_displayed_acuity"] is mts_effect
    assert pathway["advisory_before"] == before
    assert pathway["advisory_after"] == after
    run = read_workflow_run(settings.processed_dir / "workflow_runs.jsonl", result["workflow_run_id"], case)
    assert run["discriminator_evidence"] == safety
    assert run["explanation_evidence"]["category_reasoning"]["rules_summary"]["contribution"] == pathway


def test_pinned_explanation_uses_saved_evidence_when_generation_is_disabled(client, monkeypatch):
    from app.storage.mts_repository import read_records

    async def unexpected_cloud_call(*args, **kwargs):
        pytest.fail("Rendering a recorded decision must never invoke AutoGen")

    monkeypatch.setattr("app.agents.autogen_multi_agent_team.run_case_uid_team_explanation", unexpected_cloud_call)
    monkeypatch.setattr("app.agents.autogen_multi_agent_team.run_recorded_decision_team", unexpected_cloud_call)
    monkeypatch.setenv("ALTER_DISABLE_MULTIAGENT_EXPLANATION", "true")
    case = uid()
    body = checklist(client, case)
    body["observations"]["shock"]["note"] = "Invented unsupported symptom"
    body["observations"]["o2sat"] = {"state": "unavailable", "value": None}
    assert client.post(f"/cases/{case}/mts-checklist", headers=headers(), json=body).status_code == 200
    run = client.post(f"/cases/{case}/assessments", headers=headers()).json()["workflow_run_id"]
    body = checklist(client, case)
    body["observations"]["shock"]["value"] = False
    assert client.post(f"/cases/{case}/mts-checklist", headers=headers(), json=body).status_code == 200
    response = client.post(f"/cases/{case}/multiagent-explanations", headers=headers(),
                           json={"workflow_run_id": run})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["explanation_source"] == "recorded_evidence"
    assert result["generation_status"] == "DISABLED"
    assert "established Acuity 1 after recording shock" in result["final_explanation"]
    assert "Invented unsupported symptom" not in result["final_explanation"]
    assert "No model estimate was available" in result["final_explanation"]
    record = next(r for r in read_records("mts_explanation") if r["record_id"] == result["explanation_id"])
    assert record["workflow_run_id"] == run
    assert record["generation_status"] == "DISABLED"
    assert record["explanation"] == result["final_explanation"]
    assert record["evidence_links"] == result["evidence_links"]
    assert any(link["claim"] == "mts_finding" for link in result["evidence_links"])


def test_pinned_explanation_rejects_conflicting_stages(client, monkeypatch):
    case = uid()
    result = client.post(f"/cases/{case}/assessments", headers=headers()).json()
    run_id = result["workflow_run_id"]
    from app.storage import workflow_run_repository
    run = workflow_run_repository.read_workflow_run(settings.processed_dir / "workflow_runs.jsonl", run_id, case)
    evidence = run["explanation_evidence"]
    evidence["final_acuity_assessment"]["final_acuity"] = None
    evidence["ml_research_estimate"].update(available=True, predicted_mimic_acuity=2)
    monkeypatch.setattr(workflow_run_repository, "read_workflow_run", lambda *_: run)
    response = client.post(f"/cases/{case}/multiagent-explanations", headers=headers(),
                           json={"workflow_run_id": run_id})
    assert response.status_code == 409
    assert "inconsistent" in response.json()["detail"]


def test_incomplete_acceptance_requires_explicit_exception_and_rejects_stale_run(client):
    case = uid()
    result = client.post(f'/cases/{case}/assessments', headers=headers()).json()
    review = {'workflow_run_id': result['workflow_run_id'], 'review_status': 'ACCEPTED_AS_PRESENTED'}
    denied = client.post(f'/cases/{case}/reviews', headers=headers(), json=review)
    assert denied.status_code == 422, denied.text
    review['assessment_exception_reason'] = 'Test exception: unavailable observations acknowledged'
    accepted = client.post(f'/cases/{case}/reviews', headers=headers(), json=review)
    assert accepted.status_code == 200, accepted.text
    state = client.get(f'/cases/{case}', headers=headers()).json()['workflow_state']
    assert state['assessment_exception_reason'] == review['assessment_exception_reason']
    assert client.post(f'/cases/{case}/mts-checklist', headers=headers(), json=checklist(client, case)).status_code == 200
    assert client.post(f'/cases/{case}/reviews', headers=headers(), json=review).status_code == 409


def test_checklist_measurements_share_clock_provenance_and_requested_information_handoff(client):
    from app.api.case_routes import _append_workflow_state, _latest_workflow_state
    case = uid()
    _append_workflow_state({'case_uid': case, 'case_status': 'request_more_info', 'requesting_role': 'ed_doctor',
        'request_timestamp': '2026-10-01T10:00:00+00:00', 'last_vitals_updated_at': '2026-10-01T09:00:00+00:00',
        'overdue_vitals_alert_active': True})
    body = checklist(client, case)
    body['observations']['heartrate'] = {'state': 'assessed', 'value': 90}
    response = client.post(f'/cases/{case}/mts-checklist', headers=headers(), json=body)
    assert response.status_code == 200, response.text
    state = _latest_workflow_state(case)
    measured_at = state['last_vitals_updated_at']
    assert measured_at != '2026-10-01T09:00:00+00:00'
    assert state['last_vitals_assessed_fields'] == ['heartrate']
    assert state['last_vitals_update_scope'] == 'partial'
    assert state['reassessment_target_role'] == 'ed_doctor'
    assert state['information_response_to_request_at'] == '2026-10-01T10:00:00+00:00'
    assert state['case_status'] == 'request_more_info'
    assert state['observation_provenance']['heartrate']['recorded_by_role'] == 'triage_nurse'
    body = response.json()['checklist']; body['notes'] = 'Notes-only save does not repeat vitals'
    assert client.post(f'/cases/{case}/mts-checklist', headers=headers(), json=body).status_code == 200
    assert _latest_workflow_state(case)['last_vitals_updated_at'] == measured_at
    current = client.get(f'/cases/{case}/mts-checklist', headers=headers()).json()
    assert current['recorded_triage']['heartrate'] == 90
    assert current['observation_provenance']['heartrate']['observed_at'] == measured_at


def test_separate_explanation_reviews_do_not_displace_reference_and_corrections_are_explicit(client):
    from app.storage.mts_repository import save_explanation
    case = uid()
    run = client.post(f'/cases/{case}/assessments', headers=headers()).json()['workflow_run_id']
    body = {'case_uid': case, 'workflow_run_id': run, 'reference_flowchart': 'chest_pain',
        'reference_category': 2, 'reference_discriminators': ['cardiac_pain'],
        'reference_method': 'independent_clinician_review', 'reference_provenance': 'Unit test independently supplied reference'}
    first = client.post('/research/mts/references', headers=headers(), json=body).json()
    explanation = save_explanation(case, run, {'final_explanation': 'Test explanation only.', 'status': 'test'})
    reviewed = client.post('/research/mts/explanation-reviews', headers=headers(), json={
        'case_uid': case, 'workflow_run_id': run, 'explanation_id': explanation,
        'unsupported_claims': [], 'review_note': 'Test review found no unsupported claims'})
    assert reviewed.status_code == 200, reviewed.text
    history = client.get('/research/mts/references', params={'case_uid': case}, headers=headers()).json()['references']
    assert len(history) == 1 and history[0]['reference_discriminators'] == ['cardiac_pain']
    body['reference_category'] = 3
    assert client.post('/research/mts/references', headers=headers(), json=body).status_code == 409
    body.update(supersedes_record_id=first['record_id'], correction_reason='Explicit test correction')
    assert client.post('/research/mts/references', headers=headers(), json=body).status_code == 200
    body['reference_category'] = 4
    assert client.post('/research/mts/references', headers=headers(), json=body).status_code == 409
    report = client.get('/research/mts/evaluation', headers=headers('governance_auditor')).json()
    assert report['reference_cases'] == 1 and report['unsupported_clinical_claims']['reviewed_explanations'] == 1


@pytest.mark.parametrize("damage", ["orphan", "wrong_case", "wrong_run", "wrong_digest", "missing_digest"])
def test_evaluation_rejects_explanation_reviews_without_exact_saved_evidence(client, damage):
    import hashlib
    from app.rules.decision_policy import system_identity
    from app.storage.mts_repository import append_record

    context = {"case_uid": "test-case", "workflow_run_id": "test-run", "system_identity": system_identity()}
    text = "Exact saved test explanation."
    digest = hashlib.sha256(text.encode()).hexdigest()
    explanation_id = "orphaned-test-id"
    if damage != "orphan":
        explanation_id = append_record("mts_explanation", {**context, "explanation": text,
                                        "explanation_sha256": digest})["record_id"]
    review = {**context, "explanation_id": explanation_id, "explanation_reviewed": True,
              "explanation_sha256": digest, "unsupported_claims": ["Test claim"]}
    if damage == "wrong_case":
        review["case_uid"] = "other-case"
    elif damage == "wrong_run":
        review["workflow_run_id"] = "other-run"
    elif damage == "wrong_digest":
        review["explanation_sha256"] = "a" * 64
    elif damage == "missing_digest":
        review.pop("explanation_sha256")
    append_record("mts_explanation_review", review)
    response = client.get("/research/mts/evaluation", headers=headers("governance_auditor"))
    assert response.status_code == 503
    assert response.json()["code"] == "research_evidence_integrity_error"


def test_evaluation_rejects_orphaned_guideline_reference(client):
    from app.storage.mts_repository import append_record

    append_record("mts_guideline_review", {"case_uid": "test-case", "workflow_run_id": "test-run",
                  "reference_id": "missing-reference", "target": "final_category", "guideline_consistent": True})
    response = client.get("/research/mts/evaluation", headers=headers("governance_auditor"))
    assert response.status_code == 503
    assert response.json()["code"] == "research_evidence_integrity_error"


def test_legacy_combined_review_requires_a_saved_exact_link_to_count(client):
    import hashlib
    from app.rules.decision_policy import system_identity
    from app.storage.mts_repository import append_record

    context = {"case_uid": "test-case", "workflow_run_id": "test-run", "system_identity": system_identity()}
    text = "Exact saved test explanation."
    explanation = append_record("mts_explanation", {**context, "explanation": text,
                                "explanation_sha256": hashlib.sha256(text.encode()).hexdigest()})
    reference = {**context, "reference_flowchart": "chest_pain", "reference_category": 2,
                 "reference_method": "unblinded_clinician_review", "explanation_reviewed": True,
                 "unsupported_claims": ["Test claim"]}
    append_record("mts_reference", {**reference, "explanation_id": explanation["record_id"]})
    append_record("mts_reference", {**reference, "case_uid": "other-case"})
    response = client.get("/research/mts/evaluation", headers=headers("governance_auditor"))
    assert response.status_code == 200, response.text
    result = response.json()["unsupported_clinical_claims"]
    assert result["generated_explanations"] == result["reviewed_explanations"] == 1
    assert result["explanations_with_unsupported_claims"] == 1
    assert result["legacy_reviews_without_exact_link"] == 1


def test_doctor_reads_frozen_trace_and_researcher_cannot_read_clinical_evidence(client):
    case = uid()
    client.post(f'/cases/{case}/mts-checklist', headers=headers(), json=checklist(client, case))
    run = client.post(f'/cases/{case}/assessments', headers=headers()).json()
    url = f'/cases/{case}/mts-assessment?workflow_run_id=' + run['workflow_run_id']
    doctor = client.get(url, headers=headers('ed_doctor'))
    assert doctor.status_code == 200, doctor.text
    assert doctor.json()['mts_assessment'] == run['mts_assessment']
    assert client.get(url, headers=headers('governance_auditor')).status_code == 403
    assert client.get(f'/cases/{case}/mts-assessment?workflow_run_id=wrong', headers=headers()).status_code == 409


def test_journey_export_contains_reference_explanation_and_separate_review_links(client):
    from app.storage.mts_repository import save_explanation
    from app.api.status_routes import _normalised_audit_records
    from app.analytics.audit_journey_export import build_audit_journey_rows
    case = uid()
    run = client.post(f'/cases/{case}/assessments', headers=headers()).json()['workflow_run_id']
    reference = client.post('/research/mts/references', headers=headers(), json={
        'case_uid': case, 'workflow_run_id': run, 'reference_flowchart': 'chest_pain',
        'reference_category': 2, 'reference_method': 'independent_clinician_review',
        'reference_provenance': 'Test reference for export linkage'}).json()['record_id']
    explanation = save_explanation(case, run, {'final_explanation': 'Exact saved test explanation.', 'status': 'test'})
    response = client.post('/research/mts/explanation-reviews', headers=headers(), json={
        'case_uid': case, 'workflow_run_id': run, 'explanation_id': explanation,
        'reference_id': reference, 'unsupported_claims': [], 'review_note': 'Test export judgement'})
    assert response.status_code == 200
    records = _normalised_audit_records()
    events = [r for r in records if r.get('case_uid') == case]
    kinds = {r['record_kind'] for r in events}
    assert {'mts_reference', 'mts_explanation', 'mts_explanation_review'} <= kinds
    rows, columns = build_audit_journey_rows(events)
    saved = next(r for r in rows if r['record_kind'] == 'mts_explanation_review')
    assert saved['workflow_run_id'] == run
    assert saved['source_dataset'] == 'UHL_SYNTHETIC_TRIAGE_VITALS_ACUITY_FINAL_20260402'
    assert saved['source.reference_id'] == reference
    assert saved['source.explanation_id'] == explanation


def test_adherence_cannot_claim_a_completed_mts_decision_that_does_not_exist(client):
    case = uid()
    run = client.post(f'/cases/{case}/assessments', headers=headers()).json()['workflow_run_id']
    reference = client.post('/research/mts/references', headers=headers(), json={
        'case_uid': case, 'workflow_run_id': run, 'reference_flowchart': 'chest_pain',
        'reference_category': 2, 'reference_method': 'independent_clinician_review',
        'reference_provenance': 'Test reference: assessment intentionally incomplete'}).json()['record_id']
    body = {'case_uid': case, 'workflow_run_id': run, 'reference_id': reference,
        'target': 'mts_category', 'guideline_consistent': True, 'review_note': 'Deliberate invalid target test'}
    assert client.post('/research/mts/guideline-reviews', headers=headers(), json=body).status_code == 409
    body['target'] = 'final_category'
    assert client.post('/research/mts/guideline-reviews', headers=headers(), json=body).status_code == 200
