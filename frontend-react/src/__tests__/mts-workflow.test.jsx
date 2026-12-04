import React from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import MTSChecklist from "../MTSChecklist.jsx";
import MTSEvaluation from "../MTSEvaluation.jsx";
import MTSTrace from "../MTSTrace.jsx";
import { api } from "../api.js";
import { checklistResponse, emptyEvaluation } from "./mts-fixtures.js";

vi.mock("../api.js", () => ({ api: { mtsChecklist: vi.fn(), saveMtsChecklist: vi.fn(), mtsEvaluation: vi.fn() } }));
const patient = { case_uid: "a", triage: { heartrate: 88, temperature: 98.6, temperature_unit: "F" } };
beforeEach(() => { vi.resetAllMocks(); vi.spyOn(window, "confirm").mockReturnValue(true); api.mtsChecklist.mockResolvedValue(checklistResponse("a")); });
afterEach(cleanup);

it("saves several answers once and triggers a new assessment with the returned revision", async () => {
  const onSaved = vi.fn();
  api.saveMtsChecklist.mockImplementation(async (_, body) => ({
    status: "saved", revision: "saved", assessment_required: true,
    checklist: { ...body, expected_observations_at: "2026-03-20T14:10:00Z" },
  }));
  render(<MTSChecklist c={patient} permissions={["can_record_mts_checklist", "can_run_triage_assessment"]} onSaved={onSaved} />);
  const airway = await screen.findByLabelText("Airway compromise · Present");
  fireEvent.click(airway);
  expect(api.saveMtsChecklist).not.toHaveBeenCalled();
  fireEvent.click(screen.getByLabelText("Confirm selected flowchart for this presentation"));
  fireEvent.click(screen.getByLabelText("Cardiac pain · Absent"));
  expect(api.saveMtsChecklist).not.toHaveBeenCalled();
  await waitFor(() => expect(onSaved).toHaveBeenCalledExactlyOnceWith("a", expect.objectContaining({ revision: "saved" }), true));
  expect(api.saveMtsChecklist).toHaveBeenCalledExactlyOnceWith("a", expect.objectContaining({
    observations: expect.objectContaining({
      airway_compromise: expect.objectContaining({ value: true }),
      cardiac_pain: expect.objectContaining({ value: false }),
    }),
  }));
  fireEvent.click(screen.getByLabelText("Airway compromise · Absent"));
  await waitFor(() => expect(api.saveMtsChecklist).toHaveBeenCalledTimes(2));
  expect(api.saveMtsChecklist).toHaveBeenLastCalledWith("a", expect.objectContaining({
    expected_revision: "saved", expected_observations_at: "2026-03-20T14:10:00Z",
  }));
});

it("commits typed vitals after editing and keeps a failed autosave available for manual retry", async () => {
  const onSaved = vi.fn();
  api.saveMtsChecklist.mockRejectedValueOnce(new Error("Service temporarily unavailable"));
  api.saveMtsChecklist.mockImplementation(async (_, body) => ({ status: "saved", revision: "new", checklist: body }));
  render(<MTSChecklist c={patient} permissions={["can_record_mts_checklist"]} onSaved={onSaved} />);
  fireEvent.click(await screen.findByLabelText("Confirm selected flowchart for this presentation"));
  fireEvent.click(screen.getByLabelText("Temperature · Record reading"));
  const reading = screen.getByLabelText("Temperature measurement");
  vi.useFakeTimers();
  try {
    fireEvent.focus(reading);
    fireEvent.change(reading, { target: { value: "36" } });
    await act(async () => vi.advanceTimersByTimeAsync(500));
    expect(api.saveMtsChecklist).not.toHaveBeenCalled();
    fireEvent.change(reading, { target: { value: "36,8" } });
    fireEvent.blur(reading);
    await act(async () => vi.advanceTimersByTimeAsync(500));
    expect(screen.getByText("Service temporarily unavailable")).toBeTruthy();
    expect(reading.value).toBe("36,8");
    await act(async () => vi.advanceTimersByTimeAsync(900));
    expect(api.saveMtsChecklist).toHaveBeenCalledTimes(1);
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Save", exact: true })));
    expect(onSaved).toHaveBeenCalledOnce();
    expect(api.saveMtsChecklist).toHaveBeenLastCalledWith("a", expect.objectContaining({
      observations: expect.objectContaining({ temperature: expect.objectContaining({ value: 36.8 }) }),
    }));
  } finally { vi.useRealTimers(); }
});

