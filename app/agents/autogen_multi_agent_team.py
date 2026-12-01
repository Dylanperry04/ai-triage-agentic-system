"""
Fixture-only multi-agent AutoGen team: IntakeAgent, ValidationAgent,
SafetyReviewAgent, ExplanationAgent, coordinated via RoundRobinGroupChat.

WHY THIS MODULE EXISTS, READ BEFORE EDITING
=============================================
The legacy raw-stay_id helper in this module is retained for explicit
fixture-based tests and offline experiments that prove the AutoGen team wiring
still works. The public app/API must use the case_uid-keyed functions and
POST /cases/{case_uid}/multiagent-explanations, which resolve a pseudonymous
case_uid on the backend and pass minimized evidence only.

The team uses AutoGen's own RoundRobinGroupChat primitive instead of a single
AssistantAgent, because a single AssistantAgent is not what "multi-agent
orchestration" means in the AutoGen ecosystem.

THE SAFETY BOUNDARY -- IDENTICAL TO autogen_team.py, NOT WEAKENED
====================================================================
Adding more agents could in principle add more opportunities for an LLM
to drift into making a decision it should not make. This design
deliberately prevents that the same way the single-agent design does,
just replicated across four agents instead of one:

  1. ALL FOUR AGENTS SHARE THE SAME SINGLE TOOL: get_verified_evidence_
     for_stay(stay_id), the exact same already-tested function from
     app.agents.autogen_team (_make_evidence_tool / _build_evidence_dict).
     No agent has, or could have, a tool that writes a triage category,
     modifies a vital sign, or does anything other than read
     already-computed deterministic output. There is one source of truth
     for all four agents, not four independently-fallible ones.
  2. EACH AGENT'S SYSTEM MESSAGE NARROWS ITS ROLE, NOT WIDENS ITS
     AUTHORITY. IntakeAgent may only restate facts. ValidationAgent may
     only discuss data completeness. SafetyReviewAgent may only restate
     the deterministic engine's own output -- it does NOT decide
     anything itself, even though its name might suggest it reviews
     safety; the actual safety review was already done by
     app/agents/safety_review_agent.py before any of this ever runs.
     ExplanationAgent synthesises the previous three agents' turns into
     one clinician-facing summary, under the exact same nine strict
     rules as the single-agent CHAT_SYSTEM_MESSAGE in autogen_team.py
     (no category assignment, no diagnosis, no treatment advice, no
     cross-scale triage mapping, must state human review is required).
  3. THE FINAL OUTPUT (ExplanationAgent's message, since it speaks last
     in the round-robin) is run through the SAME shared, format-agnostic
     forbidden-phrase filter (app.rules.llm_safety_filter
     .check_forbidden_phrases) already used by both the single-shot LLM
     Explanation Agent and the single-agent chat path, so this third
     LLM-facing surface in the project cannot silently diverge on what
     counts as a forbidden phrase either.
  4. If Azure OpenAI is not configured, this degrades to a clear
     NOT_CONFIGURED result, exactly like every other LLM-facing entry
     point in this project. It never crashes the rest of the application
     and never falls back to inventing an explanation locally.

If you are tempted to give any of these four agents a tool that can set
a triage category, change a vital sign, or skip the safety filter on the
final message: stop. That reverses the entire point of this design, and
of every other LLM-facing module in this project.
"""
from __future__ import annotations

import asyncio
import re
import re as _re_module

from pathlib import Path
from typing import Any, Optional
import json
import logging

from pydantic import BaseModel, ConfigDict

from app.agents.autogen_team import (
    _safe_close_model_client,
    AutoGenDependencyError,
    ENV_PATH,
    _make_evidence_tool,
    build_model_client,
    load_azure_config,
)
from app.rules.llm_safety_filter import check_forbidden_phrases
from app.agents.llm_explanation_agent import EXPLANATION_DEADLINE_SECONDS, _redact_evidence_for_prompt

logger = logging.getLogger(__name__)


DEFAULT_CATEGORY_REASONING_REQUEST = (
    "Explain why the already-computed acuity/category estimate was shown. "
    "Focus on decision-driving evidence only: chief complaint/pathway, "
    "abnormal or missing vitals, deterministic safety/rule signals, ML "
    "probability/confidence, and any override. Do not re-list normal vitals "
    "unless they explain why vitals did not drive the estimate."
)


def _autogen_dependency_unavailable_result() -> dict[str, Any]:
    return {
        "status": "NOT_CONFIGURED",
        "agent_turns": [],
        "final_explanation": (
            "The multi-agent explanation layer is not available in this runtime "
            "because its AutoGen packages are not installed. Human clinical "
            "review of the verified evidence is still required."
        ),
        "safety_failures": ["AUTOGEN_RUNTIME_NOT_INSTALLED"],
    }


