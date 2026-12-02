import React, { useState } from "react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor, cleanup, act, within } from "@testing-library/react";
import Triage, { AdvisoryPanel, CaseDetail, MultiAgentExplanation, ReassessModal } from "../views/Triage.jsx";
import DiscriminatorEvidence from "../DiscriminatorEvidence.jsx";
import { api, decisions } from "../api.js";
import { T } from "../theme.js";
import { checklistResponse } from "./mts-fixtures.js";

vi.mock("../api.js", () => ({ api: { mtsChecklist: vi.fn(), getCase: vi.fn(), currentAssessment: vi.fn(), previewAssessment: vi.fn(), runAssessment: vi.fn(), ensureAssessment: vi.fn(), multiagentExplainCase: vi.fn(), intakeOptions: vi.fn(), followupCase: vi.fn() }, decisions: { accept: vi.fn(), override: vi.fn() } }));
const deferred = () => { let resolve, reject; const promise = new Promise((res, rej) => { resolve = res; reject = rej; }); return { promise, resolve, reject }; };
const rows = ["a", "b"].map((uid) => ({ case_uid: uid, patient_display_label: `Patient ${uid}`, triage: { chiefcomplaint: `Complaint ${uid}` }, workflow_state: { case_status: "new_unreviewed" } }));
const assessment = (extra = {}) => ({ final_category: "Urgent (Yellow)", predicted_acuity: 3, ml_prediction_available: true, mts_assessment: { assessment_complete: true }, ...extra });
const permissions = ["can_run_triage_assessment", "can_accept_acuity"];
function Harness({ access = permissions } = {}) {
  const [uid, setUid] = useState("a");
  return <Triage cases={rows} selectedUid={uid} setSelectedUid={setUid} permissions={access} canExplainAcuity toast={() => {}} refresh={() => {}} />;
}
beforeEach(() => {
  vi.resetAllMocks();
  api.mtsChecklist.mockImplementation(uid => Promise.resolve(checklistResponse(uid)));
  api.getCase.mockImplementation((uid) => Promise.resolve(rows.find((row) => row.case_uid === uid)));
  api.currentAssessment.mockResolvedValue({ assessment: null });
  api.ensureAssessment.mockImplementation(async (uid) => assessment({ case_uid: uid, workflow_run_id: uid === "a" ? "run-current" : `run-${uid}` }));
  decisions.accept.mockResolvedValue({});
  decisions.override.mockResolvedValue({});
  api.intakeOptions.mockResolvedValue({ complaint_categories: [] });
});
afterEach(cleanup);

it("keeps a dirty patient's draft until the in-page discard dialog is confirmed", async () => {
  render(<Harness access={[...permissions, "can_record_mts_checklist"]} />);
  fireEvent.click(await screen.findByLabelText("Airway compromise · Present"));
  fireEvent.click(screen.getByRole("button", { name: "Open Patient b" }));
  expect(screen.getByRole("dialog", { name: "Discard unsaved checklist changes?" })).toBeTruthy();
  expect(api.getCase).not.toHaveBeenCalledWith("b");
  fireEvent.click(screen.getByRole("button", { name: "Keep editing" }));
  expect(screen.getByLabelText("Airway compromise · Present").getAttribute("aria-pressed")).toBe("true");
  fireEvent.click(screen.getByRole("button", { name: "Open Patient b" }));
  fireEvent.click(screen.getByRole("button", { name: "Discard and switch patient" }));
  await waitFor(() => expect(api.getCase).toHaveBeenCalledWith("b"));
  await waitFor(() => expect(screen.getByLabelText("Airway compromise · Not assessed").getAttribute("aria-pressed")).toBe("true"));
});

