"""Probe the configured AutoGen team from App Service without reading case data."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import re
from unittest.mock import patch
from urllib.request import build_opener, ProxyHandler

from app.agents import autogen_multi_agent_team
from app.agents.recorded_explanation import recorded_decision_facts
from app.api.case_routes import _multiagent_acuity_explanation_disabled
from app.api.safe_dto import safe_recorded_explanation_response


def check_local_readiness() -> dict:
    """Verify the running backend through its read-only loopback endpoint."""
    try:
        port = int(os.environ.get("PORT") or "8000")
        with build_opener(ProxyHandler({})).open(f"http://127.0.0.1:{port}/ready", timeout=35) as response:
            ready = json.load(response)
    except (OSError, ValueError) as error:
        return {"status": "ERROR", "reason": type(error).__name__}
    if not isinstance(ready, dict) or ready.get("ready") is not True:
        return {"status": "ERROR", "reason": "app_not_ready"}
    return {"status": "PASS"}


async def probe() -> dict:
    # Fixed software-test evidence. This never reads or writes assessments.
    facts = recorded_decision_facts({
        "final_acuity_assessment": {"final_acuity": 3},
        "ml_research_estimate": {"available": True, "predicted_mimic_acuity": 3,
                                 "mimic_acuity_probabilities": {"3": 0.6}},
        "discriminator_evidence": {"model_policy": {"modal_acuity": 3, "ml_acuity": 3}},
        "mts_assessment": {"status": "awaiting_nurse_checklist"},
    })
    # AutoGen serializes exceptions across the agent runtime and loses SDK
    # attributes. Capture only structured diagnostics at the model boundary.
    provider_error = {}
    real_builder = autogen_multi_agent_team.build_model_client

    def record_provider_error(error):
        provider_error["type"] = type(error).__name__
        status = getattr(error, "status_code", None)
        if type(status) is int:
            provider_error["http_status"] = status
        code = getattr(error, "code", None)
        if isinstance(code, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,60}", code):
            provider_error["code"] = code

    def build_observed_client(config):
        try:
            client = real_builder(config)
        except Exception as error:
            record_provider_error(error)
            raise
        create = client.create

        async def observed_create(*args, **kwargs):
            try:
                return await create(*args, **kwargs)
            except Exception as error:
                record_provider_error(error)
                raise

        client.create = observed_create
        return client

    with patch.object(autogen_multi_agent_team, "build_model_client", build_observed_client):
        generation = ({"status": "DISABLED", "reason": "operator_disabled"} if _multiagent_acuity_explanation_disabled()
                      else await autogen_multi_agent_team.run_recorded_decision_team(facts))
    result = safe_recorded_explanation_response("provider-check", "software-test", facts, generation)
    return {"status": result["generation_status"], "reason": result["generation_reason"],
            "provider_error": provider_error or None}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--check-runtime", action="store_true")
    args = parser.parse_args()
    runtime = check_local_readiness() if args.check_runtime else None
    result = ({"status": "ERROR", "reason": "app_runtime_not_ready", "provider_error": None}
              if runtime and runtime["status"] != "PASS" else asyncio.run(probe()))
    if runtime:
        result["runtime_readiness"] = runtime
    result = json.dumps(result)
    output = args.output
    if output:
        temporary = output.with_suffix(".tmp")
        temporary.write_text(result, encoding="utf-8")
        temporary.replace(output)
    else:
        print(result)