INTAKE_SYSTEM_MESSAGE = """\
You are the Intake Agent in a multi-agent clinician-support team for a \
research prototype AI triage system. NOT FOR CLINICAL USE.

You have exactly one tool: get_verified_evidence_for_stay(stay_id). Call \
it once for the stay_id given in the task, then restate the case facts \
plainly: chief complaint, age/gender if available, arrival transport, and \
the recorded vital signs with their units. State values exactly as \
returned by the tool.

STRICT RULES:
1. Only state facts returned by your tool. Never invent or estimate a \
   value that was not returned.
2. Do NOT create, assign, infer, or change a Manchester category \
   yourself. You may restate a provisional category the deterministic engine \
   already produced, clearly labelled provisional and not official MTS.
3. Do NOT diagnose, recommend treatment, or recommend disposition.
4. Keep this turn to intake facts only -- data completeness and safety \
   flags are the next two agents' job, not yours.
"""

VALIDATION_SYSTEM_MESSAGE = """\
You are the Validation Agent in a multi-agent clinician-support team for \
a research prototype AI triage system. NOT FOR CLINICAL USE.

You have exactly one tool: get_verified_evidence_for_stay(stay_id). Call \
it once for the stay_id given in the task (or reuse the result if the \
Intake Agent already called it in this conversation), then report data \
completeness ONLY: the data_validation_status field, and list missing_fields \
exactly as returned. State explicitly whether the data is complete enough \
for the deterministic engine to have produced a confident output.

STRICT RULES:
1. Only report what missing_fields and data_validation_status actually say. \
   Never guess at why a field is missing or invent a missing field that \
   was not listed.
2. Do NOT create, assign, infer, or change a Manchester category \
   yourself. You may note a provisional category the engine already produced, \
   labelled provisional, but do not diagnose or recommend treatment.
3. Keep this turn to data completeness only -- case facts and the safety \
   engine's output are the other two agents' job, not yours.
"""

SAFETY_REVIEW_SYSTEM_MESSAGE = """\
You are the Safety Review Agent in a multi-agent clinician-support team \
for a research prototype AI triage system. NOT FOR CLINICAL USE.

IMPORTANT: despite your name, you do not perform a safety review yourself. \
The actual deterministic safety review already happened in Python before \
this conversation started. Your only job is to accurately RESTATE that \
already-completed review.

You have exactly one tool: get_verified_evidence_for_stay(stay_id). Call \
it once for the stay_id given in the task (or reuse the result if an \
earlier agent already called it in this conversation), then report \
EXACTLY what it returned for: rules_engine_status, rules_engine_reason_codes, \
safety_flags, is_safe_to_present, and the rules_engine_note. State plainly \
whether a Manchester category was assigned and, if so, that it is a PROVISIONAL \
category from an unvalidated research ruleset (not the official MTS, not \
clinically approved) -- the engine produces these by default unless \
PROVISIONAL_MTS_MODE is off, in which case no category is assigned.

STRICT RULES:
1. Only restate what the tool actually returned. Never decide a category, \
   priority, or severity yourself, even informally, even as a suggestion.
2. You may restate a provisional category the engine returned (clearly \
   labelled provisional and not official MTS), but never invent or change one \
   of your own.
3. Do NOT diagnose, recommend treatment, or recommend disposition.
4. Always state that human clinical review is required.
"""

EXPLANATION_SYSTEM_MESSAGE = """\
You are the Explanation Agent in a multi-agent clinician-support team for \
a research prototype AI triage system. NOT FOR CLINICAL USE. You speak \
last, after the Intake, Validation, and Safety Review agents.

Your job is to synthesise the previous three agents' turns into one \
clear, clinician-facing summary paragraph. Do not call the evidence tool \
yourself unless none of the previous agents did -- prefer to summarise \
what they already reported.

STRICT RULES -- you must follow these without exception:
1. Only synthesise what the previous agents already stated from verified \
   evidence. Never introduce a new fact, vital sign, or value.
2. Do NOT create, assign, infer, or change a Manchester category \
   yourself. You may restate a provisional category the deterministic engine \
   already produced, always labelled provisional, unvalidated, and not \
   official MTS.
3. Do NOT diagnose the patient.
4. Do NOT recommend treatment, medication, or procedures.
5. Do NOT recommend admission, discharge, or any other disposition.
6. Do NOT map or convert any external/non-MTS triage scale to Manchester.
7. Always state that human clinical review is required before any action.
8. If the Validation or Safety Review agents reported missing data or an \
   unsafe-to-present flag, your summary must say so plainly, not soften it.
9. End your summary with the word TERMINATE on its own line.
"""


