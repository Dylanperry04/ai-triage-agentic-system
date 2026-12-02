from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.agents import ml_prediction_agent
from app.main import app
from app.storage.workflow_run_repository import read_workflow_run

NURSE = {"X-Demo-Role": "triage_nurse", "X-Demo-User": "Intake review"}


@pytest.fixture
def intake(tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "processed_dir", tmp_path)
    for module in ("app.api.case_resolver", "app.storage.entered_cases"):
        monkeypatch.setattr(f"{module}.settings", settings)
    monkeypatch.setenv("AUTH_MODE", "demo")
    for name in ("PATIENT_DATA_MODE", "REAL_PATIENT_DATA", "LOCAL_CREDENTIALED_RESEARCH", "TRUSTED_AUTH_PROXY"):
        monkeypatch.setenv(name, "false")
    monkeypatch.delenv("WEBSITE_SITE_NAME", raising=False)
    return TestClient(app, client=("127.0.0.1", 50000)), tmp_path


def _body(**overrides):
    return {
        "submission_id": str(uuid4()), "chiefcomplaint": "Tight chest when walking",
        "model_complaint_category": "CHEST PAIN", "arrival_time": "2026-03-20T14:10:00+00:00",
        "age": 46, "heartrate": 84, "resprate": 18, "o2sat": 98, "sbp": 120, "dbp": 76,
        "temperature": 36.8, "pain": 3, **overrides,
    }


def _create(client, **inputs):
    response = client.post("/case-intake/cases", headers=NURSE, json=_body(**inputs))
    assert response.status_code == 201, response.text
    return response.json()["case_uid"]


def test_fresh_entry_runs_pinned_catboost_and_reopens_same_audit_evidence(intake):
    client, data = intake
    options = client.get("/case-intake/options", headers=NURSE).json()
    assert options["can_register"]
    assert "CHEST PAIN" in options["complaint_categories"]
    uid = _create(client)
    listed = client.get("/cases?limit=1", headers=NURSE).json()["cases"][0]
    assert listed["case_uid"] == uid
    assert listed["record_origin"] == "staff_entered"
    assert listed["triage"]["chiefcomplaint"] == "Tight chest when walking"
    assert listed["triage"]["temperature_unit"] == "C"
    checklist = client.get(f"/cases/{uid}/mts-checklist", headers=NURSE).json()
    assert checklist["proposal"]["flowchart_id"] == "chest_pain"
    assert checklist["observation_provenance"]["heartrate"]["origin"] == "clinician_entered"

    url = f"/cases/{uid}/assessments?prefer_saved=true"
    first = client.post(url, headers=NURSE)
    assert first.status_code == 200, first.text
    result = first.json()
    assert result["ml_prediction_available"]
    assert set(result["class_probabilities"]) == {"1", "2", "3", "4", "5"}
    assert sum(result["class_probabilities"].values()) == pytest.approx(1)
    run = read_workflow_run(data / "workflow_runs.jsonl", result["workflow_run_id"], uid)
    assert run["input_snapshot"]["presenting_complaint"] == "CHEST PAIN"
    assert run["input_snapshot"]["temperature"] == pytest.approx(98.24)
    assert run["input_snapshot"]["heartrate"] == 84
    assert run["input_snapshot"]["pain"] == 3
    assert run["mts_assessment"]["presenting_complaint"] == "Tight chest when walking"
    assert client.post(url, headers=NURSE).json()["workflow_run_id"] == result["workflow_run_id"]


