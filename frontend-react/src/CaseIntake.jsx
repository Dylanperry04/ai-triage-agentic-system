import React, { useEffect, useRef, useState } from "react";
import { CalendarDays, Clock3 } from "lucide-react";
import { api } from "./api.js";
import { Btn, ErrorNote, Modal } from "./atoms.jsx";
import { T } from "./theme.js";

const fieldStyle = {
  width: "100%", boxSizing: "border-box", padding: "8px 10px", borderRadius: 8,
  border: `1px solid ${T.border}`, font: "inherit", background: T.surface, color: T.ink,
};
const labelStyle = { display: "grid", gap: 5, fontSize: 13, fontWeight: 600, color: T.ink };
const choiceField = { minWidth: 0, border: "1px solid " + T.borderSoft, borderRadius: 10, padding: "8px 12px 12px", margin: 0 };
const choiceLegend = { padding: "0 5px", fontWeight: 750, fontSize: 13 };
const choiceRow = { display: "flex", flexWrap: "wrap", alignItems: "center", gap: 7 };
const choiceButton = (selected) => ({
  display: "inline-flex", alignItems: "center", justifyContent: "center", gap: 7,
  minHeight: 40, padding: "8px 12px", borderRadius: 8, cursor: "pointer", font: "inherit",
  fontSize: 13, fontWeight: 700, border: "1px solid " + (selected ? T.green700 : T.border),
  color: selected ? T.green900 : T.slate, background: selected ? T.green50 : T.surface,
});
const sexOptions = [["M", "Male"], ["F", "Female"], ["N/A", "N/A"]];
const measurements = [
  ["heartrate", "Heart rate (bpm)", 10, 350],
  ["resprate", "Respiratory rate (/min)", 2, 120],
  ["o2sat", "Oxygen saturation (%)", 20, 100],
  ["sbp", "Systolic blood pressure (mmHg)", 20, 400],
  ["dbp", "Diastolic blood pressure (mmHg)", 10, 300],
  ["temperature", "Temperature (°C)", 10, 46.1],
  ["pain", "Pain score (/10)", 0, 10],
];

function localArrivalParts(date = new Date()) {
  const pad = (part) => String(part).padStart(2, "0");
  return {
    date: [date.getFullYear(), pad(date.getMonth() + 1), pad(date.getDate())].join("-"),
    time: [pad(date.getHours()), pad(date.getMinutes())].join(":"),
  };
}

function ArrivalTimeField({ arrival, setArrival, disabled }) {
  const manual = Boolean(arrival);
  const today = localArrivalParts().date;
  return (
    <fieldset disabled={disabled} style={choiceField}>
      <legend style={choiceLegend}>Arrival</legend>
      <div role="group" aria-label="Arrival time choice" style={choiceRow}>
        <button type="button" aria-pressed={!manual} onClick={() => setArrival(null)} style={choiceButton(!manual)}>
          <Clock3 size={16} aria-hidden="true" /> Now
        </button>
        <button type="button" aria-pressed={manual} onClick={() => setArrival((current) => current || localArrivalParts())} style={choiceButton(manual)}>
          <CalendarDays size={16} aria-hidden="true" /> Enter date and time
        </button>
        {!manual && <span style={{ fontSize: 12, marginInlineStart: 2, color: T.slate }}>Time of registration</span>}
      </div>
      {manual && (
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(130px, 1fr))", gap: 10, marginTop: 10 }}>
          <label style={labelStyle}>Arrival date
            <input type="date" required max={today} value={arrival.date} style={fieldStyle}
              onChange={(event) => setArrival({ ...arrival, date: event.target.value })} />
          </label>
          <label style={labelStyle}>Arrival time
            <input type="time" required value={arrival.time} style={fieldStyle}
              onChange={(event) => setArrival({ ...arrival, time: event.target.value })} />
          </label>
        </div>
      )}
    </fieldset>
  );
}

export function useCaseIntakeOptions() {
  const [options, setOptions] = useState(null);
  useEffect(() => {
    let active = true;
    Promise.resolve().then(() => api.intakeOptions()).then((value) => {
      if (active) setOptions(value);
    }).catch(() => {
      if (active) setOptions({ complaint_categories: [] });
    });
    return () => { active = false; };
  }, []);
  return options;
}

export function PredictionCategoryField({ value, onChange, options }) {
  const categories = options?.complaint_categories || [];
  return (
    <label style={{ ...labelStyle, marginBottom: 10 }}>
      Prediction category (optional)
      <select value={value} onChange={(event) => onChange(event.target.value)} style={fieldStyle}
              disabled={!categories.length && !value}>
        <option value="">Use the recorded complaint</option>
        {value && !categories.includes(value) && <option value={value}>{value}</option>}
        {categories.map((category) => <option key={category} value={category}>{category}</option>)}
      </select>
      <span style={{ fontSize: 12, fontWeight: 400, color: T.slate }}>
        {options && !categories.length ? "Prediction categories are currently unavailable."
          : "Choose the matching category when the recorded complaint uses different wording."}
      </span>
    </label>
  );
}

