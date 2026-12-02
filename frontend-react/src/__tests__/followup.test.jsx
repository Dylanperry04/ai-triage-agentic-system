import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { api } from "../api.js";
import { ReassessModal } from "../views/Triage.jsx";

vi.mock("../api.js", () => ({
  api: { followupCase: vi.fn(), intakeOptions: vi.fn() },
  decisions: {},
}));

it("sends a repeat temperature in Celsius without rounding it before assessment", async () => {
  api.intakeOptions.mockResolvedValue({ complaint_categories: [] });
  api.followupCase.mockResolvedValue({
    ai_advisory_visible: false,
    changed_vitals: [{ field: "temperature", previous: 98.6, new: 98.618, unit: "F" }],
  });
  render(<ReassessModal c={{ case_uid: "new", triage: {} }}
    onClose={() => {}} onDone={() => {}} toast={() => {}} />);

  const save = screen.getByRole("button", { name: "Save & reassess" });
  const pain = screen.getByRole("textbox", { name: "Pain (/10)" });
  fireEvent.change(pain, { target: { value: "  " } });
  expect(save.disabled).toBe(true);
  fireEvent.change(screen.getByRole("textbox", { name: "Temperature (°C)" }), {
    target: { value: "37,01" },
  });
  fireEvent.click(save);

  expect(await screen.findByText("Temperature: 37 → 37.01 °C")).toBeTruthy();
  expect(api.followupCase).toHaveBeenCalledExactlyOnceWith("new", {
    updated_vitals: { temperature: 37.01 },
    updated_temperature_unit: "C",
    expected_observations_at: null,
  });
});
