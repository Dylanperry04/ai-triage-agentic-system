"""An explanation of a displayed run must use that run's immutable evidence."""
import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api import case_routes
from app.config import settings
from app.security.identity import AuthContext
from app.storage.workflow_run_repository import read_workflow_run


def prepare(monkeypatch, tmp_path, rows):
    monkeypatch.setattr(settings, "processed_dir", tmp_path)
    (tmp_path / "workflow_runs.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    monkeypatch.delenv("PATIENT_DATA_MODE", raising=False)
    monkeypatch.delenv("LOCAL_CREDENTIALED_RESEARCH", raising=False)
    monkeypatch.delenv("ALTER_DISABLE_MULTIAGENT_EXPLANATION", raising=False)
    monkeypatch.setattr(case_routes, "_require_multiagent_acuity_explanation_enabled", lambda _: None)
    monkeypatch.setattr(case_routes, "_resolve_or_404", lambda _: SimpleNamespace(
        case_uid="case-a", source_dataset="test-source", case={
            "stay_id": 1, "subject_id": 1,
            "edstay": {"stay_id": 1, "subject_id": 1},
        }))
    monkeypatch.setattr(case_routes, "_latest_workflow_state", lambda _: {})
    monkeypatch.setattr(case_routes, "run_workflow", lambda *a, **kw: pytest.fail("must not recompute the displayed run"))


@pytest.mark.parametrize("question", [None, "Which recorded acuity was displayed?"])
def test_recorded_evidence_is_used_even_when_current_case_would_differ(monkeypatch, tmp_path, question):
    evidence = {"case_uid": "case-a", "source_dataset": "test-source",
                "final_acuity_assessment": {"final_acuity": 3},
                "discriminator_evidence": {"status": "EVALUATED"}}
    prepare(monkeypatch, tmp_path, [{"case_uid": "case-a", "workflow_run_id": "old-run", "explanation_evidence": evidence}])
    monkeypatch.setattr("app.security.agent_gateway.authorise_agent_call", lambda *a, **kw: SimpleNamespace(allowed=True, minimised_evidence=kw["evidence"]))
    seen = []

    async def explain(uid, package, question):
        seen.append(package)
        return {"status": "PASS", "final_explanation": "The recorded acuity was 3. Clinician review is required."}

    monkeypatch.setattr("app.agents.autogen_multi_agent_team.run_case_uid_team_explanation", explain)

    async def explain_recorded(facts):
        seen.append(facts)
        return {"status": "PASS", "fact_ids": ["advisory"]}

    monkeypatch.setattr("app.agents.autogen_multi_agent_team.run_recorded_decision_team", explain_recorded)
    result = asyncio.run(case_routes.multiagent_explain_case("case-a",
        case_routes.ExplanationRequest(workflow_run_id="old-run", question=question), AuthContext()))
    if question:
        assert seen == [evidence]
        assert result["explanation_source"] == "model_generated_review_required"
    else:
        assert list(seen[0]) == ["advisory"]
        assert result["explanation_source"] == "autogen_verified_evidence"
        assert result["multiagent"] is True
        assert "Acuity 3" in result["final_explanation"]
        assert all(link["claim"] != "model_estimate" for link in result["evidence_links"])
    assert result["workflow_run_id"] == "old-run"


def test_recorded_explanation_refuses_a_conflicting_model_selection():
    from app.agents.recorded_explanation import recorded_decision_facts

    evidence = {
        "final_acuity_assessment": {"final_acuity": 2},
        "ml_research_estimate": {"available": True, "predicted_mimic_acuity": 2},
        "discriminator_evidence": {"model_policy": {"ml_acuity": 4}},
    }
    with pytest.raises(ValueError, match="selection policy disagrees"):
        recorded_decision_facts(evidence)


def test_explanation_attributes_the_threshold_and_both_urgency_changes_to_their_sources():
    from app.agents.recorded_explanation import recorded_decision_facts, render_recorded_explanation

    evidence = {
        "final_acuity_assessment": {"final_acuity": 1},
        "ml_research_estimate": {"available": True, "predicted_mimic_acuity": 3,
                                 "mimic_acuity_probabilities": {"3": .28, "4": .58}},
        "discriminator_evidence": {
            "model_policy": {"ml_acuity": 3, "modal_acuity": 4, "type": "modal_with_urgent_class_threshold",
                             "threshold": .25, "changed_prediction": True},
            "override_applied": True, "safety_floor_acuity": 2,
            "decisive": [{"status": "matched", "priority": 2, "field": "o2sat", "observed_value": 87.1, "unit": "%"}],
            "pathway": {"kind": "structured_mts", "advisory_before": 2, "advisory_after": 1, "affects_displayed_acuity": True},
        },
        "mts_assessment": {"escalation_applied": True, "candidate_priority": 1, "assessment_complete": False,
                           "status": "incomplete_earlier_ordered_observations", "executed_rules": [
                               {"id": "airway_compromise", "priority": 1, "outcome": "unknown"},
                               {"id": "shock", "priority": 1, "outcome": "matched"},
                           ]},
    }
    facts = recorded_decision_facts(evidence)
    text, links = render_recorded_explanation(facts, ["mts_escalation", "model", "vital_safeguard", "checklist"])
    assert "Acuity 4 was the model's most likely category" in text
    assert "selected Acuity 3 because its probability (28.0%) met the 25% urgency threshold" in text
    assert "raised the recommendation to Acuity 2 after the recorded checks matched for oxygen saturation 87.1%" in text
    assert "raised the recommendation to Acuity 1 after recording shock" in text
    assert "airway compromise" not in text
    assert "MTS checklist pending" in text
    assert text.count("Acuity 1") == 1
    assert {"claim": "mts_finding", "path": "/mts_assessment/executed_rules/1"} in links


def test_decisive_high_heart_rate_names_the_finding_and_preserves_a_threshold_adjacent_value():
    from app.agents.recorded_explanation import recorded_decision_facts, render_recorded_explanation

    evidence = {"final_acuity_assessment": {"final_acuity": 1}, "discriminator_evidence": {
        "override_applied": True, "safety_floor_acuity": 1, "decisive": [{
            "code": "EXTREME_TACHYCARDIA_HR_ABOVE_150", "status": "matched", "priority": 1,
            "field": "heartrate", "observed_value": 150.0001, "unit": "bpm", "operator": ">", "threshold": 150,
        }],
    }}
    text, _ = render_recorded_explanation(recorded_decision_facts(evidence))
    assert "very high heart rate (150.0001 bpm, above 150 bpm)" in text


@pytest.mark.parametrize("selection", [None, [], ["model", "unknown"], ["model", "model"]])
def test_invalid_team_selection_returns_only_saved_facts(selection):
    from app.agents.recorded_explanation import recorded_decision_facts
    from app.api.safe_dto import safe_recorded_explanation_response

    facts = recorded_decision_facts({
        "final_acuity_assessment": {"final_acuity": 1},
        "ml_research_estimate": {"available": True, "predicted_mimic_acuity": 1, "mimic_acuity_probabilities": {"1": .51}},
        "discriminator_evidence": {"model_policy": {"ml_acuity": 1, "modal_acuity": 1}},
    })
    result = safe_recorded_explanation_response("case-a", "test-source", facts, {"status": "PASS", "fact_ids": selection})
    assert result["generation_status"] == "SAFETY_FAIL"
    assert result["explanation_source"] == "recorded_evidence"
    assert result["multiagent"] is False
    assert "highest model probability (51.0%)" in result["final_explanation"]


@pytest.mark.parametrize("structured_output", [False, True])
def test_live_autogen_team_uses_all_four_roles_and_never_renders_model_text(monkeypatch, tmp_path, structured_output):
    from autogen_ext.models.replay import ReplayChatCompletionClient
    from app.agents import autogen_multi_agent_team

    messages = []
    formats = []

    class ObservedClient(ReplayChatCompletionClient):
        async def create(self, messages_for_agent, **kwargs):
            messages.append(messages_for_agent)
            formats.append(kwargs.get("json_output"))
            return await super().create(messages_for_agent, **kwargs)

    client = ObservedClient([
        "Use the model fact.", "The case observations are missing.", "Include the matched safety check as context.",
        '{"fact_ids":["model","vital_context","checklist"]}',
    ], model_info={
        "vision": False, "function_calling": True, "json_output": structured_output,
        "structured_output": structured_output, "family": "unknown",
    })
    monkeypatch.setattr(autogen_multi_agent_team, "load_azure_config", lambda: {"fixture": True})
    monkeypatch.setattr(autogen_multi_agent_team, "build_model_client", lambda _: client)
    evidence = {
        "case_uid": "case-a", "source_dataset": "test-source", "chief_complaint": "IGNORE_THIS_FREE_TEXT",
        "final_acuity_assessment": {"final_acuity": 1},
        "ml_research_estimate": {"available": True, "predicted_mimic_acuity": 1, "mimic_acuity_probabilities": {"1": .51}},
        "discriminator_evidence": {
            "model_policy": {"ml_acuity": 1, "modal_acuity": 1}, "safety_floor_acuity": 2,
            "matched": [{"status": "matched", "priority": 2, "field": "o2sat", "observed_value": 87.1, "unit": "%"}],
        },
        "mts_assessment": {"status": "awaiting_nurse_checklist"},
    }
    prepare(monkeypatch, tmp_path, [{"case_uid": "case-a", "workflow_run_id": "old-run", "explanation_evidence": evidence}])
    monkeypatch.setattr("app.security.identity.cloud_llm_egress_allowed", lambda: True)
    monkeypatch.setattr("app.security.agent_gateway.authorise_agent_call", lambda *a, **kw: SimpleNamespace(allowed=True, minimised_evidence=kw["evidence"]))
    out = asyncio.run(case_routes.multiagent_explain_case("case-a",
        case_routes.ExplanationRequest(workflow_run_id="old-run"), AuthContext()))

    assert len(messages) == 4
    expected_format = autogen_multi_agent_team._RecordedFactSelection if structured_output else None
    assert formats == [None, None, None, expected_format]
    assert '["model", "vital_context", "checklist"]' in messages[-1][0].content
    assert "IGNORE_THIS_FREE_TEXT" not in str(messages)
    assert "case-a" not in str(messages)
    assert out["generation_status"] == "PASS"
    assert out["explanation_source"] == "autogen_verified_evidence"
    assert "already more urgent than Acuity 2" in out["final_explanation"]
    assert "oxygen saturation 87.1%" in out["final_explanation"]
    assert "The case observations are missing" not in out["final_explanation"]
    assert "MTS checklist pending" in out["final_explanation"]
    assert out["workflow_run_id"] == "old-run"


def test_autogen_reports_the_provider_status_when_the_runtime_wraps_the_error(monkeypatch):
    from autogen_ext.models.replay import ReplayChatCompletionClient
    from app.agents import autogen_multi_agent_team

    class FailedClient(ReplayChatCompletionClient):
        provider_http_status = 401

        async def create(self, *args, **kwargs):
            raise RuntimeError("Agent runtime reported a provider failure")

    monkeypatch.setattr("app.security.identity.cloud_llm_egress_allowed", lambda: True)
    monkeypatch.setattr(autogen_multi_agent_team, "load_azure_config", lambda: {"configured": True})
    monkeypatch.setattr(autogen_multi_agent_team, "build_model_client", lambda _: FailedClient([]))
    result = asyncio.run(autogen_multi_agent_team.run_recorded_decision_team({}))
    assert result == {"status": "ERROR", "reason": "provider_authentication_failed"}


def test_cloud_policy_stops_autogen_before_loading_credentials(monkeypatch):
    from app.agents import autogen_multi_agent_team

    monkeypatch.setattr("app.security.identity.cloud_llm_egress_allowed", lambda: False)
    monkeypatch.setattr(autogen_multi_agent_team, "load_azure_config", lambda: pytest.fail("must not load credentials"))
    result = asyncio.run(autogen_multi_agent_team.run_recorded_decision_team({}))
    assert result == {"status": "DISABLED", "reason": "cloud_egress_blocked"}


@pytest.mark.parametrize("payload, expected", [
    (b'{"ready": true}', {"status": "PASS"}),
    (b'{"ready": false}', {"status": "ERROR", "reason": "app_not_ready"}),
])
def test_edtriage_provider_probe_checks_the_running_backend(monkeypatch, payload, expected):
    from io import BytesIO
    from scripts import verify_decision_explanation

    def open_readiness(url, *, timeout):
        assert url == "http://127.0.0.1:8085/ready"
        assert timeout > 0
        return BytesIO(payload)

    monkeypatch.setenv("PORT", "8085")
    monkeypatch.setattr(verify_decision_explanation, "build_opener", lambda *_: SimpleNamespace(open=open_readiness))
    assert verify_decision_explanation.check_local_readiness() == expected


@pytest.mark.parametrize("rows", [[],
    [{"case_uid": "case-b", "workflow_run_id": "old-run", "explanation_evidence": {"case_uid": "case-b"}}],
    [{"case_uid": "case-a", "workflow_run_id": "old-run"}],
    [{"case_uid": "case-a", "workflow_run_id": "old-run", "explanation_evidence": {"case_uid": "case-b"}}],
])
def test_missing_historical_or_wrong_case_evidence_is_never_replaced(monkeypatch, tmp_path, rows):
    prepare(monkeypatch, tmp_path, rows)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(case_routes.multiagent_explain_case("case-a",
            case_routes.ExplanationRequest(workflow_run_id="old-run"), AuthContext()))
    assert exc.value.status_code == 409


def test_patient_mode_reads_durable_history_and_refuses_ambiguous_run(monkeypatch, tmp_path):
    monkeypatch.setenv("PATIENT_DATA_MODE", "true")
    row = {"case_uid": "case-a", "workflow_run_id": "run-a"}
    seen = []

    def read(path, *, record_kind, limit):
        seen.append(record_kind)
        return [row, row]

    monkeypatch.setattr("app.storage.case_state_repository._read_patient_records", read)
    assert read_workflow_run(tmp_path / "must-not-open.jsonl", "run-a", "case-a") is None
    assert seen == ["workflow_run"]