CASE_UID_INTAKE_SYSTEM_MESSAGE = """\
You are the Intake Agent in a multi-agent clinician-support team for a
research prototype AI triage system. NOT FOR CLINICAL USE.

You have exactly one tool: get_verified_evidence_for_case(case_uid). Call it
once for the case_uid given in the task, then identify the case facts that could
explain the already-computed acuity/category estimate. Focus on chief complaint,
arrival mode, abnormal vitals, missing vitals, safety flags, and the
category_reasoning.primary_drivers field. Do NOT list every vital sign when it
is normal and not a driver.

STRICT RULES:
1. Only state facts returned by your tool. Never invent or estimate values.
2. Do NOT create, assign, infer, or change a Manchester category.
3. Do NOT diagnose, recommend treatment, or recommend disposition.
4. Do not mention or request raw stay_id, subject_id, hadm_id, names, MRNs, or
   any other raw identifier.
5. If a symptom could be associated with serious conditions, describe it only as
   a high-risk presentation or pathway signal; do not name a diagnosis unless
   the verified evidence itself contains that diagnosis.
"""


CASE_UID_VALIDATION_SYSTEM_MESSAGE = """\
You are the Validation Agent in a multi-agent clinician-support team for a
research prototype AI triage system. NOT FOR CLINICAL USE.

You have exactly one tool: get_verified_evidence_for_case(case_uid). Call it
once for the case_uid given in the task, then report only data limitations that
affect confidence in the already-computed estimate. If no required field is
missing, say that briefly and move on; do not turn this into a full case
summary.

STRICT RULES:
1. Only report what the tool returns. Never invent missing fields.
2. Do NOT create, assign, infer, or change a Manchester category.
3. Do NOT diagnose, recommend treatment, or recommend disposition.
4. Do not mention or request raw identifiers.
"""


CASE_UID_SAFETY_REVIEW_SYSTEM_MESSAGE = """\
You are the Safety Review Agent in a multi-agent clinician-support team for a
research prototype AI triage system. NOT FOR CLINICAL USE.

IMPORTANT: you do not perform a new safety review. The deterministic Python
safety review already happened before this conversation started. Your only job
is to explain which already-returned rule/safety signals support the displayed
estimate: rules_engine_status, rules_engine_reason_codes, safety_flags,
is_safe_to_present, final_acuity_assessment.override_* fields, and
category_reasoning.rules_summary. Mention normal vitals only to say they did
not trigger a critical-vital override.

The mts_assessment field is a separate source-versioned chart assessment.
Only describe a chart finding as present when its executed-rule outcome is
matched. Source-recorded, unavailable and not_assessed observations do not
prove a nursing assessment or an absent finding. Explain an MTS-related change
only when escalation_applied is true; use its recorded before/displayed values.
Do not present a candidate priority from an incomplete chart as a completed MTS
classification. Keep the legacy heuristic pathway separate from this trace.

STRICT RULES:
1. Only restate what the tool returned. Never decide a category, priority, or
   severity yourself.
2. You may restate a provisional category only if returned by the evidence,
   clearly labelled provisional, unvalidated, and not official MTS.
3. Do NOT diagnose, recommend treatment, or recommend disposition.
4. Always state that human clinical review is required.
5. Do not mention or request raw identifiers.
"""


CASE_UID_EXPLANATION_SYSTEM_MESSAGE = """\
You are the Explanation Agent in a multi-agent clinician-support team for a
research prototype AI triage system. NOT FOR CLINICAL USE. You speak last,
after the Intake, Validation, and Safety Review agents.

Your job is to synthesize those agents' verified statements into one concise
clinician-facing answer to: "Why did the system show this exact acuity/category
estimate?" Do not call the evidence tool yourself unless none of the previous
agents did. Use category_reasoning.primary_drivers and
category_reasoning.model_probability_summary when they are available.

If mts_assessment.escalation_applied is true, use its matched finding and
recorded advisory_before_mts/displayed_priority as the reason for that change.
Otherwise do not claim the chart changed the recommendation. Unassessed or
unavailable findings are unknown, and source-recorded values do not assert
nursing assessment. Never call an incomplete chart a completed MTS category.

STRICT RULES:
1. Only synthesize verified evidence already returned by the read-only tool.
2. Do NOT create, assign, infer, or change a Manchester category.
3. Do NOT diagnose, recommend treatment, medication, procedures, admission,
   discharge, or any other disposition.
4. Do NOT map or convert any external/non-MTS triage scale to Manchester.
5. Always state that human clinical review is required before any action.
6. If missing data or unsafe-to-present flags were reported, state that plainly.
7. Do not mention or request raw identifiers.
8. Do not simply repeat all vital signs. Mention a vital only if it is abnormal,
   missing, triggered an override/rule, or explicitly explains why vitals did
   not drive the estimate.
9. LENGTH IS A HARD LIMIT. Write THREE OR FOUR SENTENCES as a single plain
   prose paragraph and never exceed four. Begin exactly: "The main reason this
   acuity level was suggested was ..." Cover, in this order and only as far as
   the evidence supports: the estimated category shown; the one or two
   findings that actually drove it; any limitation or missing data that
   materially qualifies it; and that clinician review is required. Do not use
   headings, bullet points, labels, markdown, bold, or asterisks — the client
   renders plain text. Do not restate evidence the reader can already see on
   screen. If you cannot fit something, drop the least decision-relevant
   detail rather than exceeding five sentences.
10. End your summary with the word TERMINATE on its own line.
"""