it("keeps answering during a save and submits the latest edits against the acknowledged revision", async () => {
  const initial = checklistResponse("a");
  initial.checklist = { flowchart_id: "chest_pain", flowchart_confirmed: true, observations: {}, notes: "" };
  api.mtsChecklist.mockResolvedValue(initial);
  let releaseFirstSave;
  const time = "2026-03-20T14:10:00Z";
  api.saveMtsChecklist.mockImplementationOnce((_, body) => new Promise(resolve => {
    releaseFirstSave = () => resolve({
      revision: "first", checklist: { ...body, expected_observations_at: time },
    });
  })).mockImplementation(async (_, body) => ({ revision: "second", checklist: body }));
  const onSaved = vi.fn();
  render(<MTSChecklist c={patient} permissions={["can_record_mts_checklist"]} onSaved={onSaved} />);
  fireEvent.click(await screen.findByLabelText("Airway compromise · Present"));
  fireEvent.click(screen.getByText("Save"));
  await screen.findByText("Saving…");

  const cardiac = screen.getByLabelText("Cardiac pain · Present");
  expect(cardiac.disabled).toBe(false);
  cardiac.focus();
  fireEvent.click(cardiac);
  await act(async () => releaseFirstSave());
  expect(screen.getByLabelText("Cardiac pain · Present")).toBe(cardiac);
  expect(document.activeElement).toBe(cardiac);
  expect(cardiac.getAttribute("aria-pressed")).toBe("true");
  expect(onSaved).not.toHaveBeenCalled();

  await waitFor(() => expect(api.saveMtsChecklist).toHaveBeenCalledTimes(2));
  expect(api.saveMtsChecklist).toHaveBeenLastCalledWith("a", expect.objectContaining({
    expected_revision: "first", expected_observations_at: time,
    observations: expect.objectContaining({
      airway_compromise: expect.objectContaining({ state: "assessed", value: true }),
      cardiac_pain: expect.objectContaining({ state: "assessed", value: true }),
    }),
  }));
  expect(onSaved).toHaveBeenCalledExactlyOnceWith("a", expect.objectContaining({ revision: "second" }), true);
});

it("keeps the checklist mounted when the worklist reports the saved revision", async () => {
  const initial = checklistResponse("a");
  initial.checklist = { flowchart_id: "chest_pain", flowchart_confirmed: true, observations: {}, notes: "" };
  api.mtsChecklist.mockResolvedValueOnce(initial).mockImplementation(() => new Promise(() => {}));
  const time = "2026-03-20T14:10:00Z";
  api.saveMtsChecklist.mockImplementation(async (_, body) => ({
    revision: "saved", checklist: { ...body, expected_observations_at: time },
  }));
  const permissions = ["can_record_mts_checklist"];
  const { rerender } = render(<MTSChecklist c={patient} permissions={permissions} />);
  const cardiac = await screen.findByLabelText("Cardiac pain · Present");
  cardiac.focus();
  fireEvent.click(cardiac);
  fireEvent.click(screen.getByText("Save"));
  await screen.findByText("Observations saved");
  rerender(<MTSChecklist c={{ ...patient, workflow_state: {
    mts_checklist_revision: "saved", latest_triage_updates_at: time,
  } }} permissions={permissions} />);
  expect(api.mtsChecklist).toHaveBeenCalledOnce();
  expect(screen.getByLabelText("Cardiac pain · Present")).toBe(cardiac);
  expect(document.activeElement).toBe(cardiac);
  expect(screen.queryByText("Loading flowchart checklist…")).toBeNull();
});

it("offers the newly saved vital as the recorded reading without reloading the checklist", async () => {
  const initial = checklistResponse("a");
  initial.catalog = { ...initial.catalog, model_measurement_fields: ["heartrate"] };
  initial.checklist = {
    flowchart_id: "chest_pain", flowchart_confirmed: true,
    observations: { heartrate: { state: "source_recorded", value: 88 } }, notes: "",
  };
  api.mtsChecklist.mockResolvedValue(initial);
  api.saveMtsChecklist.mockImplementation(async (_, body) => ({
    revision: "saved", checklist: { ...body, reassessed_measurements: [] },
  }));
  render(<MTSChecklist c={patient} permissions={["can_record_mts_checklist"]} />);
  fireEvent.click(await screen.findByLabelText("Heart rate · Record reading"));
  fireEvent.change(screen.getByLabelText("Heart rate measurement"), { target: { value: "97" } });
  fireEvent.click(screen.getByText("Save"));
  await screen.findByText("Observations saved");
  fireEvent.click(screen.getByLabelText("Heart rate · Use recorded reading"));
  fireEvent.click(screen.getByText("Save"));
  await waitFor(() => expect(api.saveMtsChecklist).toHaveBeenCalledTimes(2));
  expect(api.mtsChecklist).toHaveBeenCalledOnce();
  expect(api.saveMtsChecklist.mock.calls[1][1].observations.heartrate).toMatchObject({
    state: "recorded", value: 97,
  });
  expect(api.saveMtsChecklist.mock.calls[1][1].reassessed_measurements).toEqual([]);
});

