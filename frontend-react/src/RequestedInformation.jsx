import React from "react";
import { Btn } from "./atoms.jsx";
import { T } from "./theme.js";

export const INFORMATION_ITEMS = [
  "Repeat vital signs", "Pain reassessment after analgesia", "Collateral history",
  "ECG", "Blood glucose", "Blood test results",
];

export function pendingInformation(state) {
  if (!state?.request_timestamp || state.information_response_received_at) return [];
  return state.pending_requested_fields ?? (
    state.requested_fields?.length ? state.requested_fields : ["Requested information"]
  );
}

export function InformationRequestFields({ fields, onChange }) {
  return (
    <fieldset style={{ border: 0, padding: 0, margin: "0 0 12px" }}>
      <legend style={{ fontSize: 13, fontWeight: 700, marginBottom: 8 }}>What do you need?</legend>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(185px, 1fr))", gap: 7 }}>
        {INFORMATION_ITEMS.map((field) => (
          <label key={field} style={{ display: "flex", gap: 7, alignItems: "center", fontSize: 13, minHeight: 28 }}>
            <input type="checkbox" checked={fields.includes(field)}
              onChange={(event) => onChange(event.target.checked ? [...fields, field] : fields.filter((item) => item !== field))} />
            {field}
          </label>
        ))}
      </div>
    </fieldset>
  );
}

export function RequestedInformation({ state, onRespond, disabled }) {
  const pending = pendingInformation(state);
  const responses = state?.information_responses || [];
  if (!pending.length && !responses.length) return null;
  return (
    <section aria-label="Requested information" style={{ background: "#F5F8F8", border: "1px solid " + T.borderSoft, borderRadius: 9, padding: "10px 12px", margin: "10px 0", fontSize: 13 }}>
      <strong>{pending.length ? "Information requested" : "Requested information recorded"}</strong>
      {pending.length > 0 && <div style={{ marginTop: 4 }}>{pending.join(" · ")}</div>}
      {pending.length > 0 && state.information_request_note && <div style={{ whiteSpace: "pre-wrap", marginTop: 4 }}>{state.information_request_note}</div>}
      {responses.length > 0 && <ul style={{ margin: "6px 0", paddingInlineStart: 18 }}>
        {responses.map(({ field, status, note }) => (
          <li key={field} style={{ whiteSpace: "pre-wrap" }}>
            <b>{field}</b> {status === "unavailable" ? "· unavailable" : "· received"}{note && " · " + note}
          </li>
        ))}
      </ul>}
      {pending.length > 0 && onRespond && (
        <Btn kind="quiet" type="button" disabled={disabled} onClick={onRespond} style={{ marginTop: 7 }}>Record requested information</Btn>
      )}
    </section>
  );
}

const fieldStyle = {
  width: "100%", boxSizing: "border-box", padding: "7px 9px",
  border: "1px solid " + T.border, borderRadius: 8, font: "inherit", color: T.ink,
  background: T.surface,
};

export function RequestedInformationFields({ fields, note, values, onChange }) {
  if (!fields.length) return null;
  return (
    <fieldset style={{ border: "1px solid " + T.borderSoft, margin: "0 0 13px", padding: "8px 12px 12px", borderRadius: 9 }}>
      <legend style={{ padding: "0 5px", fontWeight: 700 }}>Requested information</legend>
      {note && <div style={{ color: T.slate, fontSize: 13, marginBottom: 6, whiteSpace: "pre-wrap" }}>{note}</div>}
      <div style={{ display: "grid", gap: 9, fontSize: 13 }}>
        {fields.map((field) => {
          const value = values[field] || { status: "", note: "" };
          return (
            <div key={field} style={{ display: "grid", gap: 5 }}>
              <label>{field}
                <select aria-label={field + " response"} value={value.status} style={fieldStyle}
                  onChange={(event) => onChange(field, { ...value, status: event.target.value })}>
                  <option value="">Still pending</option>
                  <option value="provided">Result recorded</option>
                  <option value="unavailable">Unavailable</option>
                </select>
              </label>
              {value.status && (
                <textarea aria-label={field + " result or reason"} rows={2} maxLength={500} value={value.note}
                  placeholder={value.status === "unavailable" ? "Reason unavailable" : "Result, units and time, or identify the attached report"}
                  onChange={(event) => onChange(field, { ...value, note: event.target.value })} style={fieldStyle} />
              )}
            </div>
          );
        })}
      </div>
    </fieldset>
  );
}
