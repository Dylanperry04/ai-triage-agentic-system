import React from "react";

const pendingLabels = {
  repeat_pending: "Repeat check pending",
  unavailable: "Observation unavailable",
  needs_clarification: "Conflicting observations",
  not_recorded: "Input pending",
};

export function mtsStatusLabel(summary) {
  if (summary?.state === "complete") return "MTS checklist complete";
  if (summary?.state === "pending_flowchart") {
    return summary.select_another_flowchart ? "Select another MTS flowchart" : "MTS flowchart selection pending";
  }
  return "MTS checklist pending input";
}

export default function PendingDiscriminators({ summary }) {
  const pending = summary?.pending_discriminators || [];
  if (!pending.length) return null;
  return (
    <details open={pending.length <= 4 ? true : undefined} style={{ marginTop: 8, fontSize: 12.5 }}>
      <summary style={{ cursor: "pointer", fontWeight: 700 }}>
        {pending.length} {pending.length === 1 ? "discriminator" : "discriminators"} awaiting input
      </summary>
      <ul style={{ margin: "5px 0", paddingLeft: 20 }}>
        {pending.map(({ id, label, state }) => (
          <li key={id}>{label}{state !== "not_recorded" && pendingLabels[state] ? ` · ${pendingLabels[state]}` : ""}</li>
        ))}
      </ul>
    </details>
  );
}