it("reopens the checklist after a temporary read failure", async () => {
  api.mtsChecklist.mockRejectedValueOnce(new Error("Checklist unavailable"));
  render(<MTSChecklist c={patient} permissions={["can_record_mts_checklist"]} />);
  expect(await screen.findByText("Checklist unavailable")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Retry checklist" }));
  expect(await screen.findByLabelText("MTS flowchart")).toBeTruthy();
});

it("keeps source values distinct from assessed measurements and never prechecks a clinical finding", async () => {
  api.saveMtsChecklist.mockImplementation(async (_, body) => ({ revision: "saved", checklist: body }));
  render(<MTSChecklist c={patient} permissions={["can_record_mts_checklist"]} />);
  expect((await screen.findByText("Vitals and pain score")).closest("details").open).toBe(true);
  expect(screen.queryByLabelText("Heart rate measurement")).toBeNull();
  expect(screen.getByLabelText("Heart rate · Use recorded reading").getAttribute("aria-pressed")).toBe("true");
  const temperature = within(screen.getByRole("group", { name: "Temperature reading" }));
  expect(temperature.getByText("37")).toBeTruthy();
  expect(temperature.getByText("°C")).toBeTruthy();
  expect(temperature.getByText("Source recorded reading")).toBeTruthy();
  expect(screen.getByLabelText("Airway compromise · Not assessed").getAttribute("aria-pressed")).toBe("true");
  fireEvent.click(screen.getByLabelText("Confirm selected flowchart for this presentation"));
  fireEvent.click(screen.getByLabelText("Heart rate · Record reading"));
  expect(screen.getByText("Heart rate needs a valid reading.")).toBeTruthy();
  expect(screen.getByText("Save").disabled).toBe(true);
  const heart = screen.getByLabelText("Heart rate measurement");
  expect(heart.value).toBe("");
  expect(heart.type).toBe("text");
  expect(heart.inputMode).toBe("decimal");
  fireEvent.change(heart, { target: { value: "not a reading" } });
  expect(screen.getByText("Save").disabled).toBe(true);
  fireEvent.change(heart, { target: { value: "401" } });
  expect(screen.getByText("Save").disabled).toBe(true);
  fireEvent.change(heart, { target: { value: "88,5" } });
  fireEvent.click(screen.getByText("Save"));
  await waitFor(() => expect(api.saveMtsChecklist).toHaveBeenCalledOnce());
  const [, body] = api.saveMtsChecklist.mock.calls[0];
  expect(body.observations.heartrate).toEqual({ state: "assessed", value: 88.5, note: "" });
  expect(body.observations.temperature).toMatchObject({ state: "source_recorded", value: (98.6 - 32) * 5 / 9 });
});

it("keeps numeric measurements open by default and lets a nurse collapse them", async () => {
  render(<MTSChecklist c={patient} permissions={["can_record_mts_checklist"]} />);
  const vitals = await screen.findByText("Vitals and pain score");
  const details = vitals.closest("details");
  expect(details.open).toBe(true);
  fireEvent.click(vitals);
  expect(details.open).toBe(false);
  fireEvent.click(screen.getByLabelText("Airway compromise · Present"));
  expect(details.open).toBe(false);
  fireEvent.click(vitals);
  expect(details.open).toBe(true);
});

it("hides measured rules and definitions without dropping previously saved evidence", async () => {
  const response = checklistResponse("a");
  const chart = response.catalog.flowcharts.chest_pain;
  const predicate = { id: "very_low_spo2", label: "Very low SpO₂", priority: 2, kind: "measurement_predicate" };
  response.catalog = { ...response.catalog, flowcharts: { chest_pain: { ...chart, rules: [
    { ...chart.rules[0], assessment_help: "Assess airway compromise." }, ...chart.rules.slice(1), predicate,
  ] } } };
  response.checklist = { flowchart_id: "chest_pain", flowchart_confirmed: true,
    observations: { very_low_spo2: { state: "assessed", value: true } }, notes: "" };
  api.mtsChecklist.mockResolvedValue(response);
  api.saveMtsChecklist.mockImplementation(async (_, body) => ({ revision: "saved", checklist: body }));
  render(<MTSChecklist c={patient} permissions={["can_record_mts_checklist"]} />);
  fireEvent.click(await screen.findByLabelText("Airway compromise · Absent"));
  expect(screen.queryByText(/Assess airway compromise|Definitions?|From measurements|Very low SpO₂/)).toBeNull();
  fireEvent.click(screen.getByText("Save"));
  await waitFor(() => expect(api.saveMtsChecklist).toHaveBeenCalledOnce());
  expect(api.saveMtsChecklist.mock.calls[0][1].observations.very_low_spo2).toEqual({ state: "assessed", value: true });
});

it("saves explicit unavailable findings, version and concurrency tokens only after nurse confirmation", async () => {
  const response = { ...checklistResponse("a"), revision: "rev-before", observations_at: "observed-before" };
  api.mtsChecklist.mockResolvedValue(response);
  const onSaved = vi.fn();
  api.saveMtsChecklist.mockImplementation(async (_, body) => ({ revision: "rev-after", checklist: { ...body, expected_observations_at: "observed-after" } }));
  render(<MTSChecklist c={patient} permissions={["can_record_mts_checklist"]} onSaved={onSaved} />);
  fireEvent.click(await screen.findByLabelText("Heart rate · Unavailable"));
  fireEvent.click(screen.getByLabelText("Confirm selected flowchart for this presentation"));
  fireEvent.click(screen.getByText("Save"));
  await waitFor(() => expect(api.saveMtsChecklist).toHaveBeenCalledTimes(1));
  const [uid, body] = api.saveMtsChecklist.mock.calls[0];
  expect(uid).toBe("a");
  expect(body.expected_revision).toBe("rev-before");
  expect(body.expected_observations_at).toBe("observed-before");
  expect(body.catalog_sha256).toBe(response.catalog.sha256);
  expect(body.observations.heartrate).toMatchObject({ state: "unavailable", value: null });
  expect(body.observations.airway_compromise).toBeUndefined();
  await waitFor(() => expect(onSaved).toHaveBeenCalledWith("a", expect.objectContaining({ revision: "rev-after" }), true));
});

it("requires an explanation for a different chart and drops findings belonging to the previous chart", async () => {
  render(<MTSChecklist c={patient} permissions={["can_record_mts_checklist"]} />);
  fireEvent.click(await screen.findByLabelText("Airway compromise · Present"));
  fireEvent.change(screen.getByLabelText("MTS flowchart"), { target: { value: "major_trauma" } });
  expect(screen.getByRole("dialog", { name: "Change flowchart?" })).toBeTruthy();
  expect(screen.getByLabelText("Airway compromise · Present").getAttribute("aria-pressed")).toBe("true");
  fireEvent.click(screen.getByRole("button", { name: "Change flowchart", exact: true }));
  expect(screen.queryByLabelText("Airway compromise · Present")).toBeNull();
  expect(screen.getByLabelText("Shock · Not assessed").getAttribute("aria-pressed")).toBe("true");
  fireEvent.click(screen.getByLabelText("Confirm selected flowchart for this presentation"));
  expect(screen.getByText("Save").disabled).toBe(true);
  fireEvent.change(screen.getByLabelText("Flowchart selection reason"), { target: { value: "Test chart choice only" } });
  expect(screen.getByText("Save").disabled).toBe(false);
});

function groupedChecklist() {
  const response = checklistResponse("a");
  const base = response.catalog.flowcharts.chest_pain;
  const oxygen = "on_supplemental_oxygen";
  const groupedRules = [
    { id: "severe_pain", label: "Severe pain", priority: 2 },
    { id: "vomiting_blood", label: "Vomiting blood", priority: 2, assessment_help: "Blood in vomit", definition_source_page: 185 },
    { id: "persistent_vomiting", label: "Persistent vomiting", priority: 3 },
    { id: "significant_cardiac_history", label: "Significant cardiac history", priority: 3 },
    { id: "moderate_pain", label: "Moderate pain", priority: 3 },
    { id: "pleuritic_pain", label: "Pleuritic pain", priority: 3 },
    { id: "history_of_acutely_vomiting_blood", label: "History of acutely vomiting blood", priority: 3 },
    { id: "vomiting", label: "Vomiting", priority: 4 },
    { id: "recent_mild_pain", label: "Recent mild pain", priority: 4 },
  ];
  response.catalog = { ...response.catalog,
    measurements: { ...response.catalog.measurements, [oxygen]: { kind: "boolean", label: "Receiving supplemental oxygen" } },
    model_measurement_fields: base.measurement_fields,
    flowcharts: { ...response.catalog.flowcharts,
      chest_pain: { ...base, measurement_fields: [...base.measurement_fields, oxygen], rules: [...base.rules, ...groupedRules] },
    } };
  return response;
}

it("places related cardiac, pain and vomiting questions together while keeping answers independent", async () => {
  const response = groupedChecklist();
  api.mtsChecklist.mockResolvedValue(response);
  api.saveMtsChecklist.mockImplementation(async (_, body) => ({ revision: "saved", checklist: body }));
  render(<MTSChecklist c={patient} permissions={["can_record_mts_checklist"]} />);
  const immediate = await screen.findByLabelText("Airway compromise · Present");
  const pain = screen.getByText("Pain severity", { selector: "legend" }).closest("fieldset");
  const recentPain = screen.getByRole("button", { name: "Pain in the last 7 days · Not assessed", pressed: true });
  const vomiting = screen.getByRole("button", { name: "Vomiting · Vomiting with blood" }).closest("fieldset");
  const vomitingGroup = within(vomiting);
  expect(pain.closest("details")).toBeNull();
  const firstQuestion = immediate.closest("fieldset");
  expect(firstQuestion.previousElementSibling).toBeNull();
  const cardiacPain = screen.getByRole("group", { name: "Cardiac pain", exact: true });
  expect(cardiacPain.nextElementSibling).toBe(screen.getByRole("group", { name: "Significant cardiac history" }));
  const pleuriticPain = screen.getByRole("group", { name: "Pleuritic pain" });
  expect(pain.nextElementSibling).toBe(pleuriticPain);
  expect(pleuriticPain.nextElementSibling).toBe(recentPain.closest("fieldset"));
  const vomitingHistory = screen.getByRole("group", { name: "Previous episode of vomiting blood (last 24 hours)" });
  expect(vomiting.nextElementSibling).toBe(vomitingHistory);
  expect(within(pain).getAllByRole("button").map(button => button.textContent)).toEqual([
    "Severe", "Moderate", "Absent", "Not assessed", "Repeat pending", "Unavailable",
  ]);
  expect(screen.getAllByRole("combobox")).toEqual([screen.getByLabelText("MTS flowchart")]);
  expect(screen.queryByText(/Immediate findings|Very urgent findings|Standard findings/)).toBeNull();
  expect(vomitingGroup.getAllByRole("button").map(button => button.textContent)).toEqual([
    "No vomiting", "Vomiting, no blood", "Persistent vomiting, no blood", "Vomiting with blood", "Not assessed", "Repeat pending", "Unavailable",
  ]);
  fireEvent.click(vomitingGroup.getByRole("button", { name: "Vomiting · Persistent vomiting, no blood" }));
  fireEvent.click(vomitingGroup.getByRole("button", { name: "Vomiting · Vomiting with blood" }));
  expect(vomitingGroup.getAllByRole("button", { pressed: true }).map(button => button.textContent)).toEqual(["Vomiting with blood"]);
  fireEvent.click(within(pain).getByRole("button", { name: "Pain severity · Severe" }));
  fireEvent.click(within(pain).getByRole("button", { name: "Pain severity · Moderate" }));
  expect(within(pain).getByRole("button", { name: "Pain severity · Severe" }).getAttribute("aria-pressed")).toBe("false");
  expect(within(pain).getByRole("button", { name: "Pain severity · Moderate" }).getAttribute("aria-pressed")).toBe("true");
  fireEvent.click(screen.getByRole("button", { name: "Pain in the last 7 days · Present" }));
  fireEvent.click(within(pain).getByRole("button", { name: "Pain severity · Absent" }));
  expect(within(pain).getAllByRole("button", { pressed: true }).map(button => button.textContent)).toEqual(["Absent"]);
  fireEvent.click(screen.getByRole("button", { name: "Pleuritic pain · Present" }));
  fireEvent.click(screen.getByRole("button", { name: "Receiving supplemental oxygen · No" }));
  fireEvent.click(screen.getByRole("button", { name: "Previous episode of vomiting blood (last 24 hours) · Present" }));
  expect(within(vomiting).queryByText("Individual findings")).toBeNull();
  expect(screen.queryByText(/blood in vomit|definitions?|source p\.|source and implementation scope/i)).toBeNull();
  fireEvent.click(screen.getByLabelText("Confirm selected flowchart for this presentation"));
  fireEvent.click(screen.getByText("Save"));
  await waitFor(() => expect(api.saveMtsChecklist).toHaveBeenCalledOnce());
  const [, body] = api.saveMtsChecklist.mock.calls[0];
  for (const id of ["history_of_acutely_vomiting_blood", "pleuritic_pain", "recent_mild_pain"]) {
    expect(body.observations[id]).toMatchObject({ state: "assessed", value: true });
  }
  expect(body.observations.severe_pain).toMatchObject({ state: "assessed", value: false });
  expect(body.observations.moderate_pain).toMatchObject({ state: "assessed", value: false });
  expect(body.observations.significant_cardiac_history).toBeUndefined();
  for (const id of ["vomiting", "persistent_vomiting", "vomiting_blood"]) expect(body.observations[id]).toBeUndefined();
  expect(body.vomiting_pattern).toBe("blood");
  expect(body.observations.on_supplemental_oxygen).toMatchObject({ state: "assessed", value: false });
});

it("keeps repeat-pending status distinct from a positive vomiting response", async () => {
  api.mtsChecklist.mockResolvedValue(groupedChecklist());
  api.saveMtsChecklist.mockImplementation(async (_, body) => ({ revision: "saved", checklist: body }));
  render(<MTSChecklist c={patient} permissions={["can_record_mts_checklist"]} />);
  fireEvent.click(await screen.findByRole("button", { name: "Vomiting · Persistent vomiting, no blood" }));
  fireEvent.click(screen.getByRole("button", { name: "Vomiting · Repeat pending" }));
  fireEvent.click(screen.getByLabelText("Confirm selected flowchart for this presentation"));
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(api.saveMtsChecklist).toHaveBeenCalledOnce());
  const { observations, vomiting_pattern } = api.saveMtsChecklist.mock.calls[0][1];
  expect(vomiting_pattern).toBeNull();
  for (const id of ["vomiting", "persistent_vomiting", "vomiting_blood"]) {
    expect(observations[id]).toMatchObject({ state: "repeat_pending", value: null });
  }
  expect(observations.history_of_acutely_vomiting_blood).toBeUndefined();
});