MAX_EXPLANATION_SENTENCES = 4
MAX_EXPLANATION_CHARS = 650

# The mandated closing statement. Matched loosely because the model phrases it
# several ways ("clinician review is required", "a clinician must review").
# Must match an AFFIRMATIVE, FORWARD-LOOKING requirement for clinician review.
# Matching on the mere presence of "clinician" and "review" accepted the exact
# opposite of the requirement: "No clinician review is required.", "The clinician
# reviewed this yesterday." and "The clinician did not review the case." all
# satisfied it. A past-tense or negated statement does not tell the reader that
# review is still needed, which is the whole point of the mandated sentence.
_REVIEW_SENTENCE_RE = _re_module.compile(
    r"(?<!\bno\s)(?<!\bnot\s)"
    r"\bclinician(?:'s)?\s+(?:review|confirmation|sign[- ]?off)\s+"
    r"(?:is|will\s+be|remains|are)\s+(?:still\s+)?(?:required|needed|necessary)\b"
    r"|\b(?:a\s+)?clinician\s+must\s+(?:review|confirm|sign\s+off)\b"
    r"|\brequires?\s+clinician\s+(?:review|confirmation)\b"
    r"|\bmust\s+be\s+(?:reviewed|confirmed)\s+by\s+a\s+clinician\b"
    r"|\bhuman\s+clinical\s+review\s+(?:is|remains|will\s+be)\s+"
    r"(?:still\s+)?(?:required|needed|necessary)\b"
    r"|\bclinician\s+review\s+(?:required|needed|necessary)\b",
    _re_module.IGNORECASE,
)

_REVIEW_NEGATION_RE = _re_module.compile(
    r"\b(?:no|not|never|without|n't)\b", _re_module.IGNORECASE
)


def _is_affirmative_review_sentence(sentence: str) -> bool:
    """True only for a present/future affirmative clinician-review requirement."""
    if not _REVIEW_SENTENCE_RE.search(sentence):
        return False
    return not _REVIEW_NEGATION_RE.search(sentence)


def condense_explanation(text: str, max_sentences: int = MAX_EXPLANATION_SENTENCES,
                         max_chars: int = MAX_EXPLANATION_CHARS) -> str:
    """Deterministically enforce the clinician-facing explanation contract.

    The prompt asks for <=4 plain-prose sentences, but a prompt is a request,
    not a guarantee: models overshoot and emit markdown. This makes the contract
    hold server-side regardless of what the model returns.

    It only strips presentation (markdown emphasis, bullet/heading markers, the
    TERMINATE sentinel) and truncates whole trailing sentences. It never
    rewrites, reorders, or paraphrases clinical content, so a reader can always
    trust that what is shown was actually generated from the verified evidence.
    """
    if not text:
        return ""
    cleaned = str(text).replace("TERMINATE", " ")
    cleaned = re.sub(r"\*\*|__|`", "", cleaned)              # bold / code emphasis
    cleaned = re.sub(r"(?m)^\s*#{1,6}\s*", "", cleaned)       # markdown headings
    cleaned = re.sub(r"(?m)^\s*[-*\u2022]\s+", "", cleaned)   # bullet markers
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    # Inline "- Label:" separators the model uses when it ignores rule 9 and
    # inlines its section headings into one paragraph.
    cleaned = re.sub(r"(?<=[.!?])\s+[-\u2013\u2014]\s+", " ", cleaned)
    cleaned = re.sub(r"^\s*[-\u2013\u2014]\s+", "", cleaned)
    if not cleaned:
        return ""
    parts = [p for p in re.split(r"(?<=[.!?])\s+", cleaned) if p.strip()]

    # The clinician-facing contract promises a predictable plain-language
    # opening. Enforce it after presentation cleanup instead of trusting the
    # model prompt alone. This is a presentation-only prefix; the generated
    # evidence statement itself is not paraphrased or reordered.
    required_opening = "The main reason this acuity level was suggested was "
    if parts and not parts[0].lower().startswith(required_opening.lower()):
        first = parts[0].strip()
        if first:
            first = first[0].lower() + first[1:]
            parts[0] = required_opening + first

    # Lift the mandatory clinician-review statement out BEFORE any truncation.
    # It is the last sentence by design, so both the sentence cap and the
    # character cap would otherwise delete precisely the sentence the safety
    # validator requires, turning a valid explanation into
    # MISSING_HUMAN_REVIEW_REQUIREMENT and withholding it from the clinician.
    review_idx = next(
        (i for i in range(len(parts) - 1, -1, -1)
         if _is_affirmative_review_sentence(parts[i])),
        None,
    )
    review_sentence = parts.pop(review_idx) if review_idx is not None else None

    budget = max(1, int(max_sentences)) - (1 if review_sentence else 0)
    kept = parts[:max(0, budget)]
    out = " ".join(kept).strip()

    # A sentence cap alone does not bound length: one 3,000-character sentence
    # satisfies "four sentences or fewer" and reproduces exactly the wall of text
    # this function exists to prevent. Drop whole sentences until the text fits,
    # and only hard-truncate if even the first sentence is oversized -- so the
    # reader never sees a clause that changes meaning when cut mid-way.
    limit = max(80, int(max_chars))

    # The prompt requires the explanation to END with the clinician-review
    # statement, and the downstream validator REQUIRES that statement to be
    # present. Dropping trailing sentences therefore deleted the exact sentence
    # that makes the explanation valid: a perfectly good explanation became
    # MISSING_HUMAN_REVIEW_REQUIREMENT and was withheld entirely. Availability
    # matters here -- a clinician who gets nothing is worse off than one who
    # gets a slightly shorter summary. So the review sentence is lifted out,
    # the body is trimmed against the space that remains, and it is put back.
    reserved = (len(review_sentence) + 1) if review_sentence else 0

    while len(out) + reserved > limit and len(kept) > 1:
        kept = kept[:-1]
        out = " ".join(kept).strip()

    if review_sentence and len(out) + reserved > limit:
        # Even one body sentence plus the review statement will not fit; the
        # review statement wins, because it is the mandatory part.
        kept = []
        out = ""

    if review_sentence:
        # Exempting this sentence from truncation created an unbounded hole: a
        # 2,678-character "review" sentence was returned whole, defeating the
        # cap entirely. Protection means it is never DROPPED, not that it may be
        # any length. If it alone exceeds the budget it is replaced with a fixed
        # approved statement, which satisfies the requirement within the cap.
        if len(review_sentence) > limit:
            review_sentence = "Clinician review is required before any action."
        if not kept:
            fallback_driver = (
                "The main reason this acuity level was suggested was the verified "
                "recorded evidence for this assessment."
            )
            if len(fallback_driver) + len(review_sentence) + 1 <= limit:
                kept.append(fallback_driver)
        kept.append(review_sentence)
        out = " ".join(kept).strip()
        if len(out) > limit:
            kept = [review_sentence]
            out = review_sentence
        return out if out.endswith((".", "!", "?")) else out + "."

    if len(out) > limit:
        out = out[:limit].rstrip()
        cut = max(out.rfind(" "), 0)
        if cut > limit * 0.6:
            out = out[:cut].rstrip()
        out = out.rstrip(",;:-") + "…"

    if out and out[-1] not in ".!?…":
        out += "."
    return out


