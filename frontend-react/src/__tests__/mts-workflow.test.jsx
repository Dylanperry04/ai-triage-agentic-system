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
  expect(screen.getByText("Recorded: 37 °C")).toBeTruthy();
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

it("keeps high-priority findings first and records grouped answers without changing independent observations", async () => {
  const response = groupedChecklist();
  api.mtsChecklist.mockResolvedValue(response);
  api.saveMtsChecklist.mockImplementation(async (_, body) => ({ revision: "saved", checklist: body }));
  render(<MTSChecklist c={patient} permissions={["can_record_mts_checklist"]} />);
  const immediate = await screen.findByLabelText("Airway compromise · Present");
  const pain = screen.getByText("Pain severity", { selector: "legend" }).closest("fieldset");
  const vomiting = screen.getByRole("button", { name: "Vomiting · Vomiting with blood" }).closest("fieldset");
  const vomitingGroup = within(vomiting).getByRole("group", { name: "Vomiting", exact: true });
  expect(pain.closest("details")).toBeNull();
  expect(immediate.compareDocumentPosition(pain) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(screen.getAllByRole("combobox")).toEqual([screen.getByLabelText("MTS flowchart")]);
  expect(screen.queryByText(/Immediate findings|Very urgent findings|Standard findings/)).toBeNull();
  expect(within(vomitingGroup).getAllByRole("button").map(button => button.textContent)).toEqual([
    "No vomiting", "Vomiting, no blood", "Persistent vomiting, no blood", "Vomiting with blood", "Not assessed", "Repeat pending", "Unavailable",
  ]);
  fireEvent.click(within(vomitingGroup).getByRole("button", { name: "Vomiting · Persistent vomiting, no blood" }));
  fireEvent.click(within(vomitingGroup).getByRole("button", { name: "Vomiting · Vomiting with blood" }));
  expect(within(vomitingGroup).getAllByRole("button", { pressed: true }).map(button => button.textContent)).toEqual(["Vomiting with blood"]);
  fireEvent.click(within(pain).getByRole("button", { name: "Pain severity · Severe" }));
  fireEvent.click(within(pain).getByRole("button", { name: "Pain severity · Moderate" }));
  expect(within(pain).getByRole("button", { name: "Pain severity · Severe" }).getAttribute("aria-pressed")).toBe("false");
  expect(within(pain).getByRole("button", { name: "Pain severity · Moderate" }).getAttribute("aria-pressed")).toBe("true");
  fireEvent.click(screen.getByRole("button", { name: "Pleuritic pain · Present" }));
  fireEvent.click(screen.getByRole("button", { name: "Receiving supplemental oxygen · No" }));
  fireEvent.click(within(vomiting).getByRole("button", { name: "Previous episode of vomiting blood (last 24 hours) · Present" }));
  expect(within(vomiting).queryByText("Individual findings")).toBeNull();
  expect(screen.queryByText(/blood in vomit|definitions?|source p\.|source and implementation scope/i)).toBeNull();
  fireEvent.click(screen.getByLabelText("Confirm selected flowchart for this presentation"));
  fireEvent.click(screen.getByText("Save"));
  await waitFor(() => expect(api.saveMtsChecklist).toHaveBeenCalledOnce());
  const [, body] = api.saveMtsChecklist.mock.calls[0];
  for (const id of ["history_of_acutely_vomiting_blood", "moderate_pain", "pleuritic_pain"]) {
    expect(body.observations[id]).toMatchObject({ state: "assessed", value: true });
  }
  expect(body.observations.severe_pain).toMatchObject({ state: "assessed", value: false });
  expect(body.observations.recent_mild_pain).toMatchObject({ state: "assessed", value: false });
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

it("keeps legacy conflicting answers unchanged until a clinician records a replacement", async () => {
  const response = groupedChecklist();
  const old = { state: "assessed", value: true };
  const observations = { severe_pain: old, moderate_pain: old, recent_mild_pain: { state: "assessed", value: false },
    persistent_vomiting: old, vomiting_blood: { state: "unavailable", value: null } };
  response.checklist = { flowchart_id: "chest_pain", flowchart_confirmed: true, observations, notes: "" };
  api.mtsChecklist.mockResolvedValue(response);
  api.saveMtsChecklist.mockImplementation(async (_, body) => ({ revision: "saved", checklist: body }));
  render(<MTSChecklist c={patient} permissions={["can_record_mts_checklist"]} />);
  expect(await screen.findByRole("button", { name: /Pain severity · Severe pain: Present · Moderate pain: Present/, pressed: true })).toBeTruthy();
  expect(screen.getByRole("button", { name: /Vomiting · Vomiting blood: Unavailable · Persistent vomiting: Present/, pressed: true })).toBeTruthy();
  expect(screen.queryByText(/Review recorded (vomiting )?answers/)).toBeNull();
  expect(screen.getByRole("button", { name: "Vomiting · Persistent vomiting, no blood" }).getAttribute("aria-pressed")).toBe("false");
  expect(screen.getByRole("button", { name: "Pain severity · Severe" }).getAttribute("aria-pressed")).toBe("false");
  fireEvent.click(screen.getByText("Save"));
  await waitFor(() => expect(api.saveMtsChecklist).toHaveBeenCalledOnce());
  expect(api.saveMtsChecklist.mock.calls[0][1].observations).toEqual(observations);
  fireEvent.click(screen.getByRole("button", { name: "Pain severity · Unavailable" }));
  fireEvent.click(screen.getByText("Save"));
  await waitFor(() => expect(api.saveMtsChecklist).toHaveBeenCalledTimes(2));
  const next = api.saveMtsChecklist.mock.calls[1][1].observations;
  for (const id of ["severe_pain", "moderate_pain", "recent_mild_pain"]) {
    expect(next[id]).toMatchObject({ state: "unavailable", value: null });
  }
  expect(next.persistent_vomiting).toEqual(observations.persistent_vomiting);
});

it("shows saved partial answers as buttons under their clinical questions", async () => {
  const response = checklistResponse("a");
  const chart = response.catalog.flowcharts.chest_pain;
  const rules = [
    ["gross_deformity", "Gross deformity"], ["deformity", "Deformity"],
    ["uncontrollable_major_haemorrhage", "Uncontrollable major haemorrhage"],
    ["uncontrollable_minor_haemorrhage", "Uncontrollable minor haemorrhage"],
    ["new_neurological_deficit_less_than_24_hours_old", "New neurological deficit less than 24 hours old"],
    ["new_neurological_deficit_more_than_24_hours_old", "New neurological deficit more than 24 hours old"],
  ].map(([id, label]) => ({ id, label }));
  response.catalog = { ...response.catalog, flowcharts: { chest_pain: {
    ...chart, rules: [...chart.rules, ...rules],
  } } };
  const observations = {
    deformity: { state: "assessed", value: true },
    uncontrollable_minor_haemorrhage: { state: "assessed", value: false },
    new_neurological_deficit_more_than_24_hours_old: { state: "assessed", value: false },
  };
  response.checklist = { flowchart_id: "chest_pain", flowchart_confirmed: true, observations };
  api.mtsChecklist.mockResolvedValue(response);
  api.saveMtsChecklist.mockImplementation(async (_, body) => ({ status: "saved", revision: "saved", checklist: body }));
  render(<MTSChecklist c={patient} permissions={["can_record_mts_checklist"]} />);

  const recorded = await screen.findByRole("button", {
    name: "Deformity · Marked deformity: Not assessed · Deformity: Present", pressed: true,
  });
  const deformity = recorded.closest('[role="group"]');
  expect(within(deformity).getByRole("button", { name: "Deformity · Deformity, not marked", pressed: false })).toBeTruthy();
  expect(screen.getByRole("button", {
    name: "Uncontrolled bleeding · Major bleeding: Not assessed · Minor bleeding: Absent", pressed: true,
  })).toBeTruthy();
  expect(screen.getByRole("button", {
    name: "Neurological deficit onset · Within 24 hours: Not assessed · Older than 24 hours: Absent", pressed: true,
  })).toBeTruthy();
  expect(screen.queryByText("Review recorded answers")).toBeNull();
  fireEvent.click(recorded);
  expect(api.saveMtsChecklist).not.toHaveBeenCalled();

  fireEvent.click(within(deformity).getByRole("button", { name: "Deformity · Marked deformity" }));
  await waitFor(() => expect(api.saveMtsChecklist).toHaveBeenCalledOnce());
  expect(api.saveMtsChecklist.mock.calls[0][1].observations).toMatchObject({
    ...observations, gross_deformity: { state: "assessed", value: true },
  });
  expect(api.saveMtsChecklist.mock.calls[0][1].observations.uncontrollable_major_haemorrhage).toBeUndefined();
  expect(api.saveMtsChecklist.mock.calls[0][1].observations.new_neurological_deficit_less_than_24_hours_old).toBeUndefined();
});

it("groups heat, deformity, uncontrolled bleeding and deficit timing without duplicate answer controls", async () => {
  const response = checklistResponse("a");
  const chart = response.catalog.flowcharts.chest_pain;
  const additional = [
    ["very_hot", "Very hot"], ["hot", "Hot"], ["warm", "Warm"],
    ["gross_deformity", "Gross deformity"], ["deformity", "Deformity"],
    ["exsanguinating_haemorrhage", "Exsanguinating haemorrhage"],
    ["uncontrollable_major_haemorrhage", "Uncontrollable major haemorrhage"],
    ["uncontrollable_minor_haemorrhage", "Uncontrollable minor haemorrhage"],
    ["new_neurological_deficit_less_than_24_hours_old", "New neurological deficit less than 24 hours old"],
    ["new_neurological_deficit_more_than_24_hours_old", "New neurological deficit more than 24 hours old"],
  ].map(([id, label]) => ({ id, label }));
  response.catalog = { ...response.catalog, flowcharts: { chest_pain: {
    ...chart, rules: [...chart.rules, ...additional],
  } } };
  const previous = { state: "not_applicable", value: null, note: "Earlier chart entry" };
  response.checklist = { flowchart_id: "chest_pain", flowchart_confirmed: true,
    observations: { cardiac_pain: previous }, notes: "" };
  api.mtsChecklist.mockResolvedValue(response);
  api.saveMtsChecklist.mockImplementation(async (_, body) => ({ revision: "saved", checklist: body }));
  render(<MTSChecklist c={patient} permissions={["can_record_mts_checklist"]} />);
  fireEvent.click(await screen.findByRole("button", { name: "Skin temperature · Hot" }));
  fireEvent.click(screen.getByRole("button", { name: "Skin temperature · Very hot" }));
  fireEvent.click(screen.getByRole("button", { name: "Deformity · Marked deformity" }));
  fireEvent.click(screen.getByRole("button", { name: "Uncontrolled bleeding · Both, at different sites" }));
  fireEvent.click(screen.getByRole("button", { name: "Neurological deficit onset · Both, for different deficits" }));
  expect(screen.getByRole("button", { name: "Skin temperature · Hot" }).getAttribute("aria-pressed")).toBe("false");
  expect(screen.getByRole("button", { name: "Exsanguinating haemorrhage · Not assessed" }).getAttribute("aria-pressed")).toBe("true");
  expect(screen.queryByRole("button", { name: /not applicable|individual finding|gross deformity · present|very hot · present/i })).toBeNull();
  expect(screen.getByText("Previously marked out of scope · Earlier chart entry")).toBeTruthy();
  fireEvent.click(screen.getByText("Save"));
  await waitFor(() => expect(api.saveMtsChecklist).toHaveBeenCalledOnce());
  const observations = api.saveMtsChecklist.mock.calls[0][1].observations;
  for (const { id } of additional.filter(rule => rule.id !== "exsanguinating_haemorrhage")) {
    expect(observations[id]).toMatchObject({ state: "assessed", value: true });
  }
  expect(observations.exsanguinating_haemorrhage).toBeUndefined();
  expect(observations.cardiac_pain).toEqual(previous);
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
  expect((await screen.findByRole("button", { name: "Vomiting · Vomiting with blood" })).getAttribute("aria-pressed")).toBe("true");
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
