import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import MTSChecklist from "../MTSChecklist.jsx";
import VitalReading, { formatReading, readingSafety } from "../VitalReading.jsx";
import { api } from "../api.js";
import { checklistResponse } from "./mts-fixtures.js";

vi.mock("../api.js", () => ({ api: { mtsChecklist: vi.fn(), saveMtsChecklist: vi.fn() } }));
beforeEach(() => { vi.resetAllMocks(); api.mtsChecklist.mockResolvedValue(checklistResponse("a")); });
afterEach(cleanup);

// Test fixtures describe server results. The UI must not infer clinical cutoffs.
const check = (overrides = {}) => ({ field: "heartrate", observed_value: 140, unit: "bpm",
  status: "matched", priority: 2, label: "High heart rate", ...overrides });
const evidence = (...evaluated) => ({ status: "EVALUATED", evaluated });

describe("saved vital safety evidence", () => {
  it("uses the most urgent matching server result and gives an explicit status", () => {
    const safety = readingSafety("heartrate", 160, "bpm", evidence(
      check({ observed_value: 160 }), check({ observed_value: 160, priority: 1, label: "Very high heart rate" }),
    ));
    expect(safety).toEqual({ tone: "immediate", label: "Safety alert · Acuity 1", details: "Very high heart rate" });
    render(<VitalReading label="Heart rate" value={160} unit="bpm" safety={safety} />);
    expect(screen.getByText("160").style.fontSize).toBe("32px");
    expect(screen.getByText("Safety alert · Acuity 1")).toBeTruthy();
  });

  it("does not call an unflagged reading normal", () => {
    expect(readingSafety("heartrate", 140, "bpm", evidence(check({ status: "not_matched" }))))
      .toEqual({ tone: "checked", label: "No alert from safety checks" });
  });

  it.each([
    ["missing evidence", null],
    ["old value", evidence(check({ observed_value: 139 }))],
    ["different unit", evidence(check({ unit: "/min" }))],
    ["incomplete evaluation", evidence(check(), check({ status: "not_assessed", observed_value: null }))],
    ["unevaluated status", { status: "NOT_EVALUATED", evaluated: [check()] }],
    ["another vital", evidence(check({ field: "sbp" }))],
  ])("keeps %s neutral", (_, saved) => {
    expect(readingSafety("heartrate", 140, "bpm", saved).tone).toBe("neutral");
  });

  it("rejects even a tiny changed value instead of carrying a threshold result across a boundary", () => {
    expect(readingSafety("heartrate", 140, "bpm", evidence(check({ observed_value: 140 + 1e-11 }))).tone).toBe("neutral");
  });

  it("does not treat missing or untested observations as a negative check", () => {
    expect(readingSafety("heartrate", null, "bpm", evidence(check())).tone).toBe("neutral");
    expect(readingSafety("pain", 10, "/10", evidence(check())).tone).toBe("neutral");
    expect(readingSafety("heartrate", Infinity, "bpm", evidence(check())).tone).toBe("neutral");
  });

  it("compares Celsius evidence using the explicit unit and preserves threshold precision", () => {
    expect(readingSafety("temperature", 37, "°C", evidence(check({ field: "temperature", observed_value: 37, unit: "C", status: "not_matched" }))).tone).toBe("checked");
    const saved = evidence(check({ field: "o2sat", operator: "<", threshold: 85 }));
    expect(formatReading(84.999, "o2sat", saved)).toBe("84.999");
    expect(formatReading(36.833333333333336, "temperature", saved)).toBe("36.83");
  });
});

describe("checklist reading cards", () => {
  const patient = { case_uid: "a", triage: { heartrate: 140, pain: 0 } };
  const assessment = { case_uid: "a", discriminator_evidence: evidence(check()) };

  it("shows source readings and safety status, then removes the saved highlight while editing", async () => {
    render(<MTSChecklist c={patient} assessment={assessment} permissions={["can_record_mts_checklist"]} />);
    const heart = within(await screen.findByRole("group", { name: "Heart rate reading" }));
    expect(heart.getByText("140")).toBeTruthy();
    expect(heart.getByText("Source recorded reading")).toBeTruthy();
    expect(heart.getByText("Safety alert · Acuity 2")).toBeTruthy();
    fireEvent.click(screen.getByLabelText("Heart rate · Record reading"));
    fireEvent.change(screen.getByLabelText("Heart rate measurement"), { target: { value: "90" } });
    expect(heart.getByText("90")).toBeTruthy();
    expect(heart.getByText("Draft reading · not saved")).toBeTruthy();
    expect(heart.getByText("Safety check unavailable")).toBeTruthy();
    expect(heart.queryByText("Safety alert · Acuity 2")).toBeNull();
  });

  it("does not reuse another case's safety assessment", async () => {
    render(<MTSChecklist c={patient} assessment={{ ...assessment, case_uid: "different-case" }} />);
    const heart = within(await screen.findByRole("group", { name: "Heart rate reading" }));
    expect(heart.getByText("Safety check unavailable")).toBeTruthy();
    expect(heart.queryByText("Safety alert · Acuity 2")).toBeNull();
  });

  it("shows zero pain as a reading and missing observations as unknown", async () => {
    render(<MTSChecklist c={patient} assessment={assessment} />);
    const pain = within(await screen.findByRole("group", { name: "Pain score reading" }));
    expect(pain.getByText("0")).toBeTruthy();
    expect(pain.queryByText("No alert from safety checks")).toBeNull();
    const oxygen = within(screen.getByRole("group", { name: "Oxygen saturation reading" }));
    expect(oxygen.getByText("—")).toBeTruthy();
    expect(oxygen.getByText("Not assessed")).toBeTruthy();
  });
});