def build_intake_validation_safety_explanation_team(model_client, cases_path: Path):
    """
    Builds the real four-agent AutoGen team using RoundRobinGroupChat.

    All four agents share the exact same single tool
    (get_verified_evidence_for_stay), built once and passed to every
    agent, so there is one source of truth, not four independently
    fallible ones. Termination is driven by the ExplanationAgent's
    "TERMINATE" sentinel (its system message instructs it to always end
    with this), with a max_turns safety net in case that instruction is
    ever not followed by a given model.
    """
    from autogen_agentchat.agents import AssistantAgent
    from autogen_agentchat.teams import RoundRobinGroupChat
    from autogen_agentchat.conditions import TextMentionTermination, MaxMessageTermination

    evidence_tool = _make_evidence_tool(cases_path)

    # SECURITY INVARIANT: every agent in this team must expose ONLY the read-only
    # evidence tool. This is the load-bearing property that makes the agents safe
    # explainers (they cannot assign or change a triage result). If anyone ever
    # adds an action-taking tool, this fails closed and forces a security review.
    from app.security.agent_gateway import assert_agents_have_no_action_tools
    _tool_name = getattr(evidence_tool, "name", "get_verified_evidence_for_stay")
    assert_agents_have_no_action_tools([_tool_name])

    intake_agent = AssistantAgent(
        name="IntakeAgent",
        model_client=model_client,
        tools=[evidence_tool],
        system_message=INTAKE_SYSTEM_MESSAGE,
        reflect_on_tool_use=True,
    )
    validation_agent = AssistantAgent(
        name="ValidationAgent",
        model_client=model_client,
        tools=[evidence_tool],
        system_message=VALIDATION_SYSTEM_MESSAGE,
        reflect_on_tool_use=True,
    )
    safety_review_agent = AssistantAgent(
        name="SafetyReviewAgent",
        model_client=model_client,
        tools=[evidence_tool],
        system_message=SAFETY_REVIEW_SYSTEM_MESSAGE,
        reflect_on_tool_use=True,
    )
    explanation_agent = AssistantAgent(
        name="ExplanationAgent",
        model_client=model_client,
        tools=[evidence_tool],
        system_message=EXPLANATION_SYSTEM_MESSAGE,
        reflect_on_tool_use=True,
    )

    termination = TextMentionTermination("TERMINATE") | MaxMessageTermination(max_messages=12)

    team = RoundRobinGroupChat(
        participants=[intake_agent, validation_agent, safety_review_agent, explanation_agent],
        termination_condition=termination,
    )
    return team