it("edits mixed legacy answers individually and preserves the other findings", async () => {
  const response = groupedChecklist();
  const old = { state: "assessed", value: true };
  const observations = { severe_pain: old, moderate_pain: old, recent_mild_pain: { state: "assessed", value: false },
    persistent_vomiting: old, vomiting_blood: { state: "unavailable", value: null } };
  response.checklist = { flowchart_id: "chest_pain", flowchart_confirmed: true, observations, notes: "" };
  api.mtsChecklist.mockResolvedValue(response);
  api.saveMtsChecklist.mockImplementation(async (_, body) => ({ revision: "saved", checklist: body }));
  render(<MTSChecklist c={patient} permissions={["can_record_mts_checklist"]} />);
  expect(await screen.findByRole("button", { name: "Severe pain · Present", pressed: true })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Moderate pain · Present", pressed: true })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Pain in the last 7 days · Absent", pressed: true })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Vomiting blood · Unavailable", pressed: true })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Persistent vomiting · Present", pressed: true })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Vomiting · Not assessed", pressed: true })).toBeTruthy();
  const firstVomiting = screen.getByRole("group", { name: "Vomiting blood", exact: true });
  const persistentVomiting = screen.getByRole("group", { name: "Persistent vomiting", exact: true });
  const vomiting = screen.getByRole("group", { name: "Vomiting", exact: true });
  expect(firstVomiting.nextElementSibling).toBe(persistentVomiting);
  expect(persistentVomiting.nextElementSibling).toBe(vomiting);
  expect(vomiting.nextElementSibling).toBe(screen.getByRole("group", { name: "Previous episode of vomiting blood (last 24 hours)" }));
  expect(screen.queryByText(/Review recorded (vomiting )?answers/)).toBeNull();
  expect(screen.queryByRole("button", { name: "Vomiting · Persistent vomiting, no blood" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Pain severity · Severe" })).toBeNull();
  fireEvent.click(screen.getByText("Save"));
  await waitFor(() => expect(api.saveMtsChecklist).toHaveBeenCalledOnce());
  expect(api.saveMtsChecklist.mock.calls[0][1].observations).toEqual(observations);
  fireEvent.click(screen.getByRole("button", { name: "Severe pain · Unavailable" }));
  fireEvent.click(screen.getByText("Save"));
  await waitFor(() => expect(api.saveMtsChecklist).toHaveBeenCalledTimes(2));
  const next = api.saveMtsChecklist.mock.calls[1][1].observations;
  expect(next).toEqual({ ...observations, severe_pain: { state: "unavailable", value: null, note: "" } });
});

it("places each bleeding and deficit pair together after the immediate findings", async () => {
  const response = checklistResponse("a");
  const chart = response.catalog.flowcharts.chest_pain;
  const rules = [
    ["exsanguinating_haemorrhage", "Exsanguinating haemorrhage", 1],
    ["shock", "Shock", 1],
    ["uncontrollable_major_haemorrhage", "Uncontrollable major haemorrhage", 2],
    ["new_neurological_deficit_less_than_24_hours_old", "New neurological deficit less than 24 hours old", 2],
    ["uncontrollable_minor_haemorrhage", "Uncontrollable minor haemorrhage", 3],
    ["new_neurological_deficit_more_than_24_hours_old", "New neurological deficit more than 24 hours old", 3],
  ].map(([id, label, priority]) => ({ id, label, priority }));
  response.catalog = { ...response.catalog, flowcharts: { chest_pain: {
    ...chart, rules: [chart.rules[0], ...rules],
  } } };
  const observations = {
    uncontrollable_minor_haemorrhage: { state: "assessed", value: false },
    new_neurological_deficit_more_than_24_hours_old: { state: "assessed", value: false },
  };
  response.checklist = { flowchart_id: "chest_pain", flowchart_confirmed: true, observations };
  api.mtsChecklist.mockResolvedValue(response);
  api.saveMtsChecklist.mockImplementation(async (_, body) => ({ status: "saved", revision: "saved", checklist: body }));
  render(<MTSChecklist c={patient} permissions={["can_record_mts_checklist"]} />);

  await screen.findByRole("button", { name: "Uncontrollable major haemorrhage · Not assessed", pressed: true });
  const first = screen.getByRole("group", { name: "Airway compromise" });
  expect([...first.parentElement.children].map(element => element.querySelector("legend").textContent)).toEqual([
    "Airway compromise", "Exsanguinating haemorrhage", "Shock",
    "Uncontrollable major haemorrhage", "Uncontrollable minor haemorrhage",
    "New neurological deficit less than 24 hours old", "New neurological deficit more than 24 hours old",
  ]);
  expect(screen.getByRole("button", { name: "Uncontrollable major haemorrhage · Not assessed", pressed: true })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Uncontrollable minor haemorrhage · Absent", pressed: true })).toBeTruthy();
  expect(screen.getByRole("button", { name: "New neurological deficit less than 24 hours old · Not assessed", pressed: true })).toBeTruthy();
  expect(screen.getByRole("button", { name: "New neurological deficit more than 24 hours old · Absent", pressed: true })).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Deformity, not marked|Uncontrolled bleeding · Both|Neurological deficit onset · Both/ })).toBeNull();
  expect(screen.queryByText("Review recorded answers")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Uncontrollable minor haemorrhage · Absent", pressed: true }));
  expect(api.saveMtsChecklist).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: "New neurological deficit less than 24 hours old · Present" }));
  await waitFor(() => expect(api.saveMtsChecklist).toHaveBeenCalledOnce());
  expect(api.saveMtsChecklist.mock.calls[0][1].observations).toEqual({
    ...observations, new_neurological_deficit_less_than_24_hours_old: { state: "assessed", value: true, note: "" },
  });
});

