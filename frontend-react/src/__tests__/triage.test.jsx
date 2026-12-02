import React, { useState } from "react";
import { describe, it, expect, vi, afterEach } from "vitest";
import { render, screen, waitFor, cleanup, fireEvent } from "@testing-library/react";
import { checklistResponse } from "./mts-fixtures.js";
import roles from "./fixtures/roles.json";

vi.mock("../api.js", () => ({
  api: {
    mtsChecklist: vi.fn(uid => Promise.resolve(checklistResponse(uid))),
    currentAssessment: vi.fn(() => Promise.resolve({ assessment: null })),
    previewAssessment: vi.fn(() => new Promise(() => {})),
    ensureAssessment: vi.fn(() => new Promise(() => {})),
    runAssessment: vi.fn(() => Promise.resolve({ final_category: "Urgent (Yellow)" })),
    getCase: vi.fn((uid) => Promise.resolve({
      case_uid: uid,
      patient_display_label: "Patient 10000001",
      encounter_display_label: "Stay 30000001",
      triage: { chiefcomplaint: "test complaint" },
      demographics: { gender: "F", arrival_transport: "WALK IN" },
    })),
    uploadSupportingScan: vi.fn(),
    multiagentExplainCase: vi.fn(),
  },
  decisions: {
    accept: vi.fn(), override: vi.fn(), escalate: vi.fn(), requestInfo: vi.fn(),
  },
}));

import { api } from "../api.js";
import Triage from "../views/Triage.jsx";

const cases = Array.from({ length: 40 }, (_, i) => ({
  case_uid: `case-${i + 1}`,
  patient_display_label: `Patient ${10000000 + i}`,
  encounter_display_label: `Stay ${30000000 + i}`,
  triage: { chiefcomplaint: `complaint ${i + 1}` },
  demographics: { gender: i % 2 ? "M" : "F", arrival_transport: "WALK IN" },
  workflow_state: { case_status: "new_unreviewed" },
  queue_metadata: { intime: `2180-01-01 10:${String(i).padStart(2, "0")}:00` },
}));