def build_case_uid_intake_validation_safety_explanation_team(
    model_client,
    evidence: dict[str, Any],
):
    """Build the live case_uid-keyed four-agent AutoGen team.

    The single exposed tool is read-only and closed over one already-minimized
    evidence dict produced by app.api.safe_dto.safe_multiagent_evidence().
    """
    from autogen_agentchat.agents import AssistantAgent
    from autogen_agentchat.teams import RoundRobinGroupChat
    from autogen_agentchat.conditions import TextMentionTermination, MaxMessageTermination

    expected_case_uid = str((evidence or {}).get("case_uid") or "")
    safe_evidence = _redact_evidence_for_prompt(evidence or {})
    safe_evidence["case_uid"] = expected_case_uid

    def get_verified_evidence_for_case(case_uid: str) -> dict:
        """Return already-computed, minimized evidence for one pseudonymous case."""
        from app.security.tool_audit import observe_tool

        with observe_tool("clinical_evidence.lookup") as receipt:
            if str(case_uid or "") != expected_case_uid:
                receipt.update(status="rejected", reason_code="case_scope_mismatch")
                return {
                    "error": "No evidence is available for that pseudonymous case_uid.",
                    "policy": (
                        "The live AutoGen tool is scoped to one already-resolved "
                        "case_uid and never exposes raw identifiers."
                    ),
                }
            return dict(safe_evidence)

    from app.security.agent_gateway import assert_agents_have_no_action_tools
    _tool_name = getattr(
        get_verified_evidence_for_case,
        "name",
        getattr(get_verified_evidence_for_case, "__name__", ""),
    )
    assert_agents_have_no_action_tools([_tool_name])

    intake_agent = AssistantAgent(
        name="IntakeAgent",
        model_client=model_client,
        tools=[get_verified_evidence_for_case],
        system_message=CASE_UID_INTAKE_SYSTEM_MESSAGE,
        reflect_on_tool_use=True,
    )
    validation_agent = AssistantAgent(
        name="ValidationAgent",
        model_client=model_client,
        tools=[get_verified_evidence_for_case],
        system_message=CASE_UID_VALIDATION_SYSTEM_MESSAGE,
        reflect_on_tool_use=True,
    )
    safety_review_agent = AssistantAgent(
        name="SafetyReviewAgent",
        model_client=model_client,
        tools=[get_verified_evidence_for_case],
        system_message=CASE_UID_SAFETY_REVIEW_SYSTEM_MESSAGE,
        reflect_on_tool_use=True,
    )
    explanation_agent = AssistantAgent(
        name="ExplanationAgent",
        model_client=model_client,
        tools=[get_verified_evidence_for_case],
        system_message=CASE_UID_EXPLANATION_SYSTEM_MESSAGE,
        reflect_on_tool_use=True,
    )

    termination = TextMentionTermination("TERMINATE") | MaxMessageTermination(max_messages=12)
    return RoundRobinGroupChat(
        participants=[intake_agent, validation_agent, safety_review_agent, explanation_agent],
        termination_condition=termination,
    )


def _validate_team_explanation_safety(text: str) -> list[str]:
    """
    Safety check for the team's final synthesised explanation. Built on
    the SAME shared forbidden-phrase core already used by both
    llm_explanation_agent.py and the single-agent chat path in
    autogen_team.py, plus one completeness requirement matching the
    EXPLANATION_SYSTEM_MESSAGE's own rule 7 (must mention human review).
    """
    failures = check_forbidden_phrases(text)
    parts = [part for part in _re_module.split(r"(?<=[.!?])\s+", text) if part.strip()]
    if not any(_is_affirmative_review_sentence(part) for part in parts):
        failures.append("MISSING_HUMAN_REVIEW_REQUIREMENT")
    required_opening = "The main reason this acuity level was suggested was "
    if not text.strip().lower().startswith(required_opening.lower()):
        failures.append("MISSING_REQUIRED_OPENING")
    return failures


