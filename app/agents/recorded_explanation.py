"""Build clinician-facing facts from the immutable evidence of a logged assessment."""

from dataclasses import dataclass
import math

from app.rules.discriminators import VITAL_DISCRIMINATORS, _OPERATORS
from app.rules.mts_catalog import CHARTS
from app.rules.mts_presentation import checklist_status_sentence, describe_mts_checklist


_VITAL_MEASUREMENTS = {
    "o2sat": ("oxygen saturation", "%", "%"),
    "heartrate": ("heart rate", "bpm", " bpm"),
    "resprate": ("respiratory rate", "/min", " breaths/min"),
    "sbp": ("systolic blood pressure", "mmHg", " mmHg"),
    "temperature": ("temperature", "C", " °C"),
}
_MTS_LABELS = {rule["id"]: rule["label"] for chart in CHARTS.values() for rule in chart["rules"]}
_VITAL_RULES = {rule.code: rule for rule in VITAL_DISCRIMINATORS}
_CRITERION_TEXT = {"<": "below", ">": "above", ">=": "at or above"}


@dataclass(frozen=True)
class ExplanationFact:
    text: str
    links: tuple[tuple[str, str], ...]
    required: bool = True
    checklist_summary: dict | None = None


def _priority(value):
    if type(value) is int and 1 <= value <= 5:
        return value
    return None


def _probability(value):
    if type(value) in (int, float) and 0 <= value <= 1:
        return value
    return None


def _model_reason(model, selection, ml, *, determines_advisory):
    prefix = f"Acuity {ml} was recommended" if determines_advisory else f"The model selected Acuity {ml}"
    probability = _probability((model.get("mimic_acuity_probabilities") or {}).get(str(ml)))
    confidence = f" ({probability:.1%})" if probability is not None else ""
    links = [("model_estimate", "/ml_research_estimate/predicted_mimic_acuity")]
    modal = _priority(selection.get("modal_acuity"))
    if selection.get("type") == "modal_with_urgent_class_threshold" and selection.get("changed_prediction") is True:
        threshold = _probability(selection.get("threshold"))
        if modal is None or ml >= modal or threshold is None or (probability is not None and probability < threshold):
            raise ValueError("The recorded urgency threshold disagrees with the model estimate")
        links.append(("model_policy", "/discriminator_evidence/model_policy"))
        if probability is not None:
            links.append(("model_probability", f"/ml_research_estimate/mimic_acuity_probabilities/{ml}"))
        return (f"Acuity {modal} was the model's most likely category. "
                f"{prefix} because its probability{confidence} met the {threshold:.0%} urgency threshold.", links)
    if modal == ml:
        links.append(("model_policy", "/discriminator_evidence/model_policy/modal_acuity"))
        if probability is not None:
            links.append(("model_probability", f"/ml_research_estimate/mimic_acuity_probabilities/{ml}"))
        return f"{prefix} because it had the highest model probability{confidence}.", links
    if determines_advisory:
        return f"The recorded model estimate set the recommendation at Acuity {ml}.", links
    return f"{prefix}.", links


def _vital_readings(matches, *, include_trigger=False):
    readings = {}
    for item in matches:
        field = item.get("field")
        description = _VITAL_MEASUREMENTS.get(field)
        value = item.get("observed_value")
        if description and type(value) in (int, float) and math.isfinite(value) and item.get("unit") == description[1]:
            label, _, suffix = description
            rule = _VITAL_RULES.get(item.get("code"))
            if rule and rule.field == field:
                label = rule.label.lower()
            op = item.get("operator")
            threshold = item.get("threshold")
            compare = _OPERATORS.get(op)
            display = round(value, 2)
            if compare and type(threshold) in (int, float) and math.isfinite(threshold):
                if compare(value, threshold) != compare(display, threshold):
                    display = value
                if include_trigger and compare(value, threshold):
                    readings[field] = f"{label} ({display!s}{suffix}, {_CRITERION_TEXT[op]} {threshold:g}{suffix})"
                    continue
            readings[field] = f"{label} {display:g}{suffix}"
    return _join_readings(list(readings.values())[:2 if include_trigger else 3])


def _join_readings(values):
    if len(values) < 2:
        return "".join(values)
    return ", ".join(values[:-1]) + " and " + values[-1]


