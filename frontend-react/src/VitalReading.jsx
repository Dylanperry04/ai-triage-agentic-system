import React from "react";
import { T, MTS } from "./theme.js";

const neutral = { tone: "neutral", label: "Safety check unavailable" };
const palettes = {
  neutral: { colour: T.slate, background: "#F5F7F7", border: T.border },
  checked: { colour: T.green900, background: T.green50, border: "#B8DDCF" },
  urgent: { colour: "#8A4B00", background: MTS[2].soft, border: MTS[2].colour },
  immediate: { colour: MTS[1].colour, background: MTS[1].soft, border: MTS[1].colour },
};
const unitKey = unit => String(unit || "").replace("°", "");

// Reuse the server's evaluated result, never calculate a new clinical cutoff.
// Every check for the field must refer to this reading and unit. A stale,
// incomplete or missing evaluation cannot give a reassuring green highlight.
export function readingSafety(field, value, unit, evidence) {
  if (!Number.isFinite(value) || evidence?.status !== "EVALUATED"
    || !Array.isArray(evidence.evaluated)) return neutral;
  const checks = evidence.evaluated.filter(check => check?.field === field);
  if (!checks.length || checks.some(check => !Number.isFinite(check.observed_value)
    || check.observed_value !== value
    || unitKey(check.unit) !== unitKey(unit)
    || !["matched", "not_matched"].includes(check.status))) return neutral;
  const matched = checks.filter(check => check.status === "matched");
  if (!matched.length) return { tone: "checked", label: "No alert from safety checks" };
  const priority = Math.min(...matched.map(check => check.priority));
  if (![1, 2].includes(priority)) return neutral;
  return {
    tone: priority === 1 ? "immediate" : "urgent",
    label: `Safety alert · Acuity ${priority}`,
    details: [...new Set(matched.filter(check => check.priority === priority).map(check => check.label).filter(Boolean))].join(" · "),
  };
}

export function formatReading(value, field, evidence) {
  if (!Number.isFinite(value)) return "—";
  const rounded = Number(value.toFixed(2));
  const operators = { "<": (a, b) => a < b, ">": (a, b) => a > b, ">=": (a, b) => a >= b };
  const checks = Array.isArray(evidence?.evaluated) ? evidence.evaluated : [];
  // Do not round a reading onto the other side of a displayed safety boundary.
  const crossesBoundary = checks.some(check => check?.field === field && Number.isFinite(check.threshold)
    && operators[check.operator] && operators[check.operator](value, check.threshold) !== operators[check.operator](rounded, check.threshold));
  return String(crossesBoundary ? value : rounded);
}

export default function VitalReading({ label, value, unit, caption = "Recorded reading", safety = neutral, showLabel = true }) {
  const palette = palettes[safety.tone] || palettes.neutral;
  return <div aria-label={`${label} reading`} role="group" style={{
    minWidth: 0, border: `1px solid ${palette.border}`, borderLeft: `5px solid ${palette.border}`,
    borderRadius: 10, padding: "12px 14px", background: palette.background, height: "100%", boxSizing: "border-box",
  }}>
    {showLabel && <div style={{ fontSize: 13, fontWeight: 700, color: T.ink }}>{label}</div>}
    <div style={{ fontSize: 11.5, color: T.slate, marginTop: showLabel ? 3 : 0 }}>{caption}</div>
    <div style={{ display: "flex", alignItems: "baseline", flexWrap: "wrap", gap: 7, margin: "6px 0", minWidth: 0 }}>
      <span style={{ fontFamily: T.mono, fontSize: 32, fontWeight: 800, lineHeight: 1.15, color: palette.colour, overflowWrap: "anywhere" }}>{value ?? "—"}</span>
      <span style={{ fontSize: 13, fontWeight: 600, color: T.slate }}>{unit === "C" ? "°C" : unit === "F" ? "°F" : unit}</span>
    </div>
    {safety.label && <div style={{ fontSize: 12, fontWeight: 650, lineHeight: 1.4, color: palette.colour }}>{safety.label}</div>}
    {safety.details && <div style={{ fontSize: 12, lineHeight: 1.4, color: palette.colour, marginTop: 3 }}>{safety.details}</div>}
  </div>;
}
