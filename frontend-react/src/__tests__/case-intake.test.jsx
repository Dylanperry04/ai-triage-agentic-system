import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import CaseIntake from "../CaseIntake.jsx";
import { api } from "../api.js";

vi.mock("../api.js", () => ({
  api: { intakeOptions: vi.fn(), createCase: vi.fn() },
}));

describe("case entry", () => {
  beforeEach(() => {
    api.intakeOptions.mockReset().mockResolvedValue({
      can_register: true, complaint_categories: ["CHEST PAIN", "ABDOMINAL PAIN"],
    });
    api.createCase.mockReset();
  });

  it("uses the trained complaint category while preserving clinical wording and numeric units", async () => {
    const saved = { case_uid: "new-case", record_origin: "staff_entered" };
    api.createCase.mockResolvedValue(saved);
    const onCreated = vi.fn();
    render(<CaseIntake onClose={vi.fn()} onCreated={onCreated} />);
    await screen.findByRole("option", { name: "CHEST PAIN" });
    fireEvent.change(screen.getByLabelText("Presenting complaint"), { target: { value: "Tight chest when walking" } });
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "CHEST PAIN" } });
    fireEvent.change(screen.getByLabelText("Age (years)"), { target: { value: "46" } });
    fireEvent.change(screen.getByLabelText("Temperature (°C)"), { target: { value: "36.8" } });
    fireEvent.change(screen.getByLabelText("Pain score (/10)"), { target: { value: "0" } });
    fireEvent.click(screen.getByRole("button", { name: "Create case" }));
    await waitFor(() => expect(onCreated).toHaveBeenCalledWith(saved));
    expect(api.createCase).toHaveBeenCalledWith({
      submission_id: expect.any(String), chiefcomplaint: "Tight chest when walking",
      model_complaint_category: "CHEST PAIN", age: 46, temperature: 36.8, pain: 0,
    });
  });

  it("clears the previous category on a changed complaint and keeps a stable retry ID", async () => {
    api.createCase.mockRejectedValueOnce(new Error("Service interrupted"))
      .mockResolvedValueOnce({ case_uid: "new-case" });
    const onCreated = vi.fn();
    render(<CaseIntake onClose={vi.fn()} onCreated={onCreated} />);
    await screen.findByRole("option", { name: "CHEST PAIN" });
    const complaint = screen.getByLabelText("Presenting complaint");
    const category = screen.getByRole("combobox");
    fireEvent.change(complaint, { target: { value: "Chest pain" } });
    fireEvent.change(category, { target: { value: "CHEST PAIN" } });
    fireEvent.change(complaint, { target: { value: "Unknown presentation" } });
    expect(category.value).toBe("");
    fireEvent.change(screen.getByLabelText("Age (years)"), { target: { value: "46" } });
    fireEvent.click(screen.getByRole("button", { name: "Create case" }));
    await screen.findByText("Service interrupted");
    fireEvent.click(screen.getByRole("button", { name: "Create case" }));
    await waitFor(() => expect(onCreated).toHaveBeenCalled());
    const [first, retry] = api.createCase.mock.calls;
    expect(first[0]).toEqual(retry[0]);
    expect(retry[0]).not.toHaveProperty("model_complaint_category");
  });

  it("uses one explicit sex choice and submits N/A when selected", async () => {
    api.createCase.mockResolvedValue({ case_uid: "new-case" });
    render(<CaseIntake onClose={vi.fn()} onCreated={vi.fn()} />);
    const choices = within(screen.getByRole("group", { name: "Gender" }));
    const male = choices.getByRole("button", { name: "Male" });
    const female = choices.getByRole("button", { name: "Female" });
    const unavailable = choices.getByRole("button", { name: "N/A" });
    expect(choices.queryByRole("button", { pressed: true })).toBeNull();
    fireEvent.click(male);
    expect(choices.getAllByRole("button", { pressed: true })).toEqual([male]);
    fireEvent.click(female);
    expect(choices.getAllByRole("button", { pressed: true })).toEqual([female]);
    fireEvent.click(unavailable);
    expect(choices.getAllByRole("button", { pressed: true })).toEqual([unavailable]);
    fireEvent.change(screen.getByLabelText("Presenting complaint"), { target: { value: "Chest pain" } });
    fireEvent.change(screen.getByLabelText("Age (years)"), { target: { value: "46" } });
    fireEvent.click(screen.getByRole("button", { name: "Create case" }));
    await waitFor(() => expect(api.createCase).toHaveBeenCalledWith(expect.objectContaining({ gender: "N/A" })));
  });

  it("uses the time of registration by default and supports an explicit date and time", async () => {
    api.createCase.mockResolvedValue({ case_uid: "new-case" });
    render(<CaseIntake onClose={vi.fn()} onCreated={vi.fn()} />);
    const now = screen.getByRole("button", { name: "Now" });
    const other = screen.getByRole("button", { name: "Enter date and time" });
    expect(now.getAttribute("aria-pressed")).toBe("true");
    expect(screen.queryByLabelText("Arrival time")).toBeNull();
    fireEvent.click(other);
    fireEvent.click(now);
    expect(screen.queryByLabelText("Arrival date")).toBeNull();
    fireEvent.click(other);
    fireEvent.change(screen.getByLabelText("Arrival date"), { target: { value: "2025-11-20" } });
    fireEvent.change(screen.getByLabelText("Arrival time"), { target: { value: "14:35" } });
    fireEvent.change(screen.getByLabelText("Presenting complaint"), { target: { value: "Chest pain" } });
    fireEvent.change(screen.getByLabelText("Age (years)"), { target: { value: "46" } });
    fireEvent.click(screen.getByRole("button", { name: "Create case" }));
    await waitFor(() => expect(api.createCase).toHaveBeenCalledWith(expect.objectContaining({
      arrival_time: new Date("2025-11-20T14:35").toISOString(),
    })));
  });

  it("blocks submission silently if registration becomes unavailable after opening", async () => {
    api.intakeOptions.mockResolvedValue({ can_register: false, complaint_categories: ["CHEST PAIN"] });
    render(<CaseIntake onClose={vi.fn()} onCreated={vi.fn()} />);
    await screen.findByRole("option", { name: "CHEST PAIN" });
    fireEvent.change(screen.getByLabelText("Presenting complaint"), { target: { value: "Chest pain" } });
    fireEvent.change(screen.getByLabelText("Age (years)"), { target: { value: "46" } });
    const create = screen.getByRole("button", { name: "Create case" });
    expect(create.disabled).toBe(true);
    fireEvent.submit(create.closest("form"));
    expect(api.createCase).not.toHaveBeenCalled();
    expect(screen.queryByText(/authorised Triage Nurse workspace/)).toBeNull();
  });
});