def _model_input_label(field, value):
    if field == "presenting_complaint":
        return f"the recorded complaint ({value.lower()})"
    if field == "time_bin":
        return f"the recorded arrival time band ({value.lower()})"
    if field == "season":
        return f"the recorded arrival season ({value.lower()})"
    if field == "age":
        return f"age ({value:g} years)"
    if field == "pain":
        return f"pain score ({value:g}/10)"
    if field == "dbp":
        return f"diastolic blood pressure ({value:g} mmHg)"
    label, _, suffix = _VITAL_MEASUREMENTS[field]
    if field == "temperature":
        value = round((value - 32) * 5 / 9, 2)
    return f"{label} ({value:g}{suffix})"


def _model_driver_fact(evidence, acuity):
    if not evidence or evidence["selected_acuity"] != acuity:
        return None
    supports, opposes, links = [], [], []
    for index, item in enumerate(evidence["drivers"]):
        group = supports if item["score_contribution"] > 0 else opposes
        group.append(_model_input_label(item["field"], item["value"]))
        links.append(("model_driver", f"/model_driver_evidence/drivers/{index}"))
    alternative = evidence["comparison_acuity"]
    if supports:
        text = f"In the model, {_join_readings(supports)} favoured Acuity {acuity} over Acuity {alternative}."
        if opposes:
            opposing_inputs = _join_readings(opposes)
            text += f" {opposing_inputs[0].upper() + opposing_inputs[1:]} favoured Acuity {alternative}."
    else:
        text = f"The strongest inputs in the model comparison favoured Acuity {alternative}, including {_join_readings(opposes)}."
    return ExplanationFact(text, tuple(links))


