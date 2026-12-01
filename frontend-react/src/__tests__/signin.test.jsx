import React from "react";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import SignIn from "../views/SignIn.jsx";

describe("SignIn", () => {
  it("uses a local workspace without unused credentials", () => {
    render(
      <SignIn
        session={{
          demo_role_switcher_available: true,
          demo_role_switcher_label: "Demo role selector - not real authentication",
          all_role_options: [{ role: "triage_nurse", label: "Triage Nurse" }],
        }}
        onSignIn={vi.fn()}
      />,
    );

    expect(screen.getByRole("button", { name: "Open workspace" })).toBeTruthy();
    expect(screen.queryByText(/demo role selector/i)).toBeNull();
    expect(document.querySelector("input[type=password]")).toBeNull();
    expect(document.querySelector("input[type=email]")).toBeNull();
  });

  it("offers the named nursing and consultant staff and omits the retired workspace roles", () => {
    const onSignIn = vi.fn();
    render(<SignIn session={{
      demo_role_switcher_available: true,
      all_role_options: [
        { role: "triage_nurse", label: "Triage Nurse" },
        { role: "ed_doctor", label: "ED Consultants" },
        { role: "ed_nurse", label: "ED Nurse" },
        { role: "researcher", label: "Researcher" },
      ],
    }} onSignIn={onSignIn} />);
    expect(screen.getByRole("option", { name: "Jennifer Khan" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "ED Nurse" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Researcher" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "ED Consultants" }));
    expect(screen.getByRole("option", { name: "Fergal Cummins" })).toBeTruthy();
    fireEvent.change(screen.getByRole("combobox", { name: "Staff member" }), { target: { value: "Damien Ryan" } });
    fireEvent.click(screen.getByRole("button", { name: "Open workspace" }));
    expect(onSignIn).toHaveBeenCalledWith("ed_doctor", "Damien Ryan");
  });

  it("places the clinical roles above ITD and Governance Auditor", () => {
    render(<SignIn session={{
      demo_role_switcher_available: true,
      all_role_options: [
        { role: "triage_nurse", label: "Triage Nurse" },
        { role: "ed_doctor", label: "ED Consultants" },
        { role: "governance_auditor", label: "Governance Auditor" },
        { role: "security_admin", label: "ITD" },
      ],
    }} onSignIn={vi.fn()} />);
    const roles = within(screen.getByRole("group", { name: "Account role" })).getAllByRole("button");
    expect(roles.map((role) => role.textContent)).toEqual([
      "Triage Nurse", "ED Consultants", "ITD", "Governance Auditor",
    ]);
    expect(roles[0].getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(roles[3]);
    expect(roles[0].getAttribute("aria-pressed")).toBe("false");
    expect(roles[3].getAttribute("aria-pressed")).toBe("true");
  });
});