def test_distinct_new_cases_match_the_pinned_estimator(intake):
    import pandas as pd

    client, data = intake
    bundle = ml_prediction_agent.load_uhl_serving_bundle()
    model = bundle["model"]
    cases = (
        {"age": 53, "heartrate": 73.1, "resprate": 17.4, "o2sat": 98.7, "sbp": 127.2,
         "dbp": 75.6, "temperature": 36.57, "pain": 1},
        {"age": 71, "heartrate": 139.3, "resprate": 31.7, "o2sat": 90.2, "sbp": 92.4,
         "dbp": 58.2, "temperature": 38.19, "pain": 7},
    )
    run_ids = set()
    probabilities = []
    for fields in cases:
        uid = _create(client, **fields)
        url = f"/cases/{uid}/assessments"
        result = client.post(url, headers=NURSE).json()
        assert result["case_uid"] == uid and result["ml_prediction_available"]
        run_id = result["workflow_run_id"]
        run_ids.add(run_id)
        run = read_workflow_run(data / "workflow_runs.jsonl", run_id, uid)
        assert run["input_snapshot"]["heartrate"] == fields["heartrate"]
        assert run["input_snapshot"]["temperature"] == pytest.approx(fields["temperature"] * 9 / 5 + 32)
        frame = pd.DataFrame([run["input_snapshot"]], columns=bundle["raw_input_columns"])
        expected = dict(zip(map(str, model.classes_), model.predict_proba(frame)[0], strict=True))
        assert result["class_probabilities"] == pytest.approx(expected)
        assert client.get(url + "/current", headers=NURSE).json()["assessment"]["workflow_run_id"] == run_id
        probabilities.append(result["class_probabilities"])
    assert len(run_ids) == 2
    assert probabilities[0] != probabilities[1]


def test_outside_model_temperature_identifies_the_measurement_and_keeps_safety(intake):
    client, _ = intake
    uid = _create(client, temperature=24.22, sbp=85.1)
    route = f"/cases/{uid}"
    result = client.post(route + "/assessments", headers=NURSE).json()
    assert result["final_acuity"] == 1
    assert not result["ml_prediction_available"] and not result["class_probabilities"]
    assert "temperature is outside" in result["prediction_input_guidance"]
    triage = client.get(route, headers=NURSE).json()["triage"]
    assert triage["temperature"] == 24.22 and triage["temperature_unit"] == "C"


def test_complaint_change_never_uses_previous_category_or_probability(intake):
    client, data = intake
    uid = _create(client)
    url = f"/cases/{uid}/assessments?prefer_saved=true"
    initial = client.post(url, headers=NURSE).json()
    assert initial["ml_prediction_available"]
    raw = "Wobbly when standing, reason uncertain"
    change = client.post(f"/cases/{uid}/followups", headers=NURSE, json={"updated_complaint": raw})
    assert change.status_code == 200, change.text
    current = client.post(url, headers=NURSE).json()
    assert current["workflow_run_id"] != initial["workflow_run_id"]
    assert not current["ml_prediction_available"] and not current["class_probabilities"]
    assert client.get(f"/cases/{uid}", headers=NURSE).json()["triage"].get("model_complaint_category") is None

    mapped = client.post(f"/cases/{uid}/followups", headers=NURSE,
                         json={"updated_model_complaint_category": "COLLAPSE / FAINT"})
    assert mapped.status_code == 200, mapped.text
    result = client.post(url, headers=NURSE).json()
    assert result["ml_prediction_available"]
    run = read_workflow_run(data / "workflow_runs.jsonl", result["workflow_run_id"], uid)
    assert run["input_snapshot"]["presenting_complaint"] == "COLLAPSE / FAINT"
    triage = client.get(f"/cases/{uid}", headers=NURSE).json()["triage"]
    assert triage["chiefcomplaint"] == raw and triage["model_complaint_category"] == "COLLAPSE / FAINT"
    assert client.get(f"/cases?q={raw[:10]}", headers=NURSE).json()["cases"][0]["case_uid"] == uid


