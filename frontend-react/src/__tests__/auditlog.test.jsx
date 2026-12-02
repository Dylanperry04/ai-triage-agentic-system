import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

vi.mock("../api.js", () => ({
  api: {
    auditDashboard: vi.fn(() => Promise.resolve({
      count: 1, matched: 3, total_unfiltered: 3,
      entries: [{
        timestamp_utc: "2026-09-01T10:00:00Z", case_uid: "uhl~case-a",
        display_identifier: "UHL Case 1", record_kind: "workflow_rerun",
        action_type: "followup_reassessment", decision_type: "ESCALATION",
      }],
    })),
    auditEvents: vi.fn(() => Promise.resolve({ events: [] })),
    toolCalls: vi.fn(() => Promise.resolve({
      tool_calls: [{ record_id: "event1", timestamp_utc: "2026-09-01T10:00:00Z",
        tool: "catboost.inference", status: "succeeded", operation: "triage_assessment", duration_ms: 87,
        versions: { catboost: "1.2.5" }, workflow_run_id: "run-1" }],
      notification_audit_status: "available", receipt_write_failures_since_start: 0,
    })),
    downloadToolCalls: vi.fn(() => Promise.resolve({ blob: new Blob(), filename: "tool_calls.jsonl" })),
    downloadAuditJourney: vi.fn(() => Promise.resolve({
      blob: new Blob(["complete"]), filename: "audit-complete-patient-journeys.csv",
    })),
  },
  saveDownload: vi.fn(),
}));

import { api, saveDownload } from "../api.js";
import AuditLog from "../views/AuditLog.jsx";

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("operational tool audit", () => {
  it("shows outcomes and runtime versions and downloads the separate JSONL", async () => {
    render(<AuditLog />);
    fireEvent.click(screen.getByRole("button", { name: "Tool calls" }));
    expect(await screen.findByText("CatBoost inference")).toBeTruthy();
    expect(screen.getByText("succeeded")).toBeTruthy();
    expect(screen.getByText("87 ms")).toBeTruthy();
    fireEvent.click(screen.getByText("Versions and references"));
    expect(screen.getByText("1.2.5")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Download JSONL" }));
    await waitFor(() => expect(saveDownload).toHaveBeenCalledWith(expect.objectContaining({ filename: "tool_calls.jsonl" })));
  });

  it("warns when notification receipts could not be read", async () => {
    api.toolCalls.mockResolvedValueOnce({ tool_calls: [], notification_audit_status: "unavailable" });
    render(<AuditLog />);
    fireEvent.click(screen.getByRole("button", { name: "Tool calls" }));
    expect(await screen.findByText(/some tool-call records are unavailable/i)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Download JSONL" }).disabled).toBe(true);
  });
});

describe("complete audit journey export", () => {
  it("opens one patient's full history in chronological order", async () => {
    api.auditDashboard.mockResolvedValueOnce({
      count: 1, matched: 1,
      entries: [{ case_uid: "uhl~case-a", display_identifier: "UHL Case 1", timestamp_utc: "2026-09-01T10:03:42Z" }],
    }).mockResolvedValueOnce({
      count: 2, matched: 2,
      entries: [
        { case_uid: "uhl~case-a", action_type: "confirmed", timestamp_utc: "2026-09-01T10:03:42Z" },
        { case_uid: "uhl~case-a", action_type: "case_registered", timestamp_utc: "2026-09-01T10:01:13Z" },
      ],
    });
    render(<AuditLog />);
    fireEvent.click(await screen.findByRole("button", { name: /view patient journey for/i }));
    await screen.findByText("case registered");
    expect(api.auditDashboard).toHaveBeenLastCalledWith({ case_uid: "uhl~case-a", limit: 5000 });
    const times = screen.getAllByText(/2026-09-01 .* UTC/).map((row) => row.textContent);
    expect(times).toEqual(["2026-09-01 10:01:13 UTC", "2026-09-01 10:03:42 UTC"]);
    expect(screen.getByText(/earliest first/)).toBeTruthy();
  });

  it("downloads the server-generated unpaged journey with active filters", async () => {
    const originalCreate = URL.createObjectURL;
    const originalRevoke = URL.revokeObjectURL;
    const anchorClick = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    URL.createObjectURL = vi.fn(() => "blob:audit");
    URL.revokeObjectURL = vi.fn();
    try {
      render(<AuditLog />);
      const button = await screen.findByText("Download complete journey CSV (3)");
      expect(screen.getByText(/explicit previous\/new\/delta observations/i)).toBeTruthy();
      fireEvent.click(button);
      await waitFor(() => expect(api.downloadAuditJourney).toHaveBeenCalledTimes(1));
      const filters = api.downloadAuditJourney.mock.calls[0][0];
      expect(filters.start_utc).toMatch(/^\d{4}-\d{2}-\d{2}T/);
      expect(filters.limit).toBeUndefined();
    } finally {
      URL.createObjectURL = originalCreate;
      URL.revokeObjectURL = originalRevoke;
      anchorClick.mockRestore();
    }
  });
});
