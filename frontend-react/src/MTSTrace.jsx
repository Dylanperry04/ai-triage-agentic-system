import React from "react";
import { T } from "./theme.js";

const findingState = {
  matched: "Present",
  not_matched: "Absent",
  repeat_pending: "Repeat pending",
  unavailable: "Unavailable",
  not_applicable: "Not applicable",
};
const measuredFields = {
  temperature: ["Temperature", "°C"],
  o2sat: ["SpO₂", "%"],
  pefr_measured: ["Measured peak flow", "L/min"],
  pefr_expected: ["Expected peak flow", "L/min"],
};

function supportingReadings(rule, observations) {
  return (rule.measurement_criterion?.fields || []).flatMap(field => {
    const reading = observations?.[field];
    if (reading?.state !== "assessed") return [];
    if (field === "on_supplemental_oxygen" && typeof reading.value === "boolean") {
      return [reading.value ? "On supplemental oxygen" : "On room air"];
    }
    const format = measuredFields[field];
    return format && Number.isFinite(reading.value)
      ? [format[0] + " " + reading.value + " " + format[1]]
      : [];
  });
}

export default function MTSTrace({ trace, showChart = true }) {
  const recorded = (trace?.executed_rules || []).filter(rule => rule.applicability !== "paediatric"
    && (Object.hasOwn(findingState, rule.outcome) || rule.observation?.state === "unavailable"
      || rule.observation?.state === "repeat_pending"));
  const chart = trace?.selected_flowchart;
  if (!recorded.length && !chart?.selection_reason && !(showChart && chart?.label)) return null;

  return <details style={{ marginTop: 10, fontSize: 12.5, lineHeight: 1.5 }}>
    <summary style={{ cursor: "pointer", fontWeight: 700 }}>
      Recorded findings{showChart && chart?.label ? " · " + chart.label : ""}
    </summary>
    {chart?.selection_reason && <p>Chart selection reason · {chart.selection_reason}</p>}
    {recorded.length > 0 && <ul style={{ marginBlock: 6, paddingInlineStart: 20 }}>
      {recorded.map(rule => {
        const readings = supportingReadings(rule, trace.observations);
        return <li key={rule.id}>
        {rule.label}
        <span style={{ color: T.slate }}>
          {" · "}{rule.measurement_finding_conflict ? "Conflicting readings"
            : findingState[rule.outcome] || findingState[rule.observation?.state] || "Pending"}
          {trace.determining_discriminator === rule.id && " · Determining finding"}
          {rule.observation?.note && (" · " + rule.observation.note)}
        </span>
        {readings.length > 0 && <div style={{ color: T.slate }}>{readings.join(" · ")}</div>}
      </li>;
      })}
    </ul>}
  </details>;
}