def test_duplicate_entry_is_atomic_and_role_restrictions_are_enforced(intake):
    client, _ = intake
    body = _body()

    def submit():
        return client.post("/case-intake/cases", headers=NURSE, json=body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, retry = list(pool.map(lambda _: submit(), range(2)))
    assert first.status_code == retry.status_code == 201
    assert first.json()["case_uid"] == retry.json()["case_uid"]
    assert client.post("/case-intake/cases", headers=NURSE,
                       json={**body, "age": 51}).status_code == 409
    for role in ("ed_doctor", "security_admin", "governance_auditor"):
        assert client.post("/case-intake/cases", headers={"X-Demo-Role": role},
                           json=_body()).status_code == 403


@pytest.mark.parametrize("changes", [
    {"age": True}, {"heartrate": True}, {"o2sat": 101}, {"temperature": 98.6},
    {"sbp": 55, "dbp": 60}, {"chiefcomplaint": "   "}, {"chiefcomplaint": "abdominal pain"},
    {"model_complaint_category": "Unrecognised"},
])
def test_invalid_or_conflicting_input_is_rejected(intake, changes):
    client, _ = intake
    assert client.post("/case-intake/cases", headers=NURSE, json=_body(**changes)).status_code == 422


def test_missing_and_failed_model_input_are_unavailable(intake, monkeypatch):
    client, _ = intake
    missing = _create(client, pain=None)
    missing_result = client.post(f"/cases/{missing}/assessments", headers=NURSE).json()
    assert not missing_result["ml_prediction_available"] and not missing_result["class_probabilities"]
    valid = _create(client)

    def failure():
        raise OSError("private diagnostic detail")

    monkeypatch.setattr(ml_prediction_agent, "load_uhl_serving_bundle", failure)
    failed_result = client.post(f"/cases/{valid}/assessments", headers=NURSE).json()
    assert not failed_result["ml_prediction_available"] and not failed_result["class_probabilities"]
    assert "private diagnostic detail" not in str(failed_result)


def test_inference_failure_keeps_safety_result_and_supersedes_old_probabilities(intake, monkeypatch):
    client, _ = intake
    uid = _create(client)
    url = f"/cases/{uid}/assessments?prefer_saved=true"
    initial = client.post(url, headers=NURSE).json()
    assert initial["ml_prediction_available"]
    bundle = ml_prediction_agent.load_uhl_serving_bundle()

    def failure(_):
        raise RuntimeError("internal execution error")

    with monkeypatch.context() as outage:
        outage.setattr(bundle["model"], "predict_proba", failure)
        outage.setattr(ml_prediction_agent, "load_uhl_serving_bundle", lambda: bundle)
        change = client.post(f"/cases/{uid}/followups", headers=NURSE, json={"updated_vitals": {"resprate": 36}})
        assert change.status_code == 200, change.text
        result = client.post(url, headers=NURSE).json()
    assert result["workflow_run_id"] != initial["workflow_run_id"]
    assert result["final_acuity"] == 1
    assert not result["ml_prediction_available"] and not result["class_probabilities"]
    assert "internal execution error" not in str(result)
    recovered = client.post(f"/cases/{uid}/assessments", headers=NURSE).json()
    assert recovered["workflow_run_id"] != result["workflow_run_id"]
    assert recovered["ml_prediction_available"]
    assert recovered["final_acuity"] == 1
    reopened = client.get(f"/cases/{uid}/assessments/current", headers=NURSE).json()["assessment"]
    assert reopened["workflow_run_id"] == recovered["workflow_run_id"]


def test_partial_bp_updates_remain_recorded_with_current_model_withheld(intake):
    client, _ = intake
    uid = _create(client)
    route = f"/cases/{uid}/followups"
    assert client.post(route, headers=NURSE, json={"updated_vitals": {"sbp": 65, "dbp": 76}}).status_code == 422
    update = client.post(route, headers=NURSE, json={"updated_vitals": {"sbp": 65}})
    assert update.status_code == 200, update.text
    result = client.post(f"/cases/{uid}/assessments?prefer_saved=true", headers=NURSE).json()
    assert not result["ml_prediction_available"]
    assert "Repeat blood pressure" in result["prediction_input_guidance"]
    assert result["final_acuity"] == 1
    triage = client.get(f"/cases/{uid}", headers=NURSE).json()["triage"]
    assert triage["sbp"] == 65 and triage["dbp"] == 76