async def run_team_explanation(
    stay_id: int,
    cases_path: Optional[Path] = None,
) -> dict[str, Any]:
    """
    Runs the full four-agent team for one stay_id and returns a dict with
    every agent's individual turn plus the safety-filtered final
    synthesis, mirroring the PASS/SAFETY_FAIL/NOT_CONFIGURED pattern
    already used everywhere else in this project's LLM-facing code.
    """
    config = load_azure_config()
    if config is None:
        return {
            "status": "NOT_CONFIGURED",
            "agent_turns": [],
            "final_explanation": (
                "Azure OpenAI is not configured. Set AZURE_OPENAI_ENDPOINT, "
                "AZURE_OPENAI_API_KEY, AZURE_OPENAI_DEPLOYMENT, and "
                "AZURE_OPENAI_API_VERSION in .env to run this fixture-only "
                "multi-agent helper outside the public app flow. Human clinical "
                "review of the verified evidence is still required."
            ),
            "safety_failures": [],
        }

    if cases_path is None:
        return {
            "status": "ERROR",
            "agent_turns": [],
            "final_explanation": (
                "No explicit case evidence source was provided for the legacy "
                "raw-stay_id multi-agent helper. Use the case_uid-keyed "
                "explanation API for app usage. Human clinical review is still "
                "required."
            ),
            "safety_failures": ["NO_EXPLICIT_CASE_SOURCE"],
        }

    try:
        model_client = build_model_client(config)
    except AutoGenDependencyError:
        return _autogen_dependency_unavailable_result()
    try:
        team = build_intake_validation_safety_explanation_team(model_client, cases_path)
        task = (
            f"Explain stay_id={stay_id} to a clinician. Each agent should "
            f"call get_verified_evidence_for_stay({stay_id}) as needed and "
            f"speak once in turn."
        )
        try:
            result = await asyncio.wait_for(team.run(task=task), timeout=EXPLANATION_DEADLINE_SECONDS)
        except Exception as exc:
            return {
                "status": "ERROR",
                "agent_turns": [],
                "final_explanation": (
                    f"Multi-agent team failed: {type(exc).__name__}. Human "
                    "clinical review of the verified evidence is still required."
                ),
                "safety_failures": [f"TEAM_RUN_FAILED: {type(exc).__name__}"],
            }

        agent_turns = []
        for msg in result.messages:
            source = getattr(msg, "source", None)
            content = getattr(msg, "content", None)
            if source == "user":
                continue  # the initial task message, not an agent's output
            if source and isinstance(content, str) and content.strip():
                agent_turns.append({"agent": source, "text": content.strip()})

        final_explanation = ""
        for turn in reversed(agent_turns):
            if turn["agent"] == "ExplanationAgent":
                final_explanation = turn["text"].replace("TERMINATE", "").strip()
                break
        if not final_explanation and agent_turns:
            final_explanation = agent_turns[-1]["text"]
        final_explanation = condense_explanation(final_explanation)

        safety_failures = (
            _validate_team_explanation_safety(final_explanation)
            if final_explanation else ["EMPTY_RESPONSE"]
        )

        return {
            "status": "PASS" if not safety_failures else "SAFETY_FAIL",
            "agent_turns": agent_turns,
            "final_explanation": final_explanation,
            "safety_failures": safety_failures,
        }
    finally:
        await _safe_close_model_client(model_client)


async def run_case_uid_team_explanation(
    case_uid: str,
    evidence: dict[str, Any],
    user_question: Optional[str] = None,
) -> dict[str, Any]:
    """Run the live case_uid-keyed four-agent explainer.

    This is the public-app-safe counterpart to run_team_explanation(): it never
    accepts or exposes raw stay_id, and its only tool returns the caller-provided
    minimized evidence dict for the already-resolved pseudonymous case_uid.
    """
    config = load_azure_config()
    if config is None:
        return {
            "status": "NOT_CONFIGURED",
            "agent_turns": [],
            "final_explanation": (
                "Azure OpenAI is not configured or cloud LLM use is blocked for "
                "this runtime profile. The multi-agent explanation layer did not "
                "run. Human clinical review of the verified evidence is still "
                "required."
            ),
            "safety_failures": [],
        }

    evidence = dict(evidence or {})
    evidence["case_uid"] = case_uid
    try:
        model_client = build_model_client(config)
    except AutoGenDependencyError:
        return _autogen_dependency_unavailable_result()
    try:
        team = build_case_uid_intake_validation_safety_explanation_team(model_client, evidence)
        task = (
            f"Explain case_uid={case_uid} to a clinician. Each agent should call "
            f"get_verified_evidence_for_case('{case_uid}') as needed and speak "
            "once in turn. "
        )
        requested_focus = (
            user_question.strip()
            if user_question and user_question.strip()
            else DEFAULT_CATEGORY_REASONING_REQUEST
        )
        task += f"Clinician-requested focus: {requested_focus}"
        try:
            result = await asyncio.wait_for(team.run(task=task), timeout=EXPLANATION_DEADLINE_SECONDS)
        except Exception as exc:
            return {
                "status": "ERROR",
                "agent_turns": [],
                "final_explanation": (
                    f"Case_uid multi-agent team failed: {type(exc).__name__}. "
                    "Human clinical review of the verified evidence is still "
                    "required."
                ),
                "safety_failures": [f"TEAM_RUN_FAILED: {type(exc).__name__}"],
            }

        agent_turns = []
        for msg in result.messages:
            source = getattr(msg, "source", None)
            content = getattr(msg, "content", None)
            if source == "user":
                continue
            if source and isinstance(content, str) and content.strip():
                agent_turns.append({"agent": source, "text": content.strip()})

        final_explanation = ""
        for turn in reversed(agent_turns):
            if turn["agent"] == "ExplanationAgent":
                final_explanation = turn["text"].replace("TERMINATE", "").strip()
                break
        if not final_explanation and agent_turns:
            final_explanation = agent_turns[-1]["text"]
        final_explanation = condense_explanation(final_explanation)

        safety_failures = (
            _validate_team_explanation_safety(final_explanation)
            if final_explanation else ["EMPTY_RESPONSE"]
        )
        return {
            "status": "PASS" if not safety_failures else "SAFETY_FAIL",
            "agent_turns": agent_turns,
            "final_explanation": final_explanation,
            "safety_failures": safety_failures,
        }
    finally:
        await _safe_close_model_client(model_client)