it("uses a single deformity grade and keeps the lower discriminator unset for gross deformity", async () => {
  const response = checklistResponse("a");
  const chart = response.catalog.flowcharts.chest_pain;
  response.catalog = { ...response.catalog, flowcharts: { chest_pain: {
    ...chart, rules: [...chart.rules, { id: "gross_deformity", label: "Gross deformity" },
      { id: "bleeding_disorder", label: "Bleeding disorder" },
      { id: "deformity", label: "Deformity" }, { id: "swelling", label: "Swelling" }],
  } } };
  const present = { state: "assessed", value: true };
  response.checklist = { flowchart_id: "chest_pain", flowchart_confirmed: true,
    observations: { gross_deformity: present, deformity: present }, notes: "" };
  api.mtsChecklist.mockResolvedValue(response);
  api.saveMtsChecklist.mockImplementation(async (_, body) => ({ status: "saved", revision: "saved", checklist: body }));
  render(<MTSChecklist c={patient} permissions={["can_record_mts_checklist"]} />);
  const group = await screen.findByRole("group", { name: "Deformity", exact: true });
  expect(group.nextElementSibling).toBe(screen.getByRole("group", { name: "Swelling" }));
  expect(within(group).getAllByRole("button").map(button => button.textContent)).toEqual([
    "Gross deformity", "Deformity", "No deformity", "Not assessed", "Repeat pending", "Unavailable",
  ]);
  expect(within(group).getAllByRole("button", { pressed: true }).map(button => button.textContent)).toEqual(["Gross deformity"]);
  expect(api.saveMtsChecklist).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Deformity · Deformity" }));
  fireEvent.click(screen.getByText("Save"));
  await waitFor(() => expect(api.saveMtsChecklist).toHaveBeenCalledTimes(1));
  expect(api.saveMtsChecklist.mock.calls[0][1].observations).toMatchObject({
    gross_deformity: { state: "assessed", value: false }, deformity: present,
  });
  fireEvent.click(screen.getByRole("button", { name: "Deformity · Gross deformity" }));
  fireEvent.click(screen.getByText("Save"));
  await waitFor(() => expect(api.saveMtsChecklist).toHaveBeenCalledTimes(2));
  expect(api.saveMtsChecklist.mock.calls[1][1].observations).toMatchObject({
    gross_deformity: present, deformity: { state: "not_assessed", value: null },
  });
  expect(within(group).getAllByRole("button", { pressed: true }).map(button => button.textContent)).toEqual(["Gross deformity"]);
});