def recorded_decision_facts(evidence, model_drivers=None) -> dict[str, ExplanationFact]:
    """Explain recorded decision stages and retain exact paths into their source."""
    final = evidence.get("final_acuity_assessment")
    if not isinstance(final, dict) or "final_acuity" not in final:
        raise ValueError("The saved assessment has no final decision field")
    advisory = _priority(final["final_acuity"])
    if final["final_acuity"] is not None and advisory is None:
        raise ValueError("The saved assessment has an invalid advisory")
    model = evidence.get("ml_research_estimate") or {}
    available = model.get("available")
    ml = _priority(model.get("predicted_mimic_acuity")) if available is True else None
    if available is True and ml is None:
        raise ValueError("The recorded available model has no valid estimate")
    mts = evidence.get("mts_assessment") or {}
    vital = evidence.get("discriminator_evidence") or {}
    selection = vital.get("model_policy") or {}
    if selection.get("ml_acuity") is not None and (
        _priority(selection["ml_acuity"]) is None or selection["ml_acuity"] != ml
    ):
        raise ValueError("The recorded selection policy disagrees with the model estimate")
    pathway = vital.get("pathway") or {}
    facts = {}
    advisory_links = (("advisory", "/final_acuity_assessment/final_acuity"),)
    floor = _priority(vital.get("safety_floor_acuity"))
    vital_applied = vital.get("override_applied") is True
    mts_applied = mts.get("escalation_applied") is True
    decided_by_vitals = vital_applied and floor == advisory and not mts_applied
    if advisory is None:
        facts["advisory"] = ExplanationFact("This assessment recorded no recommended acuity.", advisory_links)
    elif advisory != ml and not mts_applied and not decided_by_vitals:
        facts["advisory"] = ExplanationFact(f"The recorded recommendation was Acuity {advisory}.", advisory_links)
    if ml is not None:
        reason, links = _model_reason(model, selection, ml, determines_advisory=advisory == ml)
        if advisory == ml:
            links.extend(advisory_links)
        facts["model"] = ExplanationFact(reason, tuple(links))
        driver_fact = _model_driver_fact(model_drivers, ml)
        if driver_fact:
            facts["model_drivers"] = driver_fact
    elif available is False:
        facts["model"] = ExplanationFact("No model estimate was available for this assessment.",
                                         (("model_estimate", "/ml_research_estimate/available"),))
    before_mts = ml
    if vital_applied:
        decisive = [item for item in (vital.get("decisive") or [])
                    if item.get("status") == "matched" and _priority(item.get("priority")) == floor]
        if floor is None or not decisive:
            raise ValueError("The recorded vital safeguard has no valid urgency")
        if ml is not None and floor >= ml:
            raise ValueError("The recorded vital safeguard did not increase urgency")
        before_mts = floor
        readings = _vital_readings(decisive, include_trigger=True)
        action = "raised the recommendation to" if ml is not None else "established"
        detail = f" after the recorded checks matched for {readings}" if readings else " after a recorded vital check matched"
        links = [("vital_safeguard", "/discriminator_evidence/decisive")]
        if decided_by_vitals:
            links.extend(advisory_links)
        facts["vital_safeguard"] = ExplanationFact(
            f"The vital safeguard {action} Acuity {floor}{detail}.",
            tuple(links),
        )
    elif floor is not None and ml is not None and ml <= floor:
        readings = _vital_readings(item for item in (vital.get("matched") or [])
                                  if item.get("status") == "matched" and _priority(item.get("priority")) == floor)
        if readings:
            relation = (f"The model was already more urgent than Acuity {floor}, which the vital checks supported"
                        if ml < floor else f"The vital checks also supported Acuity {floor}")
            facts["vital_context"] = ExplanationFact(
                f"{relation} based on {readings}.",
                (("matched_vitals", "/discriminator_evidence/matched"),),
            )
    elif vital.get("status") == "EVALUATED" and not vital.get("matched") and any(
        item.get("status") == "not_matched" for item in (vital.get("evaluated") or [])
    ):
        facts["vital_context"] = ExplanationFact("No recorded vital measurement triggered a safety escalation.",
                                                  (("vital_checks", "/discriminator_evidence/evaluated"),),
                                                  required=False)
    if mts_applied:
        floor = _priority(mts.get("candidate_priority"))
        if floor is None or floor != advisory or (before_mts is not None and floor >= before_mts):
            raise ValueError("The recorded MTS contribution disagrees with the advisory")
        findings, links = [], []
        for index, rule in enumerate(mts.get("executed_rules") or []):
            if rule.get("outcome") == "matched" and _priority(rule.get("priority")) == floor:
                label = _MTS_LABELS.get(rule.get("id"))
                if label:
                    findings.append(label.lower())
                links.append(("mts_finding", f"/mts_assessment/executed_rules/{index}"))
        if not links:
            raise ValueError("The recorded MTS contribution has no matching rule")
        detail = f" after recording {', '.join(findings[:2])}" if findings else " after a recorded finding matched"
        action = "raised the recommendation to" if before_mts is not None else "established"
        facts["mts_escalation"] = ExplanationFact(
            f"The MTS checklist {action} Acuity {floor}{detail}.",
            (*links, ("mts_contribution", "/mts_assessment/escalation_applied"), *advisory_links),
        )
    elif pathway.get("kind") == "structured_mts" and advisory != before_mts:
        raise ValueError("The recorded advisory disagrees with the applied decision stages")
    if pathway.get("kind") == "structured_mts" and (
        pathway.get("advisory_before") != before_mts
        or pathway.get("advisory_after") != advisory
        or pathway.get("affects_displayed_acuity") is not mts_applied
    ):
        raise ValueError("The recorded pathway disagrees with the applied decision stages")
    summary = describe_mts_checklist(mts)
    if summary:
        links = [("mts_status", "/mts_assessment/status")]
        if summary["pending_discriminators"]:
            if summary.get("confirm_flowchart"):
                links.append(("proposed_flowchart", "/mts_assessment/flowchart_proposal"))
                links.append(("catalog", "/mts_assessment/catalog_sha256"))
            else:
                for field in ("unresolved_discriminators", "conflicting_observations"):
                    if mts.get(field):
                        links.append(("pending_mts_input", f"/mts_assessment/{field}"))
        facts["checklist"] = ExplanationFact(checklist_status_sentence(summary), tuple(links),
                                              checklist_summary=summary)
    return facts


def render_recorded_explanation(facts: dict[str, ExplanationFact], selected: list[str] | None = None):
    if selected is not None:
        if (type(selected) is not list or any(type(key) is not str or key not in facts for key in selected)
                or len(set(selected)) != len(selected)
                or any(fact.required and key not in selected for key, fact in facts.items())):
            raise ValueError("AutoGen selected invalid or incomplete decision facts")
        # Render in clinical sequence even if the team lists the facts out of order.
        facts = {key: fact for key, fact in facts.items() if key in selected}
    return (
        " ".join(fact.text for fact in facts.values()),
        [{"claim": claim, "path": path} for fact in facts.values() for claim, path in fact.links],
    )