describe("assessment evidence and probability", () => {
  it("keeps the more urgent recommendation until the nurse records the lower completed chart category and reason", async () => {
    api.ensureAssessment.mockResolvedValueOnce(assessment({
      case_uid: "a", workflow_run_id: "run-1",
      mts_assessment: { assessment_complete: true, priority: 4 },
    }));
    render(<Harness access={[...permissions, "can_override_acuity"]} />);
    expect(await screen.findByRole("button", { name: "Confirm Acuity 3" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Use flowchart acuity…" }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByRole("button", { name: "Acuity 4" }).getAttribute("aria-pressed")).toBe("true");
    const submit = within(dialog).getByRole("button", { name: "Record Acuity 4" });
    expect(submit.disabled).toBe(true);
    fireEvent.change(within(dialog).getByRole("textbox"), { target: { value: "Completed chart and repeated observation reviewed." } });
    fireEvent.click(submit);
    await waitFor(() => expect(decisions.override).toHaveBeenCalledWith("a", expect.objectContaining({
      workflowRunId: "run-1", finalAcuity: 4, reason: "Completed chart and repeated observation reviewed.",
    })));
  });

  it("records the selected blood result and leaves an unanswered ECG pending", async () => {
    const stamp = "2026-12-01T14:10:00Z";
    const state = { request_timestamp: stamp, requested_fields: ["Blood test results", "ECG"] };
    api.followupCase.mockResolvedValue({
      additional_information: { information_response_count: 1 },
      workflow_state: { ...state, pending_requested_fields: ["ECG"] },
    });
    render(<ReassessModal c={{ ...rows[0], workflow_state: state }} allowVitals={false}
      onClose={() => {}} onDone={() => {}} toast={() => {}} />);
    fireEvent.change(screen.getByLabelText("Blood test results response"), { target: { value: "provided" } });
    const save = screen.getByRole("button", { name: "Save & reassess" });
    expect(save.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Blood test results result or reason"), { target: { value: "Blood report reviewed at 14:15." } });
    fireEvent.click(save);
    expect(await screen.findByText(/Still pending: ECG/)).toBeTruthy();
    expect(api.followupCase).toHaveBeenCalledWith("a", expect.objectContaining({
      information_request_at: stamp, updated_vitals: {},
      information_responses: [{ field: "Blood test results", status: "provided", note: "Blood report reviewed at 14:15." }],
    }));
  });

  it("runs a fresh prediction when the saved run recorded a technical failure", async () => {
    api.ensureAssessment.mockResolvedValueOnce(assessment({
      case_uid: "a", workflow_run_id: "unavailable", ml_prediction_available: false,
    }));
    api.runAssessment.mockResolvedValueOnce(assessment({ case_uid: "a", workflow_run_id: "recovered" }));
    render(<Harness />);
    fireEvent.click(await screen.findByText("Model details"));
    fireEvent.click(await screen.findByRole("button", { name: "Retry prediction" }));
    await waitFor(() => expect(api.runAssessment).toHaveBeenCalledExactlyOnceWith("a"));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Retry prediction" })).toBeNull());
    expect(api.ensureAssessment).toHaveBeenCalledExactlyOnceWith("a");
  });

  it("shows an unavailable result as unassigned rather than Acuity 5", () => {
    render(<AdvisoryPanel c={rows[0]} assessment={{ final_category: "None", ml_prediction_available: false }}
      workflowRunId="saved-run" canAccept canOverride />);
    expect(screen.getByText("Awaiting assessment")).toBeTruthy();
    expect(screen.getByText("No acuity assigned")).toBeTruthy();
    expect(screen.getByText(/Check the observations and MTS checklist/).textContent).toContain("Use Assign acuity to record your decision.");
    expect(screen.getByRole("button", { name: "Assign acuity…" }).disabled).toBe(false);
    expect(screen.getByRole("button", { name: "Confirm acuity" }).disabled).toBe(true);
    expect(screen.queryByText("Non-urgent")).toBeNull();
    expect(screen.queryByText("Acuity 5")).toBeNull();
  });
  it("shows the checklist status in the recommendation without repeating its pending items", () => {
    render(<AdvisoryPanel c={rows[0]} assessment={assessment({
      mts_checklist_summary: {
        state: "pending_input", flowchart_label: "Chest pain",
        pending_discriminators: [{ id: "low_spo2", label: "Low SpO2", state: "repeat_pending" }],
      },
    })} />);
    expect(screen.getByText("MTS checklist pending input")).toBeTruthy();
    expect(screen.getByText("Chest pain")).toBeTruthy();
    expect(screen.queryByText(/discriminators? awaiting input/)).toBeNull();
    expect(screen.queryByText("Low SpO2 · Repeat check pending")).toBeNull();
  });
  it("shows the assigned class probability instead of modal confidence after a policy change", () => {
    render(<AdvisoryPanel c={rows[0]} assessment={assessment({ top_class_confidence: 0.42, argmax_acuity: 4, class_probabilities: { 3: 0.31, 4: 0.42 } })} />);
    const selectedProbability = screen.getByText("Probability of Acuity 3").parentElement;
    expect(within(selectedProbability).getByText("31.0%")).toBeTruthy();
    expect(within(selectedProbability).queryByText("42.0%")).toBeNull();
    expect(screen.getByText("Target to first physician contact: 60 min")).toBeTruthy();
    expect(screen.getByText(/Discriminator evidence was not recorded/)).toBeTruthy();
  });
  it("does not invent a selected probability when only modal confidence is available", () => {
    render(<AdvisoryPanel c={rows[0]} assessment={assessment({ confidence: 0.42, argmax_acuity: 4 })} />);
    expect(screen.queryByText("Probability of Acuity 3")).toBeNull();
  });
  it("preserves a real zero probability and excludes nonfinite/out-of-range distribution entries", () => {
    render(<AdvisoryPanel c={rows[0]} assessment={assessment({ assigned_acuity_probability: 0, class_probabilities: { 1: NaN, 2: -1, 4: Infinity, 5: 1.1 } })} />);
    expect(screen.getByText("0.0%")).toBeTruthy();
    expect(screen.queryByText(/NaN%|Infinity%|-100.0%|110.0%/)).toBeNull();
  });
  it("shows decisive checks first, other matches, and all evaluated statuses including missing observations", () => {
    const decisive = { code: "EXTREME", label: "Very low oxygen saturation", observed_value: 82, unit: "%", criterion: "< 85 %", status: "matched" };
    const other = { code: "CRITICAL", label: "High heart rate", observed_value: 140, unit: "bpm", criterion: "> 130 bpm", status: "matched" };
    const normal = { code: "NORMAL", label: "Very low heart rate", observed_value: 140, unit: "bpm", criterion: "< 35 bpm", status: "not_matched" };
    const missing = { code: "MISSING", label: "Low systolic pressure", observed_value: null, unit: "mmHg", criterion: "< 90 mmHg", status: "not_assessed" };
    render(<DiscriminatorEvidence evidence={{ status: "EVALUATED", override_applied: true, safety_floor_acuity: 1, decisive: [decisive], matched: [decisive, other], evaluated: [decisive, other, normal, missing], missing_observations: ["sbp"], model_policy: { type: "modal_with_urgent_class_threshold", changed_prediction: true, threshold: 0.25, modal_acuity: 4, ml_acuity: 3 } }} />);
    expect(screen.getByText("Changed the recommendation to Acuity 1")).toBeTruthy();
    expect(screen.queryByText("Other matched safety checks")).toBeNull();
    const full = screen.getByText("All evaluated safety checks (4)").closest("details");
    expect(full.open).toBe(false);
    expect(within(full).getByText("Not matched")).toBeTruthy();
    expect(within(full).getByText("Not assessed")).toBeTruthy();
    expect(within(full).getByText(/Observation unavailable/)).toBeTruthy();
    expect(screen.getByText(/Vitals awaiting input.*systolic blood pressure/)).toBeTruthy();
    expect(screen.getByText(/Threshold rule raised the model estimate from Acuity 4 to Acuity 3/)).toBeTruthy();
    expect(screen.queryByText(/not the official MTS discriminators/)).toBeNull();
  });
  it("keeps systolic and diastolic source measurements separate and does not assert a nursing assessment", async () => {
    render(<CaseDetail c={{ ...rows[0], triage: { sbp: 230, dbp: 110 } }} />);
    expect((await screen.findByText("Vitals and pain score")).closest("details").open).toBe(true);
    const systolic = screen.getByText("Systolic blood pressure", { selector: "legend" }).closest("fieldset");
    const diastolic = screen.getByText("Diastolic blood pressure", { selector: "legend" }).closest("fieldset");
    expect(within(systolic).getByText("Recorded: 230 mmHg")).toBeTruthy();
    expect(within(diastolic).getByText("Recorded: 110 mmHg")).toBeTruthy();
    expect(within(systolic).getByRole("button", { name: "Systolic blood pressure · Use recorded reading" })
      .getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByRole("button", { name: "Airway compromise · Not assessed" }).getAttribute("aria-pressed")).toBe("true");
  });
  it("preserves a threshold-adjacent observation without rounding it across the criterion", () => {
    const rule = { code: "LOW", label: "Low oxygen saturation", observed_value: 84.999, unit: "%", criterion: "< 85 %", operator: "<", threshold: 85, status: "matched" };
    render(<DiscriminatorEvidence evidence={{ status: "EVALUATED", matched: [rule] }} />);
    expect(screen.getByText("84.999 % · Rule: < 85 %")).toBeTruthy();
  });
  it("keeps converted measurements readable when rounding preserves the rule result", () => {
    const rule = { code: "HIGH", label: "High temperature", observed_value: 36.833333333333336, unit: "C", criterion: ">= 41 C", operator: ">=", threshold: 41, status: "not_matched" };
    render(<DiscriminatorEvidence evidence={{ status: "EVALUATED", evaluated: [rule] }} />);
    expect(screen.getByText("36.83 C · Rule: >= 41 C")).toBeTruthy();
  });
});

describe("asynchronous patient/run isolation", () => {
  it("restores the exact saved assessment on initial landing without logging a new run", async () => {
    api.ensureAssessment.mockResolvedValueOnce(assessment({ workflow_run_id: "saved-initial", saved_assessment: true }));
    render(<Harness />);
    const accept = await screen.findByRole("button", { name: "Confirm Acuity 3" });
    expect(accept.disabled).toBe(false);
    expect(api.ensureAssessment).toHaveBeenCalledExactlyOnceWith("a");
    expect(api.previewAssessment).not.toHaveBeenCalled();
    expect(api.currentAssessment).not.toHaveBeenCalled();
    expect(api.runAssessment).not.toHaveBeenCalled();
    expect(screen.queryByText(/Run a logged assessment before recording/)).toBeNull();
    fireEvent.click(accept);
    await waitFor(() => expect(decisions.accept).toHaveBeenCalledWith("a", { workflowRunId: "saved-initial", systemPrediction: "Urgent (Yellow)" }));
  });
  it("keeps Decision explanation visible while the selected case is assessed automatically", async () => {
    const opening = deferred();
    api.ensureAssessment.mockReturnValueOnce(opening.promise);
    render(<Harness />);
    const explain = screen.getByRole("button", { name: "Explain this decision" });
    expect(explain.disabled).toBe(true);
    expect(screen.queryByRole("button", { name: "Run assessment" })).toBeNull();
    await act(async () => opening.resolve(assessment({ workflow_run_id: "run-current" })));
    expect(screen.getByRole("button", { name: "Explain this decision" }).disabled).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Open Patient b" }));
    await waitFor(() => expect(api.ensureAssessment).toHaveBeenCalledWith("b"));
    await waitFor(() => expect(screen.getByRole("button", { name: "Explain this decision" }).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Open Patient a" }));
    await waitFor(() => expect(api.ensureAssessment.mock.calls.map(([uid]) => uid)).toEqual(["a", "b", "a"]));
    expect(api.runAssessment).not.toHaveBeenCalled();
    expect(api.multiagentExplainCase).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Run assessment" })).toBeNull();
  });
  it("surfaces current-assessment read failure instead of enabling stale acceptance", async () => {
    api.ensureAssessment.mockRejectedValueOnce(new Error("Evidence read failed"));
    render(<Harness />);
    const retry = await screen.findByRole("button", { name: "Try assessment again" });
    expect(screen.queryByRole("button", { name: "Confirm Acuity 3" })).toBeNull();
    expect(screen.getByRole("button", { name: "Explain this decision" }).disabled).toBe(true);
    fireEvent.click(retry);
    await waitFor(() => expect(screen.getByRole("button", { name: "Explain this decision" }).disabled).toBe(false));
    expect(api.runAssessment).not.toHaveBeenCalled();
  });
  it("invalidates a logged estimate when another staff member records newer observations", async () => {
    const props = { cases: rows, selectedUid: "a", setSelectedUid: vi.fn(), permissions, toast: vi.fn(), refresh: vi.fn() };
    const { rerender } = render(<Triage {...props} />);
    await waitFor(() => expect(screen.getByRole("button", { name: "Confirm Acuity 3" }).disabled).toBe(false));
    api.ensureAssessment.mockResolvedValueOnce(assessment({ final_category: "Immediate (Red)", predicted_acuity: 1, workflow_run_id: "new-observations" }));
    const updatedRows = rows.map((row) => row.case_uid === "a" ? { ...row, workflow_state: { ...row.workflow_state, updated_at_utc: "2026-10-26T19:00:00Z", latest_triage_updates_at: "2026-10-26T19:00:00Z" } } : row);
    rerender(<Triage {...props} cases={updatedRows} />);
    const accept = await screen.findByRole("button", { name: "Confirm Acuity 1" });
    expect(accept.disabled).toBe(false);
    expect(screen.queryByRole("button", { name: "Confirm Acuity 3" })).toBeNull();
    expect(api.ensureAssessment).toHaveBeenCalledTimes(2);
  });
  it("rejects a late assessment after observations change and submits only the displayed run", async () => {
    const old = deferred();
    api.ensureAssessment.mockReturnValueOnce(old.promise);
    const props = { cases: rows, selectedUid: "a", setSelectedUid: vi.fn(), permissions, toast: vi.fn(), refresh: vi.fn() };
    const { rerender } = render(<Triage {...props} />);
    await waitFor(() => expect(api.ensureAssessment).toHaveBeenCalledWith("a"));
    const updatedRows = rows.map((row) => row.case_uid === "a" ? { ...row, workflow_state: { ...row.workflow_state, latest_triage_updates_at: "2026-10-26T19:00:00Z" } } : row);
    rerender(<Triage {...props} cases={updatedRows} />);
    const accept = await screen.findByRole("button", { name: "Confirm Acuity 3" });
    expect(accept.disabled).toBe(false);
    await act(async () => old.resolve(assessment({ final_category: "Standard (Green)", predicted_acuity: 4, workflow_run_id: "run-stale" })));
    expect(screen.queryByRole("button", { name: "Confirm Acuity 4" })).toBeNull();
    fireEvent.click(accept);
    await waitFor(() => expect(decisions.accept).toHaveBeenCalledWith("a", { workflowRunId: "run-current", systemPrediction: "Urgent (Yellow)" }));
  });
  it("never binds a preview to a historical run on the case detail", async () => {
    api.getCase.mockResolvedValueOnce({ ...rows[0], workflow_state: { latest_workflow_run_id: "run-old" } });
    api.ensureAssessment.mockResolvedValueOnce(assessment({ preview: true }));
    render(<Harness />);
    expect(await screen.findByText(/A saved assessment could not be linked/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Confirm Acuity 3" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Run assessment" })).toBeNull();
    expect(screen.getByRole("button", { name: "Explain this decision" }).disabled).toBe(true);
  });
  it("ignores detail from a previously selected patient even when it finishes last", async () => {
    const old = deferred();
    api.getCase.mockReturnValueOnce(old.promise);
    render(<Harness />);
    await waitFor(() => expect(api.getCase).toHaveBeenCalledWith("a"));
    fireEvent.click(screen.getByRole("button", { name: "Open Patient b" }));
    await waitFor(() => expect(api.getCase).toHaveBeenCalledWith("b"));
    await act(async () => old.resolve({ ...rows[0], triage: { chiefcomplaint: "STALE DETAIL" } }));
    expect(screen.queryByText("STALE DETAIL")).toBeNull();
    // Queue and selected case header; the advisory no longer duplicates the complaint.
    expect(screen.getAllByText("Complaint b").length).toBe(2);
  });
  it("ignores an old patient's explanation after selection changes", async () => {
    const old = deferred();
    api.multiagentExplainCase.mockReturnValueOnce(old.promise).mockResolvedValueOnce({ status: "PASS", workflow_run_id: "run-b", final_explanation: "Current patient explanation" });
    const props = { caseUid: "a", assessmentKey: "run-a", canExplain: true, toast: vi.fn() };
    const { rerender } = render(<MultiAgentExplanation {...props} />);
    fireEvent.click(screen.getByRole("button", { name: "Explain this decision" }));
    expect(api.multiagentExplainCase).toHaveBeenCalledWith("a", undefined, "run-a");
    rerender(<MultiAgentExplanation {...props} caseUid="b" assessmentKey="run-b" />);
    await act(async () => old.resolve({ status: "PASS", final_explanation: "STALE EXPLANATION" }));
    expect(screen.queryByText("STALE EXPLANATION")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Explain this decision" }));
    expect(await screen.findByText("Current patient explanation")).toBeTruthy();
  });

  it("shows each pending discriminator and distinguishes repeat checks", async () => {
    api.multiagentExplainCase.mockResolvedValue({
      status: "PASS", workflow_run_id: "run-a", explanation_source: "recorded_evidence",
      generation_status: "ERROR", final_explanation: "MTS checklist pending input for 2 discriminators.",
      mts_checklist_summary: { state: "pending_input", pending_discriminators: [
        { id: "airway_compromise", label: "Airway compromise", state: "not_recorded" },
        { id: "low_spo2", label: "Low SpO2", state: "repeat_pending" },
      ] },
    });
    render(<MultiAgentExplanation caseUid="a" assessmentKey="run-a" canExplain toast={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Explain this decision" }));
    expect(await screen.findByText("MTS checklist pending input for 2 discriminators.")).toBeTruthy();
    const list = screen.getByText("2 discriminators awaiting input").closest("details");
    expect(list.open).toBe(true);
    expect(within(list).getByText("Airway compromise")).toBeTruthy();
    expect(within(list).getByText("Low SpO2 · Repeat check pending")).toBeTruthy();
    expect(screen.queryByText(/clinician review is required/i)).toBeNull();
  });
  it("invalidates an explanation when the same patient is reassessed", async () => {
    const old = deferred();
    api.multiagentExplainCase.mockReturnValueOnce(old.promise);
    const props = { caseUid: "a", assessmentKey: "run-a", canExplain: true, toast: vi.fn() };
    const { rerender } = render(<MultiAgentExplanation {...props} />);
    fireEvent.click(screen.getByRole("button", { name: "Explain this decision" }));
    rerender(<MultiAgentExplanation {...props} assessmentKey="run-new" />);
    await act(async () => old.resolve({ status: "SAFETY_FAIL" }));
    expect(props.toast).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Explain this decision" })).toBeTruthy();
  });
  it("surfaces returned service errors and permits retry instead of leaving a blank result", async () => {
    api.multiagentExplainCase.mockResolvedValue({ status: "ERROR", reason: "Provider unavailable" });
    render(<MultiAgentExplanation caseUid="a" canExplain toast={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "Explain this decision" }));
    expect(await screen.findByText("Explanation unavailable: Provider unavailable")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
  });
  it("shows one AutoGen paragraph and labels a saved-evidence fallback on retry", async () => {
    const text = "Acuity 1 was recommended because it had the highest model probability (56.2%).";
    api.multiagentExplainCase.mockResolvedValueOnce({
      status: "PASS", workflow_run_id: "run-a", explanation_source: "autogen_verified_evidence",
      final_explanation: text, evidence_links: [{ claim: "model", path: "/ml_research_estimate" }],
    }).mockResolvedValueOnce({
      status: "PASS", workflow_run_id: "run-a", explanation_source: "recorded_evidence",
      generation_status: "NOT_CONFIGURED", final_explanation: text,
    });
    render(<MultiAgentExplanation caseUid="a" assessmentKey="run-a" canExplain toast={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Explain this decision" }));
    expect(await screen.findByText("AutoGen · saved assessment")).toBeTruthy();
    expect(screen.getByText(text).tagName).toBe("P");
    expect(screen.queryByText("/ml_research_estimate")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Run again" }));
    expect(await screen.findByText("Saved assessment · AutoGen is not configured")).toBeTruthy();
    expect(api.multiagentExplainCase).toHaveBeenLastCalledWith("a", undefined, "run-a");
    expect(screen.queryByText("AutoGen · saved assessment")).toBeNull();
  });
  it("withholds an explanation returned for a different assessment", async () => {
    api.multiagentExplainCase.mockResolvedValue({ status: "PASS", workflow_run_id: "different-run", final_explanation: "WRONG RUN" });
    render(<MultiAgentExplanation caseUid="a" assessmentKey="shown-run" canExplain toast={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "Explain this decision" }));
    expect(await screen.findByText(/does not match the displayed assessment/)).toBeTruthy();
    expect(screen.queryByText("WRONG RUN")).toBeNull();
  });
});

it("blocks acceptance and override while checklist changes are unsaved", () => {
  render(<AdvisoryPanel c={rows[0]} assessment={assessment()} workflowRunId="saved-run" canAccept canOverride checklistDirty />);
  expect(screen.getByRole("button", { name: "Confirm Acuity 3" }).disabled).toBe(true);
  expect(screen.getByRole("button", { name: "Override…" }).disabled).toBe(true);
});

it("offers confirmation for pending MTS input and records a reason with the exact current run", async () => {
  api.ensureAssessment.mockResolvedValueOnce(assessment({
    workflow_run_id: "run-current",
    mts_assessment: { assessment_complete: false },
    mts_checklist_summary: { state: "pending_input", pending_discriminators: [
      { id: "spo2", label: "Oxygen saturation", state: "repeat_pending" },
    ] },
  }));
  render(<Harness />);
  fireEvent.click(await screen.findByRole("button", { name: "Confirm Acuity 3" }));
  const dialog = screen.getByRole("dialog", { name: "Confirm Acuity 3 with pending MTS input" });
  expect(within(dialog).getByText("Oxygen saturation · Repeat check pending")).toBeTruthy();
  const submit = within(dialog).getByRole("button", { name: "Confirm acuity with reason" });
  expect(submit.disabled).toBe(true);
  expect(decisions.accept).not.toHaveBeenCalled();
  fireEvent.change(within(dialog).getByLabelText("Assessment exception reason"), { target: { value: "Monitoring while waiting for the repeat measurement." } });
  fireEvent.click(submit);
  await waitFor(() => expect(decisions.accept).toHaveBeenCalledWith("a", {
    workflowRunId: "run-current",
    systemPrediction: "Urgent (Yellow)",
    exceptionReason: "Monitoring while waiting for the repeat measurement.",
  }));
});

it("keeps a valid rules acuity prominent and puts unavailable model details behind a disclosure", () => {
  render(<AdvisoryPanel c={rows[0]} assessment={assessment({
    ml_prediction_available: false,
    model_note: "Raw provider failure or prior warning",
    prediction_input_guidance: "Choose a supported prediction category.",
    assigned_acuity_probability: 0.9,
    class_probabilities: { 3: 0.9 },
  })} workflowRunId="saved-run" canAccept />);
  expect(screen.getByText("Urgent")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Confirm Acuity 3" }).disabled).toBe(false);
  const modelDetails = screen.getByText("Model details");
  const disclosure = modelDetails.closest("details");
  expect(disclosure.open).toBe(false);
  expect(screen.queryByText(/Prediction unavailable for the current assessment|Rules-based estimate|The displayed recommendation comes from/)).toBeNull();
  fireEvent.click(modelDetails);
  expect(disclosure.open).toBe(true);
  expect(within(disclosure).getByText("Model estimate unavailable.")).toBeTruthy();
  expect(within(disclosure).getByText("Choose a supported prediction category.")).toBeTruthy();
  expect(screen.queryByText("90.0%")).toBeNull();
  expect(screen.queryByText("Raw provider failure or prior warning")).toBeNull();
});

it("blocks a pending confirmation if a different assessment is saved before submission", async () => {
  api.ensureAssessment.mockResolvedValueOnce(assessment({
    case_uid: "a", workflow_run_id: "original-run", mts_assessment: { assessment_complete: false },
  })).mockResolvedValueOnce(assessment({
    case_uid: "a", workflow_run_id: "updated-run", mts_assessment: { assessment_complete: false },
  }));
  const props = { cases: rows, selectedUid: "a", setSelectedUid: vi.fn(), permissions, toast: vi.fn(), refresh: vi.fn() };
  const { rerender } = render(<Triage {...props} />);
  fireEvent.click(await screen.findByRole("button", { name: "Confirm Acuity 3" }));
  const confirm = screen.getByRole("button", { name: "Confirm acuity with reason" });
  fireEvent.change(screen.getByLabelText("Assessment exception reason"), { target: { value: "Repeat observation pending." } });
  expect(confirm.disabled).toBe(false);
  const updatedRows = rows.map(row => row.case_uid === "a" ? {
    ...row, workflow_state: { latest_workflow_run_id: "updated-run", latest_assessment_at: "2026-10-26T19:00:00Z" },
  } : row);
  rerender(<Triage {...props} cases={updatedRows} />);
  await screen.findByText(/The saved assessment has changed/);
  expect(confirm.disabled).toBe(true);
  fireEvent.click(confirm);
  expect(decisions.accept).not.toHaveBeenCalled();
});