it("groups compatible skin warmth without changing the temperature reading", async () => {
  const response = checklistResponse("a");
  const chart = response.catalog.flowcharts.chest_pain;
  const additional = [
    ["very_hot", "Very hot"], ["hot", "Hot"], ["warm", "Warm"],
    ["exsanguinating_haemorrhage", "Exsanguinating haemorrhage"],
  ].map(([id, label]) => ({ id, label }));
  response.catalog = { ...response.catalog, flowcharts: { chest_pain: {
    ...chart, rules: [...chart.rules, ...additional],
  } } };
  const previous = { state: "not_applicable", value: null, note: "Earlier chart entry" };
  const temperature = { state: "assessed", value: 41, note: "" };
  response.checklist = { flowchart_id: "chest_pain", flowchart_confirmed: true,
    observations: { cardiac_pain: previous, temperature }, notes: "" };
  api.mtsChecklist.mockResolvedValue(response);
  api.saveMtsChecklist.mockImplementation(async (_, body) => ({ revision: "saved", checklist: body }));
  render(<MTSChecklist c={patient} permissions={["can_record_mts_checklist"]} />);
  fireEvent.click(await screen.findByRole("button", { name: "Skin temperature · Hot" }));
  fireEvent.click(screen.getByRole("button", { name: "Skin temperature · Very hot" }));
  expect(screen.getByRole("button", { name: "Skin temperature · Hot" }).getAttribute("aria-pressed")).toBe("false");
  expect(screen.getByRole("button", { name: "Exsanguinating haemorrhage · Not assessed" }).getAttribute("aria-pressed")).toBe("true");
  expect(screen.queryByRole("button", { name: /not applicable|individual finding|very hot · present/i })).toBeNull();
  expect(screen.getByText("Previously marked out of scope · Earlier chart entry")).toBeTruthy();
  fireEvent.click(screen.getByText("Save"));
  await waitFor(() => expect(api.saveMtsChecklist).toHaveBeenCalledOnce());
  const observations = api.saveMtsChecklist.mock.calls[0][1].observations;
  for (const { id } of additional.filter(rule => rule.id !== "exsanguinating_haemorrhage")) {
    expect(observations[id]).toMatchObject({ state: "assessed", value: true });
  }
  expect(observations.exsanguinating_haemorrhage).toBeUndefined();
  expect(observations.cardiac_pain).toEqual(previous);
  expect(observations.temperature).toEqual(temperature);
});