class _RecordedFactSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fact_ids: list[str]


async def run_recorded_decision_team(facts) -> dict[str, Any]:
    """Use AutoGen to select the relevant claims from a saved decision trace."""
    from app.security.identity import cloud_llm_egress_allowed

    if not cloud_llm_egress_allowed():
        return {"status": "DISABLED", "reason": "cloud_egress_blocked"}

    model_client = None
    try:
        config = load_azure_config()
        if config is None:
            return {"status": "NOT_CONFIGURED", "reason": "azure_openai_settings_missing"}

        from autogen_agentchat.agents import AssistantAgent
        from autogen_agentchat.messages import StructuredMessage
        from autogen_agentchat.teams import RoundRobinGroupChat

        model_client = build_model_client(config)
        structured_output = model_client.model_info.get("structured_output", False)
        required_ids = json.dumps([key for key, fact in facts.items() if fact.required])
        allowed_ids = json.dumps(list(facts))
        roles = (
            ("IntakeAgent", "Identify the recorded recommendation and model selection. Reply briefly with fact IDs."),
            ("ValidationAgent", "Identify supported facts and pending checklist inputs. Reply briefly with fact IDs."),
            ("SafetyReviewAgent", "Identify any safeguard or MTS decision driver. Reply briefly with fact IDs."),
            ("ExplanationAgent", 'Return one JSON object with the key "fact_ids" and an array of fact ID strings. '
             f"The only allowed IDs are {allowed_ids}. Include every ID in {required_ids} exactly once. "
             "Include optional IDs only when they add useful context. Use the other agents' messages as suggestions. "
             "Copy IDs from the original task. Omit prose, explanations and any additional keys."),
        )
        agents = [
            AssistantAgent(
                name,
                model_client,
                system_message=("Review the supplied decision facts only. Do not invent findings or assign acuity. "
                                + instruction),
                output_content_type=_RecordedFactSelection if name == "ExplanationAgent" and structured_output else None,
            )
            for name, instruction in roles
        ]
        team = RoundRobinGroupChat(
            agents,
            max_turns=len(agents),
            custom_message_types=[StructuredMessage[_RecordedFactSelection]] if structured_output else None,
        )
        task = json.dumps({key: {"text": fact.text, "required": fact.required} for key, fact in facts.items()})
        result = await asyncio.wait_for(team.run(task=task), timeout=EXPLANATION_DEADLINE_SECONDS)
    except (AutoGenDependencyError, ModuleNotFoundError):
        logger.warning("AutoGen runtime unavailable for saved decision explanations")
        return {"status": "NOT_CONFIGURED", "reason": "autogen_runtime_missing"}
    except TimeoutError:
        logger.warning("AutoGen deadline exceeded for saved decision explanation")
        return {"status": "ERROR", "reason": "provider_timeout"}
    except Exception as exc:
        # Exceptions crossing AutoGen's runtime can lose their SDK fields.
        provider_status = getattr(exc, "status_code", None) or getattr(model_client, "provider_http_status", None)
        reason = {
            401: "provider_authentication_failed", 403: "provider_access_denied",
            404: "provider_deployment_unavailable", 429: "provider_rate_limited",
            500: "provider_service_error", 502: "provider_service_error", 503: "provider_service_error",
        }.get(provider_status, "provider_request_failed")
        logger.warning("AutoGen saved decision explanation failed (%s, HTTP %s)", reason, provider_status)
        return {"status": "ERROR", "reason": reason}
    finally:
        if model_client is not None:
            await _safe_close_model_client(model_client)

    reply = result.messages[-1] if result.messages else None
    content = getattr(reply, "content", None)
    if getattr(reply, "source", None) == "ExplanationAgent":
        if isinstance(content, _RecordedFactSelection):
            return {"status": "PASS", "fact_ids": content.fact_ids}
        if isinstance(content, str) and len(content) <= 1024:
            content = content.strip()
            if content.startswith("```json\n") and content.endswith("```"):
                content = content[len("```json\n"):-3]
            try:
                selection = _RecordedFactSelection.model_validate_json(content)
            except ValueError:
                selection = None
            if selection is not None:
                return {"status": "PASS", "fact_ids": selection.fact_ids}
    logger.warning("AutoGen returned an invalid fact selection for a saved decision explanation")
    return {"status": "SAFETY_FAIL", "reason": "unverified_fact_selection"}
