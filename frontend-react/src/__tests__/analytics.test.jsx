import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import Analytics from "../views/Analytics.jsx";
import { api } from "../api.js";

vi.mock("../api.js", () => ({ api: { auditDashboard: vi.fn() } }));
vi.mock("recharts", async (original) => ({ ...await original(), ResponsiveContainer: () => null }));

it("refreshes the saved reassessment counts on demand", async () => {
  const trend = (count) => ({
    aggregations: {
      patient_trends: [{ case_uid: "case-a", encounter_display_label: "Stay ENT-12", reassessment_count: count }],
    },
  });
  api.auditDashboard.mockResolvedValueOnce(trend(1)).mockResolvedValueOnce(trend(2)).mockResolvedValueOnce(trend(3));
  const { rerender } = render(<Analytics caseChangeRevision={0} />);
  expect(await screen.findByRole("option", { name: "ENT-12" })).toBeTruthy();
  expect(screen.getByText("1 reassessment")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Refresh analytics" }));
  await waitFor(() => expect(screen.getByText("2 reassessments")).toBeTruthy());
  expect(screen.queryByText("1 reassessment")).toBeNull();
  rerender(<Analytics caseChangeRevision={1} />);
  expect(await screen.findByText("3 reassessments")).toBeTruthy();
  expect(api.auditDashboard).toHaveBeenCalledTimes(3);
});

it("starts with every chart visible and independently toggles charts for the selected stay", async () => {
  api.auditDashboard.mockResolvedValueOnce({
    aggregations: {
      patient_trends: [
        { case_uid: "uhl~case-one", encounter_display_label: "Stay ENT-1", patient_display_name: "Hidden Name", reassessment_count: 1,
          vital_series: [{ field: "temperature", points: [{ sequence: 0, value: 98.6 }] }] },
        { case_uid: "uhl~case-two", patient_display_name: "Another Name", reassessment_count: 0,
          vital_series: [{ field: "heartrate", points: [{ sequence: 0, value: 79 }] }] },
      ],
    },
  });
  render(<Analytics />);
  const stay = await screen.findByRole("combobox", { name: "Stay ID" });
  expect(within(stay).getAllByRole("option").map((option) => option.textContent)).toEqual(["ENT-1", "CASE-TWO"]);
  expect(screen.getAllByRole("figure")).toHaveLength(8);
  expect(within(screen.getByRole("figure", { name: "Temperature" })).getByText("37 °C")).toBeTruthy();
  const heart = within(screen.getByRole("group", { name: "Trend charts" })).getByRole("button", { name: "Heart rate" });
  expect(heart.getAttribute("aria-pressed")).toBe("true");
  fireEvent.click(heart);
  expect(heart.getAttribute("aria-pressed")).toBe("false");
  expect(screen.queryByRole("figure", { name: "Heart rate" })).toBeNull();
  expect(screen.getAllByRole("figure")).toHaveLength(7);
  fireEvent.change(stay, { target: { value: "uhl~case-two" } });
  fireEvent.click(screen.getByRole("button", { name: "Show all" }));
  expect(screen.getAllByRole("figure")).toHaveLength(8);
  expect(within(screen.getByRole("figure", { name: "Heart rate" })).getByText("79 bpm")).toBeTruthy();
  expect(screen.queryByText(/Trends describe changes/)).toBeNull();
});