it("preserves legacy blood and persistence on save and retains blood when changing to a chart without a vomiting rule", async () => {
  const response = groupedChecklist();
  const present = { state: "assessed", value: true };
  const observations = { vomiting: present, persistent_vomiting: present, vomiting_blood: present,
    history_of_acutely_vomiting_blood: present };
  response.checklist = { flowchart_id: "chest_pain", flowchart_confirmed: true,
    observations, notes: "", selection_reason: "", vomiting_pattern: null };
  api.mtsChecklist.mockResolvedValue(response);
  api.saveMtsChecklist.mockImplementation(async (_, body) => ({ revision: "saved", checklist: body }));
  render(<MTSChecklist c={patient} permissions={["can_record_mts_checklist"]} />);
  expect(await screen.findByRole("button", { name: "Vomiting blood · Present", pressed: true })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Persistent vomiting · Present", pressed: true })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Vomiting · Present", pressed: true })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Vomiting · Vomiting with blood" })).toBeNull();
  expect(screen.queryByText(/not covered by this flowchart/)).toBeNull();
  fireEvent.click(screen.getByText("Save"));
  await waitFor(() => expect(api.saveMtsChecklist).toHaveBeenCalledOnce());
  expect(api.saveMtsChecklist.mock.calls[0][1].observations).toEqual(observations);
  expect(api.saveMtsChecklist.mock.calls[0][1].vomiting_pattern).toBeNull();
  fireEvent.change(screen.getByLabelText("MTS flowchart"), { target: { value: "major_trauma" } });
  expect(screen.getByText(/vomiting with blood is not covered by this flowchart/i)).toBeTruthy();
  fireEvent.click(screen.getByLabelText("Confirm selected flowchart for this presentation"));
  fireEvent.change(screen.getByLabelText("Flowchart selection reason"), { target: { value: "Recorded clinical reason" } });
  fireEvent.click(screen.getByText("Save"));
  await waitFor(() => expect(api.saveMtsChecklist).toHaveBeenCalledTimes(2));
  expect(api.saveMtsChecklist.mock.calls[1][1]).toMatchObject({ vomiting_pattern: "blood", flowchart_id: "major_trauma" });
  expect(api.saveMtsChecklist.mock.calls[1][1].observations).toEqual({});
});