function Harness({ caseRows = cases, permissions, casesLoading = false } = {}) {
  const [selectedUid, setSelectedUid] = useState(null);
  return (
    <Triage
      cases={caseRows}
      casesError={null}
      casesLoading={casesLoading}
      refresh={() => {}}
      selectedUid={selectedUid}
      setSelectedUid={setSelectedUid}
      query=""
      searchActive={false}
      searchBusy={false}
      toast={() => {}}
      permissions={permissions || [
        "can_run_triage_assessment", "can_review_ai_prediction",
        "can_accept_acuity", "can_override_acuity",
        "can_request_information", "can_escalate_case",
      ]}
      canExplainAcuity={false}
      presentation={false}
      serverTotal={caseRows.length}
      hasMore={false}
      onLoadMore={() => {}}
      loadingMore={false}
    />
  );
}

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("Triage model estimate loading", () => {
  it("shows an honest loading state instead of a clear queue before cases arrive", () => {
    render(<Harness caseRows={[]} casesLoading />);

    expect(screen.getByText("Loading patients…")).toBeTruthy();
    expect(screen.queryByText(/Queue clear/i)).toBeNull();
  });

  it("labels the combined Triage Nurse worklist", async () => {
    render(<Harness permissions={roles.triage_nurse.permissions} />);

    expect(screen.getByText("Triage worklist")).toBeTruthy();
    expect(await screen.findByText("Flowchart observation checklist")).toBeTruthy();
  });

  it("keeps repeat observations and consultant requests in the triage worklist", async () => {
    const observationRows = [
      { ...cases[0], case_uid: "accepted", patient_display_label: "Patient Accepted", workflow_state: { case_status: "accepted", overdue_vitals_alert_active: true } },
      { ...cases[1], case_uid: "overridden", patient_display_label: "Patient Overridden", workflow_state: { case_status: "overridden" } },
      { ...cases[2], case_uid: "escalated", patient_display_label: "Patient Escalated", workflow_state: { case_status: "escalation_requested", escalation_status: "requested", request_timestamp: "2026-11-30T09:00:00Z" } },
      { ...cases[3], case_uid: "closed", patient_display_label: "Patient Closed", workflow_state: { case_status: "case_closed" } },
    ];
    render(<Harness caseRows={observationRows} permissions={roles.triage_nurse.permissions} />);

    expect(screen.getByText("Patient Accepted")).toBeTruthy();
    expect(screen.queryByText("Patient Overridden")).toBeNull();
    expect(screen.getByText("Patient Escalated")).toBeTruthy();
    expect(screen.queryByText("Patient Closed")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Open Patient Accepted/ }));
    expect(await screen.findByRole("button", { name: "Save", exact: true })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Record test results or supporting information" })).toBeNull();
    expect(api.previewAssessment).not.toHaveBeenCalled();
    expect(api.ensureAssessment).toHaveBeenCalledWith("accepted");
  });

  it("requests an ML estimate only for the selected patient on initial load", async () => {
    render(<Harness />);

    expect(await screen.findByText("Triage recommendation")).toBeTruthy();
    await waitFor(() => expect(api.ensureAssessment).toHaveBeenCalledExactlyOnceWith("case-1"));
    expect(api.previewAssessment).not.toHaveBeenCalled();
  });

  it("does not expose the old loaded-count label", async () => {
    render(<Harness />);

    expect(await screen.findByText("Show 30 more")).toBeTruthy();
    expect(screen.queryByText(/loaded\)/i)).toBeNull();
  });

  it("ignores string safety flags from the model estimate without crashing", async () => {
    api.ensureAssessment.mockResolvedValueOnce({
      final_category: "Very Urgent (Orange)",
      ml_prediction_available: true,
      confidence: 0.44,
      workflow_run_id: "case-1-run",
      safety_flags: "PROVISIONAL_MTS_CATEGORY_PENDING_CLINICIAN_REVIEW",
    });

    render(<Harness />);

    expect(await screen.findByText("Very urgent")).toBeTruthy();
    expect(screen.queryByText("Safety review flags")).toBeNull();
    expect(screen.queryByText("PROVISIONAL_MTS_CATEGORY_PENDING_CLINICIAN_REVIEW")).toBeNull();
    expect(screen.queryByText(/Consult model for this patient/i)).toBeNull();
    expect(screen.queryByText("Record new observations")).toBeNull();
  });

  it("keeps the unreviewed queue in arrival order after an estimate appears", async () => {
    api.ensureAssessment.mockResolvedValueOnce({
      final_category: "Immediate (Red)",
      ml_prediction_available: true,
      confidence: 0.91,
      workflow_run_id: "first-run",
    });
    const outOfOrder = [
      { ...cases[2], case_uid: "late", patient_display_label: "Patient Late", queue_metadata: { intime: "2180-01-01 10:20:00" } },
      { ...cases[0], case_uid: "first", patient_display_label: "Patient First", queue_metadata: { intime: "2180-01-01 10:00:00" } },
      { ...cases[1], case_uid: "middle", patient_display_label: "Patient Middle", queue_metadata: { intime: "2180-01-01 10:10:00" } },
    ];

    const { container } = render(<Harness caseRows={outOfOrder} />);
    expect(await screen.findByText("Patient First")).toBeTruthy();
    await waitFor(() => expect(api.ensureAssessment).toHaveBeenCalledWith("first"));
    await screen.findByText("Immediate");

    const text = container.textContent;
    expect(text.indexOf("Patient First")).toBeLessThan(text.indexOf("Patient Middle"));
    expect(text.indexOf("Patient Middle")).toBeLessThan(text.indexOf("Patient Late"));
  });

  it("shows the selected acuity without the hidden decision-rule explanation", async () => {
    api.ensureAssessment.mockResolvedValueOnce({
      final_category: "Urgent (Yellow)", mts_assessment: { assessment_complete: true },
      predicted_acuity: 3,
      ml_prediction_available: true,
      assigned_acuity_probability: 0.31,
      argmax_acuity: 4,
      argmax_probability: 0.42,
      decision_rule_changed_prediction: true,
      override_applied: true,
      override_note: "Deterministic CRITICAL vital override: CRITICAL_HEART_RATE_ABOVE_130.",
      class_probabilities: { "1": 0.024, "2": 0.121, "3": 0.31, "4": 0.42, "5": 0.125 },
      workflow_run_id: "case-1-run",
    });

    render(<Harness />);

    expect(await screen.findByText("Urgent")).toBeTruthy();
    const accept = screen.getByText("Confirm Acuity 3").closest("button");
    expect(accept).toBeTruthy();
    expect(accept.style.padding).toBe("8px 10px");
    expect(screen.queryByText(/Model's most likely class/i)).toBeNull();
    expect(screen.queryByText(/Safety-adjusted recommendation/i)).toBeNull();
    expect(screen.queryByText(/Rules override/i)).toBeNull();
    expect(screen.queryByText(/CRITICAL_HEART_RATE_ABOVE_130/i)).toBeNull();
  });
});
