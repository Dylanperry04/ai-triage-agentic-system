import React from "react";
import { it, expect, vi, afterEach } from "vitest";
import { render, screen, cleanup, within } from "@testing-library/react";
import ModelPerformance from "../views/ModelPerformance.jsx";
import { api } from "../api.js";
import { emptyEvaluation } from "./mts-fixtures.js";

vi.mock("../api.js", () => ({ api: { modelPerformance: vi.fn(), mtsEvaluation: vi.fn() } }));
vi.mock("recharts", async (original) => ({ ...await original(), ResponsiveContainer: () => null }));
afterEach(cleanup);

it("identifies metric scope and never invents zero patient overlap", async () => {
  api.mtsEvaluation.mockResolvedValue(emptyEvaluation);
  api.modelPerformance.mockResolvedValue({ artefacts: {
    model_card: { model_name: "UHL model", headline_metrics: {} },
    metric_scope_note: "The current deployment policy was not evaluated by these metrics.",
    model_comparison: { patient_overlap_train_test: null },
    confusion_matrix: { labels: [1, 2], confusion_matrix: [[5, 1], [2, 8]] },
  } });
  render(<ModelPerformance />);
  expect(await screen.findByRole("note")).toHaveProperty("textContent", "The current deployment policy was not evaluated by these metrics.");
  expect(screen.queryByText("0 patient overlap train/test")).toBeNull();
  expect(screen.getByText(/above the diagonal is under-triage/i)).toBeTruthy();
  expect(screen.queryByRole("table", { name: /undertriage and overtriage by age/i })).toBeNull();
});

it("shows the safeguard-adjusted age rates and the adult denominator", async () => {
  api.mtsEvaluation.mockResolvedValue(emptyEvaluation);
  api.modelPerformance.mockResolvedValue({ artefacts: {
    model_card: { model_name: "UHL model" },
    serving_policy_replay: {
      evaluated_rows: 150,
      by_presenting_complaint: { all: { ml_category: {}, ml_safety_category: {} } },
      by_age: {
        output: "ml_safety_category",
        under_16_excluded: 25,
        overall: { evaluated_cases: 125, undertriage_rate: 0.368, overtriage_rate: 0.168 },
        bands: [
          { age_band: "16–39", evaluated_cases: 100, undertriage_rate: 0.4, overtriage_rate: 0.15 },
          { age_band: "40–64", evaluated_cases: 20, undertriage_rate: 0.3, overtriage_rate: 0.2 },
          { age_band: "65–74", evaluated_cases: 0, undertriage_rate: null, overtriage_rate: null },
          { age_band: "75+", evaluated_cases: 5, undertriage_rate: 0, overtriage_rate: 0.4 },
        ],
      },
    },
  } });
  render(<ModelPerformance />);

  const section = await screen.findByRole("region", { name: "Undertriage and overtriage by age" });
  const table = within(section).getByRole("table");
  expect(within(table).getAllByRole("columnheader").map((cell) => cell.textContent))
    .toEqual(["Age group", "Cases evaluated", "Undertriage", "Overtriage"]);
  expect(within(table).getAllByRole("rowheader").map((cell) => cell.textContent))
    .toEqual(["16–39", "40–64", "65–74", "75+", "Overall (16+)"]);
  const cells = (age) => within(within(table).getByRole("rowheader", { name: age }).closest("tr"))
    .getAllByRole("cell").map((cell) => cell.textContent);
  expect(cells("16–39")).toEqual(["100", "40.0%", "15.0%"]);
  expect(cells("65–74")).toEqual(["0", "—", "—"]);
  expect(cells("75+")).toEqual(["5", "0.0%", "40.0%"]);
  expect(cells("Overall (16+)")).toEqual(["125", "36.8%", "16.8%"]);
  expect(within(section).getByText(/held-out replay · generated observations · estimated reference labels · ML \+ vital safeguard/i)).toBeTruthy();
  expect(within(section).getByText(/25 cases under 16 are excluded from this table\./i)).toBeTruthy();
});
