"""Probe the configured AutoGen team from App Service without reading case data."""

import argparse
import asyncio
import json
from pathlib import Path

from app.agents.autogen_multi_agent_team import run_recorded_decision_team
from app.agents.recorded_explanation import recorded_decision_facts
from app.api.case_routes import _multiagent_acuity_explanation_disabled
from app.api.safe_dto import safe_recorded_explanation_response


async def probe() -> dict:
    # Fixed software-test evidence. This never reads or writes assessments.
    facts = recorded_decision_facts({
        "final_acuity_assessment": {"final_acuity": 3},
        "ml_research_estimate": {"available": True, "predicted_mimic_acuity": 3,
                                 "mimic_acuity_probabilities": {"3": 0.6}},
        "discriminator_evidence": {"model_policy": {"modal_acuity": 3, "ml_acuity": 3}},
        "mts_assessment": {"status": "awaiting_nurse_checklist"},
    })
    generation = ({"status": "DISABLED", "reason": "operator_disabled"} if _multiagent_acuity_explanation_disabled()
                  else await run_recorded_decision_team(facts))
    result = safe_recorded_explanation_response("provider-check", "software-test", facts, generation)
    return {"status": result["generation_status"], "reason": result["generation_reason"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    output = parser.parse_args().output
    result = json.dumps(asyncio.run(probe()))
    if output:
        temporary = output.with_suffix(".tmp")
        temporary.write_text(result, encoding="utf-8")
        temporary.replace(output)
    else:
        print(result)