function errorText(error) {
  try {
    const details = JSON.parse(error.detail);
    if (Array.isArray(details)) return details.map(({ msg }) => msg.replace(/^Value error, /, "")).join(" ");
  } catch {
    // The API also returns human-readable errors as plain text.
  }
  return error.detail || error.message;
}

export default function CaseIntake({ onClose, onCreated }) {
  const options = useCaseIntakeOptions();
  const [values, setValues] = useState({});
  const [arrival, setArrival] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const inFlight = useRef(false);
  const submissionId = useRef(null);
  const canRegister = options?.can_register !== false;
  const set = (key, value) => {
    setValues((current) => ({ ...current, [key]: value,
      ...(key === "chiefcomplaint" ? { model_complaint_category: "" } : {}) }));
  };

  const submit = async (event) => {
    event.preventDefault();
    if (inFlight.current || !canRegister) return;
    if (!values.chiefcomplaint?.trim() || values.age === undefined || values.age === "") {
      setError("Enter a presenting complaint and age.");
      return;
    }
    inFlight.current = true;
    setBusy(true);
    setError("");
    try {
      submissionId.current ??= globalThis.crypto.randomUUID();
      const body = {
        submission_id: submissionId.current,
        chiefcomplaint: values.chiefcomplaint.trim(),
        age: Number(values.age),
      };
      if (values.model_complaint_category) body.model_complaint_category = values.model_complaint_category;
      if (values.gender) body.gender = values.gender;
      if (arrival) {
        const selected = new Date(arrival.date + "T" + arrival.time);
        const local = localArrivalParts(selected);
        if (!arrival.date || !arrival.time || local.date !== arrival.date || local.time !== arrival.time || selected > new Date()) {
          setError("Enter a valid arrival date and time in the past or choose Now.");
          return;
        }
        body.arrival_time = selected.toISOString();
      }
      for (const [key] of measurements) {
        if (values[key] !== undefined && values[key] !== "") body[key] = Number(values[key]);
      }
      const saved = await api.createCase(body);
      await onCreated(saved);
    } catch (failure) {
      setError(errorText(failure) || "Case entry failed. Please retry.");
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  };

  return (
    <Modal title="New case" onClose={() => { if (!inFlight.current) onClose(); }} width={720}>
      <form onSubmit={submit} style={{ display: "grid", gap: 13 }}>
        <p style={{ margin: 0, fontSize: 13, color: T.slate }}>Use fictional case details.</p>
        {error && <ErrorNote>{error}</ErrorNote>}
        <label style={labelStyle}>
          Presenting complaint
          <input required maxLength={240} value={values.chiefcomplaint || ""}
                onChange={(event) => set("chiefcomplaint", event.target.value)} style={fieldStyle} />
        </label>
        <PredictionCategoryField value={values.model_complaint_category || ""}
          onChange={(value) => set("model_complaint_category", value)} options={options} />
        <div style={{ display: "grid", gridTemplateColumns: "minmax(96px, 140px) minmax(0, 1fr)", gap: 12, alignItems: "start" }}>
          <label style={labelStyle}>
            Age (years)
            <input type="number" min={0} max={130} step={1} required value={values.age ?? ""}
                   onChange={(event) => set("age", event.target.value)} style={fieldStyle} />
          </label>
          <fieldset disabled={busy || !canRegister} style={choiceField}>
            <legend style={choiceLegend}>Gender</legend>
            <div style={choiceRow}>
              {sexOptions.map(([value, label]) => (
                <button key={value} type="button" aria-pressed={values.gender === value}
                  onClick={() => set("gender", value)} style={choiceButton(values.gender === value)}>{label}</button>
              ))}
            </div>
          </fieldset>
        </div>
        <ArrivalTimeField arrival={arrival} setArrival={setArrival} disabled={busy} />
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(157px, 1fr))", gap: 12 }}>
          {measurements.map(([key, label, min, max]) => (
            <label key={key} style={labelStyle}>
              {label}
              <input type="number" min={min} max={max} step="any" value={values[key] ?? ""}
                     onChange={(event) => set(key, event.target.value)} style={fieldStyle} />
            </label>
          ))}
        </div>
        <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 4 }}>
          <Btn type="button" kind="quiet" onClick={onClose} disabled={busy}>Cancel</Btn>
          <Btn type="submit" disabled={busy || !canRegister}>{busy ? "Creating case…" : "Create case"}</Btn>
        </div>
      </form>
    </Modal>
  );
}