it("offers blood as a recorded answer on a vomiting chart whose rules do not classify it", async () => {
  const response = groupedChecklist();
  const chart = response.catalog.flowcharts.chest_pain;
  response.catalog.flowcharts.chest_pain = { ...chart, rules: chart.rules.filter(rule => !rule.id.includes("blood")) };
  api.mtsChecklist.mockResolvedValue(response);
  api.saveMtsChecklist.mockImplementation(async (_, body) => ({ revision: "saved", checklist: body }));
  render(<MTSChecklist c={patient} permissions={["can_record_mts_checklist"]} />);
  fireEvent.click(await screen.findByRole("button", { name: "Vomiting · Vomiting with blood" }));
  expect(screen.getByText(/vomiting with blood is not covered by this flowchart/i)).toBeTruthy();
  expect(screen.queryByText(/previous episode of vomiting blood/i)).toBeNull();
  fireEvent.click(screen.getByLabelText("Confirm selected flowchart for this presentation"));
  fireEvent.click(screen.getByText("Save"));
  await waitFor(() => expect(api.saveMtsChecklist).toHaveBeenCalledOnce());
  expect(api.saveMtsChecklist.mock.calls[0][1].vomiting_pattern).toBe("blood");
  expect(api.saveMtsChecklist.mock.calls[0][1].observations.vomiting_blood).toBeUndefined();
});

it("displays recorded flowchart findings without technical metadata or empty observations", () => {
  render(<MTSTrace trace={{
    selected_flowchart: { label: "Chest pain" }, source: { title: "Emergency Triage" },
    catalog_sha256: "hidden-digest", determining_discriminator: "positive", executed_rules: [
      { id: "positive", label: "Very low SpO₂", outcome: "matched", measurement_criterion: { fields: ["o2sat", "on_supplemental_oxygen"] } },
      { id: "unknown", label: "Moderate pain", outcome: "unknown" },
      { id: "repeat", label: "Vomiting", outcome: "unknown", observation: { state: "repeat_pending" } },
    ], observations: { o2sat: { state: "assessed", value: 91 }, on_supplemental_oxygen: { state: "assessed", value: true } },
  }} />);
  fireEvent.click(screen.getByText("Recorded findings · Chest pain"));
  expect(screen.getByText("Very low SpO₂")).toBeTruthy();
  expect(screen.getByText("SpO₂ 91 % · On supplemental oxygen")).toBeTruthy();
  expect(screen.getByText(/Determining finding/)).toBeTruthy();
  expect(screen.getByText(/Repeat pending/)).toBeTruthy();
  expect(screen.queryByText("Moderate pain")).toBeNull();
  expect(screen.queryByText(/Emergency Triage|hidden-digest|SHA-256/)).toBeNull();
});

it("reports missing reference labels as unevaluated for every complaint group", async () => {
  api.mtsEvaluation.mockResolvedValue(emptyEvaluation);
  render(<MTSEvaluation />);
  expect(await screen.findByText("Chest pain")).toBeTruthy();
  expect(screen.getByText("Abdominal pain")).toBeTruthy();
  expect(screen.getByText("Trauma")).toBeTruthy();
  expect(screen.getByText("Respiratory symptoms")).toBeTruthy();
  expect(screen.getAllByText("Not evaluated").length).toBeGreaterThan(10);
  expect(screen.queryByText("100.0%")).toBeNull();
  fireEvent.change(screen.getByLabelText("Recommendation being compared"), { target: { value: "mts_category" } });
  expect(screen.getAllByText("0 / 0").length).toBe(4);
});

it("does not present a failed metric request as a zero error rate", async () => {
  api.mtsEvaluation.mockRejectedValue(new Error("Reference storage unavailable"));
  render(<MTSEvaluation />);
  expect(await screen.findByText("Reference storage unavailable")).toBeTruthy();
  expect(screen.queryByText("0.0%")).toBeNull();
});
