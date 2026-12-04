import React from "react";
import { beforeEach, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import App from "../App.jsx";
import { api, decisions, setDemoIdentity } from "../api.js";
import { checklistResponse } from "./mts-fixtures.js";

vi.mock("../api.js", () => ({
  api: {
    authSession: vi.fn(), systemMeta: vi.fn(), listCases: vi.fn(), getCase: vi.fn(),
    notifications: vi.fn(), markNotificationRead: vi.fn(), mtsChecklist: vi.fn(),
    saveMtsChecklist: vi.fn(), ensureAssessment: vi.fn(), workflowQueue: vi.fn(),
    intakeOptions: vi.fn(), createCase: vi.fn(),
  },
  decisions: { accept: vi.fn() },
  setDemoIdentity: vi.fn(),
}));

const caseRows = ["a", "b"].map(uid => ({
  case_uid: uid, patient_display_label: `Case ${uid}`, triage: { chiefcomplaint: "Chest pain" },
}));

beforeEach(() => {
  vi.resetAllMocks();
  api.authSession.mockResolvedValue({
    authenticated: true, roles: ["triage_nurse"], visible_tabs: ["triage_review", "review_queue"],
    can_register_case: true,
    permissions: ["can_view_case", "can_view_workflow_queue", "can_record_mts_checklist", "can_run_triage_assessment"],
  });
  api.systemMeta.mockResolvedValue({});
  api.listCases.mockImplementation(async ({ q }) => ({ cases: q ? [caseRows[1]] : caseRows }));
  api.getCase.mockImplementation(async uid => caseRows.find(row => row.case_uid === uid));
  api.notifications.mockResolvedValue({ notifications: [
    { notification_id: "notice-b", kind: "recheck", case_uid: "b", title: "Repeat observations" },
  ] });
  api.markNotificationRead.mockResolvedValue({});
  api.workflowQueue.mockResolvedValue({ rows: [] });
  api.intakeOptions.mockResolvedValue({ can_register: true, complaint_categories: ["CHEST PAIN"] });
  api.ensureAssessment.mockImplementation(async uid => ({ case_uid: uid, workflow_run_id: `run-${uid}`, final_category: "3", ml_prediction_available: true }));
  api.mtsChecklist.mockImplementation(async uid => checklistResponse(uid));
  api.saveMtsChecklist.mockImplementation(async (uid, body) => ({
    status: "saved", revision: "revision-2", checklist: { ...body, expected_observations_at: null },
  }));
});

async function openDraft({ confirmed = true } = {}) {
  render(<App />);
  fireEvent.click(await screen.findByRole("button", { name: "Enter workspace" }));
  const airway = await screen.findByLabelText("Airway compromise · Present");
  if (confirmed) fireEvent.click(screen.getByLabelText("Confirm selected flowchart for this presentation"));
  fireEvent.click(airway);
  return airway;
}

const navigationDialog = () => screen.getByRole("dialog", { name: "Discard unsaved checklist changes?" });

it("automatically replaces the logged assessment after a checklist answer", async () => {
  const savedAt = "2026-03-20T14:10:00Z";
  api.saveMtsChecklist.mockImplementationOnce(async (_uid, body) => ({
    status: "saved", revision: "revision-2", checklist: { ...body, expected_observations_at: savedAt },
  }));
  api.ensureAssessment.mockResolvedValueOnce({
    case_uid: "a", workflow_run_id: "run-before", final_category: "3", ml_prediction_available: true,
  }).mockResolvedValueOnce({
    case_uid: "a", workflow_run_id: "run-after", final_category: "1", ml_prediction_available: true,
    assessment_timestamp_utc: savedAt,
  });
  render(<App />);
  fireEvent.click(await screen.findByRole("button", { name: "Enter workspace" }));
  expect(await screen.findByText("Urgent", { exact: true })).toBeTruthy();
  fireEvent.click(screen.getByLabelText("Confirm selected flowchart for this presentation"));
  fireEvent.click(screen.getByLabelText("Airway compromise · Present"));

  expect(await screen.findByText("Immediate", { exact: true })).toBeTruthy();
  expect(api.saveMtsChecklist).toHaveBeenCalledOnce();
  expect(api.ensureAssessment.mock.calls).toEqual([["a"], ["a"]]);
  expect(api.saveMtsChecklist.mock.invocationCallOrder[0]).toBeLessThan(api.ensureAssessment.mock.invocationCallOrder[1]);
});

it("locks an expired workspace and removes unsaved case data from the screen", async () => {
  await openDraft();
  fireEvent(window, new Event("alter:session-expired"));
  expect(await screen.findByRole("heading", { name: "Session expired" })).toBeTruthy();
  expect(screen.queryByLabelText("Airway compromise · Present")).toBeNull();
  expect(screen.queryByRole("button", { name: "Review Queue" })).toBeNull();
  expect(screen.getByRole("link", { name: "Return to sign-in" }).getAttribute("href")).toBe("/");
  expect(api.saveMtsChecklist).not.toHaveBeenCalled();
});

it("keeps a positive draft on keyboard cancellation and guards a browser reload", async () => {
  const airway = await openDraft();
  const sidebar = screen.getByRole("button", { name: "Review Queue" });
  sidebar.focus();
  fireEvent.click(sidebar);
  expect(navigationDialog().contains(document.activeElement)).toBe(true);
  fireEvent.keyDown(document.activeElement, { key: "Escape" });
  expect(document.activeElement).toBe(sidebar);
  expect(airway.getAttribute("aria-pressed")).toBe("true");
  const unload = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(unload);
  expect(unload.defaultPrevented).toBe(true);
  expect(api.saveMtsChecklist).not.toHaveBeenCalled();
  expect(api.ensureAssessment).toHaveBeenCalledExactlyOnceWith("a");
});

it("waits for a successful save before navigating and keeps a failed draft intact", async () => {
  const airway = await openDraft();
  api.saveMtsChecklist.mockRejectedValueOnce(new Error("Revision conflict"));
  fireEvent.click(screen.getByRole("button", { name: "Review Queue" }));
  fireEvent.click(within(navigationDialog()).getByRole("button", { name: "Save and continue" }));
  await screen.findByText(/Could not save the draft/);
  expect(airway.getAttribute("aria-pressed")).toBe("true");
  fireEvent.click(within(navigationDialog()).getByRole("button", { name: "Save and continue" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(api.saveMtsChecklist).toHaveBeenLastCalledWith("a", expect.objectContaining({
    expected_revision: null,
    observations: expect.objectContaining({ airway_compromise: expect.objectContaining({ state: "assessed", value: true }) }),
  }));
  expect(screen.queryByLabelText("Airway compromise · Present")).toBeNull();
  expect(api.ensureAssessment.mock.calls).toEqual([["a"], ["a"]]);
});

it("keeps a searched-out draft and requires confirmation for notifications and sign-out", async () => {
  const airway = await openDraft({ confirmed: false });
  fireEvent.change(screen.getByPlaceholderText("Search by complaint, patient, or stay..."), { target: { value: "case b" } });
  await waitFor(() => expect(screen.queryByRole("button", { name: "Open Case a" })).toBeNull());
  expect(airway.getAttribute("aria-pressed")).toBe("true");
  fireEvent.click(screen.getByTitle("Notifications"));
  fireEvent.click(await screen.findByRole("button", { name: "Open case" }));
  await screen.findByRole("dialog");
  fireEvent.click(within(navigationDialog()).getByRole("button", { name: "Keep editing" }));
  expect(api.markNotificationRead).not.toHaveBeenCalled();
  expect(airway.getAttribute("aria-pressed")).toBe("true");
  fireEvent.click(screen.getByTitle("Sign out"));
  expect(setDemoIdentity).not.toHaveBeenCalled();
  fireEvent.click(within(navigationDialog()).getByRole("button", { name: "Discard and leave" }));
  expect(await screen.findByRole("button", { name: "Enter workspace" })).toBeTruthy();
  expect(setDemoIdentity).toHaveBeenCalledWith(null, null);
  expect(api.saveMtsChecklist).not.toHaveBeenCalled();
});

it("opens an active case's notification without discarding or re-saving its draft", async () => {
  api.notifications.mockResolvedValue({ notifications: [
    { notification_id: "notice-a", kind: "recheck", case_uid: "a", title: "Repeat observations" },
  ] });
  const airway = await openDraft();
  fireEvent.click(screen.getByTitle("Notifications"));
  fireEvent.click(await screen.findByRole("button", { name: "Open case" }));
  await waitFor(() => expect(api.markNotificationRead).toHaveBeenCalledWith("notice-a"));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(airway.getAttribute("aria-pressed")).toBe("true");
  expect(api.saveMtsChecklist).not.toHaveBeenCalled();
});

it("removes a confirmed case immediately and opens it from the review queue", async () => {
  api.authSession.mockResolvedValue({
    authenticated: true, roles: ["triage_nurse"], visible_tabs: ["triage_review", "review_queue"],
    permissions: ["can_view_case", "can_view_workflow_queue", "can_run_triage_assessment", "can_accept_acuity"],
  });
  api.ensureAssessment.mockResolvedValueOnce({
    case_uid: "a", workflow_run_id: "run-a", final_category: "3", ml_prediction_available: true,
    mts_assessment: { assessment_complete: true },
  });
  const savedState = { case_status: "reviewed", review_status: "accepted_as_presented", assigned_acuity: 3, state_revision: 2 };
  decisions.accept.mockResolvedValue({ case_uid: "a", workflow_state: savedState });
  api.listCases.mockResolvedValueOnce({ cases: caseRows }).mockReturnValueOnce(new Promise(() => {}));
  api.workflowQueue.mockResolvedValue({ rows: [{ case_uid: "a", ...savedState }] });

  render(<App />);
  fireEvent.click(await screen.findByRole("button", { name: "Enter workspace" }));
  const confirm = await screen.findByRole("button", { name: "Confirm Acuity 3" });
  fireEvent.click(confirm);
  await waitFor(() => expect(screen.queryByRole("button", { name: "Open Case a" })).toBeNull());
  expect(screen.getByRole("button", { name: "Open Case b" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Review Queue" }));
  expect(await screen.findByRole("button", { name: "Open Case a" })).toBeTruthy();
});

it("refreshes the review queue if confirmation finishes after navigation", async () => {
  api.authSession.mockResolvedValue({
    authenticated: true, roles: ["triage_nurse"], visible_tabs: ["triage_review", "review_queue"],
    permissions: ["can_view_case", "can_view_workflow_queue", "can_run_triage_assessment", "can_accept_acuity"],
  });
  api.ensureAssessment.mockResolvedValueOnce({
    case_uid: "a", workflow_run_id: "run-a", final_category: "3", ml_prediction_available: true,
    mts_assessment: { assessment_complete: true },
  });
  const state = { case_status: "reviewed", review_status: "accepted_as_presented", assigned_acuity: 3 };
  let save;
  decisions.accept.mockReturnValue(new Promise(resolve => { save = resolve; }));
  api.workflowQueue.mockResolvedValueOnce({ rows: [] }).mockResolvedValueOnce({ rows: [{ case_uid: "a", ...state }] });

  render(<App />);
  fireEvent.click(await screen.findByRole("button", { name: "Enter workspace" }));
  fireEvent.click(await screen.findByRole("button", { name: "Confirm Acuity 3" }));
  fireEvent.click(screen.getByRole("button", { name: "Review Queue" }));
  await waitFor(() => expect(api.workflowQueue).toHaveBeenCalledTimes(1));
  expect(screen.queryByRole("button", { name: "Open Case a" })).toBeNull();
  save({ case_uid: "a", workflow_state: state });
  expect(await screen.findByRole("button", { name: "Open Case a" })).toBeTruthy();
  expect(api.workflowQueue).toHaveBeenCalledTimes(2);
});

it.each(["older response", "failed refresh"])("keeps a new registration at the top with a %s", async outcome => {
  const entered = { case_uid: "new-case", patient_display_label: "Entered Case", triage: { chiefcomplaint: "Chest pain", heartrate: 84 }, record_origin: "staff_entered",
    queue_metadata: { intime: "2026-03-19T14:00:00Z", submitted_at_utc: "2026-03-20T14:10:00Z" } };
  const prior = { ...caseRows[1], record_origin: "staff_entered",
    queue_metadata: { intime: "2026-03-20T14:00:00Z", submitted_at_utc: "2026-03-20T14:05:00Z" } };
  const preloaded = { ...caseRows[0], queue_metadata: { intime: "2024-01-01T10:00:00Z" } };
  let releaseRefresh, failRefresh;
  api.createCase.mockResolvedValue(entered);
  api.listCases.mockResolvedValueOnce({ cases: [prior, preloaded] })
    .mockImplementationOnce(() => new Promise((resolve, reject) => {
      releaseRefresh = resolve;
      failRefresh = reject;
    }));
  api.getCase.mockImplementation(async uid => [entered, prior, preloaded].find(row => row.case_uid === uid));

  render(<App />);
  fireEvent.click(await screen.findByRole("button", { name: "Enter workspace" }));
  fireEvent.click(await screen.findByRole("button", { name: "New case" }));
  const form = await screen.findByRole("dialog", { name: "New case" });
  fireEvent.change(within(form).getByLabelText("Presenting complaint"), { target: { value: "Chest pain" } });
  fireEvent.change(within(form).getByLabelText("Age (years)"), { target: { value: "48" } });
  fireEvent.click(within(form).getByRole("button", { name: "Create case" }));
  await waitFor(() => expect(api.createCase).toHaveBeenCalledWith(expect.objectContaining({ chiefcomplaint: "Chest pain", age: 48 })));
  const queueButtons = () => screen.getAllByRole("button", { name: /^Open (Entered Case|Case [ab])$/ });
  expect(await screen.findByRole("button", { name: "Open Entered Case" })).toBe(queueButtons()[0]);
  await act(async () => {
    if (outcome === "older response") releaseRefresh({ cases: [preloaded, prior] });
    else failRefresh(new Error("Worklist unavailable"));
  });
  expect(screen.getByRole("button", { name: "Open Entered Case" })).toBe(queueButtons()[0]);
  if (outcome === "older response") expect(screen.getByRole("button", { name: "Open Case b" })).toBe(queueButtons()[1]);
  else expect(screen.getByText("Case saved. The rest of the worklist could not be refreshed.")).toBeTruthy();
  expect(await screen.findByText("Staff-entered case")).toBeTruthy();
  await waitFor(() => expect(api.ensureAssessment).toHaveBeenLastCalledWith("new-case"));
});

it.each(["triage_nurse", "security_admin"])("hides case entry when the %s session cannot register", async role => {
  api.authSession.mockResolvedValue({
    authenticated: true, roles: [role], visible_tabs: ["triage_review"],
    permissions: ["can_view_case", "can_record_mts_checklist"], can_register_case: false,
  });
  render(<App />);
  fireEvent.click(await screen.findByRole("button", { name: "Enter workspace" }));
  await screen.findByText("Triage worklist");
  expect(screen.queryByRole("button", { name: "New case" })).toBeNull();
  expect(screen.queryByRole("dialog", { name: "New case" })).toBeNull();
});
