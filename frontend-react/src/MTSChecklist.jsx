import React, { useCallback, useEffect, useImperativeHandle, useState, useRef } from "react";
import { api } from "./api.js";
import { T, vitalState } from "./theme.js";
import { Btn, ErrorNote, Spinner, Modal } from "./atoms.jsx";

const control = { font: "inherit", border: `1px solid ${T.border}`, borderRadius: 5, padding: 6, maxWidth: "100%" };
const unknown = () => ({ state: "not_assessed", value: null, note: "" });
const findingValue = o => o?.state === "assessed" ? (o.value ? "present" : "absent") : o?.state || "not_assessed";
const vomitingDiscriminators = ["vomiting", "persistent_vomiting", "vomiting_blood"];
const vomitingHistoryId = "history_of_acutely_vomiting_blood";
const vomitingPatterns = [["none", "No vomiting"], ["regular", "Vomiting"],
  ["persistent", "Persistent vomiting"], ["blood", "Vomiting with blood"]];
const findingGroups = [
  { label: "Pain severity", ids: ["severe_pain", "moderate_pain", "recent_mild_pain"], alternatives: [
    ["Severe", ["severe_pain"]], ["Moderate", ["moderate_pain"]],
    ["Mild in the last 7 days", ["recent_mild_pain"]], ["None listed", []],
  ] },
  { label: "Deformity", ids: ["gross_deformity", "deformity"], alternatives: [
    ["Marked deformity", ["deformity", "gross_deformity"]], ["Deformity, not marked", ["deformity"]],
    ["No deformity", []],
  ] },
  { label: "Skin temperature", ids: ["very_hot", "hot", "warm"], alternatives: [
    ["Very hot", ["warm", "hot", "very_hot"]], ["Hot", ["warm", "hot"]],
    ["Warm", ["warm"]], ["None of these", []],
  ] },
  { label: "Uncontrolled bleeding", ids: ["uncontrollable_major_haemorrhage", "uncontrollable_minor_haemorrhage"], alternatives: [
    ["Major", ["uncontrollable_major_haemorrhage"]], ["Minor", ["uncontrollable_minor_haemorrhage"]],
    ["Both, at different sites", ["uncontrollable_major_haemorrhage", "uncontrollable_minor_haemorrhage"]],
    ["None", []],
  ] },
  { label: "Neurological deficit onset", ids: [
    "new_neurological_deficit_less_than_24_hours_old", "new_neurological_deficit_more_than_24_hours_old",
  ], alternatives: [
    ["Within 24 hours", ["new_neurological_deficit_less_than_24_hours_old"]],
    ["Older than 24 hours", ["new_neurological_deficit_more_than_24_hours_old"]],
    ["Both, for different deficits", ["new_neurological_deficit_less_than_24_hours_old", "new_neurological_deficit_more_than_24_hours_old"]],
    ["No deficit", []],
  ] },
];
const otherFindingOptions = [
  ["not_assessed", "Not assessed"], ["repeat_pending", "Repeat pending"],
  ["unavailable", "Unavailable"],
];
const findingOptions = [["present", "Present"], ["absent", "Absent"], ...otherFindingOptions];
const findingLabels = { ...Object.fromEntries(findingOptions), not_applicable: "Previously marked out of scope" };
const recordedAnswerLabels = {
  gross_deformity: "Marked deformity",
  uncontrollable_major_haemorrhage: "Major bleeding",
  uncontrollable_minor_haemorrhage: "Minor bleeding",
  new_neurological_deficit_less_than_24_hours_old: "Within 24 hours",
  new_neurological_deficit_more_than_24_hours_old: "Older than 24 hours",
};
const recordedAnswer = "recorded_answer";
const choiceLayout = { display: "flex", flexWrap: "wrap", alignItems: "center", gap: 5 };
const questionFrame = { minWidth: 0, padding: "8px 0", margin: 0, border: 0 };
const legendStyle = { fontSize: 13.5, fontWeight: 700, padding: 0 };
const priorStatusStyle = { fontSize: 12, marginTop: 4, color: T.slate };
const AUTO_SAVE_DELAY_MS = 450;

function AnswerChoices({ question, options, current, onChoose, disabled }) {
  return <div role="group" aria-label={question} style={choiceLayout}>
    {options.map(([value, label]) => {
      const active = current === value;
      const completed = active && value !== recordedAnswer && !otherFindingOptions.some(([status]) => status === value);
      return <button key={value} type="button" aria-pressed={active} disabled={disabled}
        aria-label={question + " · " + label}
        style={{ ...control, minHeight: 34, padding: "5px 9px", fontSize: 12, fontWeight: active ? 700 : 500,
          cursor: disabled || active ? "default" : "pointer", borderRadius: 7,
          background: completed ? T.green700 : active ? T.canvas : T.surface, color: completed ? "#fff" : T.ink }}
        onClick={() => { if (!active) onChoose(value); }}>
        {label}
      </button>;
    })}
  </div>;
}

function RecordedAnswerChoices({ options, current, rules, observations, ...props }) {
  if (current !== undefined) return <AnswerChoices {...props} options={options} current={current} />;
  // An old set of answers may be partly assessed or contradictory. Show it as
  // the current answer without asserting a grade or changing the saved record.
  const label = rules.map(rule => {
    const state = findingValue(observations[rule.id]);
    return `${recordedAnswerLabels[rule.id] || rule.label}: ${findingLabels[state]}`;
  }).join(" · ");
  return <AnswerChoices {...props} options={[[recordedAnswer, label], ...options]} current={recordedAnswer} />;
}

function clinicalAlternatives(group) {
  const ids = new Set(group.rules.map(rule => rule.id));
  return group.alternatives.filter(([, present]) => present.every(id => ids.has(id)))
    .map(([label, present]) => ({
      value: present.join(","),
      label,
      states: Object.fromEntries(group.rules.map(rule => [rule.id, present.includes(rule.id) ? "present" : "absent"])),
    }));
}

function PriorFindingStatus({ observation }) {
  if (observation?.state !== "not_applicable") return null;
  return <div style={priorStatusStyle}>{findingLabels.not_applicable}{observation.note ? " · " + observation.note : ""}</div>;
}

function recordedVomiting(observations, rules) {
  const blood = findingValue(observations.vomiting_blood);
  const persistent = findingValue(observations.persistent_vomiting);
  const covers = id => rules.some(rule => rule.id === id);
  if (blood === "present") return "blood";
  if (!covers("vomiting_blood") || blood === "absent") {
    if (persistent === "present") return "persistent";
    if (findingValue(observations.vomiting) === "present" && (!covers("persistent_vomiting") || persistent === "absent")) return "regular";
  }
  if (!rules.length) return "not_assessed";
  if (rules.every(({ id }) => findingValue(observations[id]) === "absent")) return "none";
  return otherFindingOptions.find(([state]) => rules.every(({ id }) => findingValue(observations[id]) === state))?.[0];
}

function parseReading(input) {
  const text = input.trim().replace(",", ".");
  if (!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/.test(text)) return null;
  const value = Number(text);
  return Number.isFinite(value) ? value : null;
}

const displayReading = value => Number.isFinite(value) ? String(Number(value.toFixed(2))) : "";

function nextFinding(observation, status) {
  const assessed = status === "present" || status === "absent";
  return { state: assessed ? "assessed" : status, value: assessed ? status === "present" : null,
    note: observation?.state === "not_applicable" && status !== "not_applicable" ? "" : observation?.note || "" };
}

export default function MTSChecklist({ c, permissions = [], onSaved, assessment, onStateChange, onGeneralObservations, checklistActions, pauseAutoSave = false }) {
  const [data, setData] = useState(null), [form, setForm] = useState(null);
  const [error, setError] = useState(""), [busy, setBusy] = useState(false), [saved, setSaved] = useState(false);
  const canEdit = permissions.includes("can_record_mts_checklist");
  const [dirty, setDirty] = useState(false);
  const [autoSavePending, setAutoSavePending] = useState(false);
  const [editingMeasurement, setEditingMeasurement] = useState(false);
  const loadedUid = useRef(null);
  const saving = useRef(false);
  const [reload, setReload] = useState(0);
  const [confirmation, setConfirmation] = useState(null);
  const [measurementText, setMeasurementText] = useState({});
  const uid = c?.case_uid;
  const charts = data?.catalog.flowcharts;
  const chart = charts?.[form?.flowchart_id];
  const invalidObservation = chart && chart.measurement_fields.find(id => {
    const observation = form.observations[id];
    if (observation?.state !== "assessed") return false;
    const definition = data.catalog.measurements[id];
    if (definition.kind === "boolean") return typeof observation.value !== "boolean";
    return !Number.isFinite(observation.value) || observation.value < definition.min || observation.value > definition.max;
  });
  const canSave = Boolean(canEdit && chart && form.flowchart_confirmed
    && !invalidObservation && (form.flowchart_id === data.proposal.flowchart_id || form.selection_reason.trim()));
  const save = useCallback(async (reassess = true) => {
    if (!canSave || saving.current) return false;
    saving.current = true;
    setBusy(true); setError(""); setSaved(false);
    try {
      const allowed = new Set([...chart.measurement_fields, ...chart.rules.map(r => r.id)]);
      const submitted = { ...form, observations: Object.fromEntries(Object.entries(form.observations).filter(([k]) => allowed.has(k))) };
      const result = await api.saveMtsChecklist(uid, submitted);
      setDirty(false); setAutoSavePending(false); setError("");
      setForm({ ...result.checklist, expected_revision: result.revision }); setSaved(result);
      setMeasurementText({});
      if (result.status !== "unchanged" || result.assessment_required) onSaved?.(uid, result, reassess);
      return true;
    } catch (e) {
      setError(typeof e.detail === "string" ? e.detail : e.message);
      return false;
    } finally {
      saving.current = false;
      setBusy(false);
    }
  }, [canSave, chart, form, onSaved, uid]);
  useImperativeHandle(checklistActions, () => ({ save }));
  useEffect(() => {
    if (!autoSavePending || !canSave || busy || editingMeasurement || confirmation || pauseAutoSave || error) return;
    const timer = window.setTimeout(() => { void save(); }, AUTO_SAVE_DELAY_MS);
    return () => window.clearTimeout(timer);
  }, [autoSavePending, canSave, busy, editingMeasurement, confirmation, pauseAutoSave, error, save]);
  useEffect(() => {
    onStateChange?.({ dirty, busy, canSave, hasChart: Boolean(chart) });
  }, [dirty, busy, canSave, chart, onStateChange]);
  useEffect(() => {
    const warn = e => { if (dirty) { e.preventDefault(); e.returnValue = ""; } };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);
  useEffect(() => {
    let active = true;
    if (dirty && loadedUid.current === uid) {
      const state = c?.workflow_state;
      const incomingAt = Date.parse(state?.latest_triage_updates_at || "");
      const draftAt = Date.parse(form?.expected_observations_at || "");
      const isAcknowledgement = state?.mts_checklist_revision === form?.expected_revision
        && state?.latest_triage_updates_at === form?.expected_observations_at;
      if (!isAcknowledgement && (!Number.isFinite(draftAt) || incomingAt >= draftAt)) {
        setError("Recorded observations changed while you were editing. Reload before saving.");
      }
      return () => { active = false; };
    }
    loadedUid.current = uid;
    setDirty(false); setAutoSavePending(false); setEditingMeasurement(false);
    setData(null); setForm(null); setError(""); setSaved(false); setMeasurementText({});
    if (!uid) return () => { active = false; };
    api.mtsChecklist(uid).then(d => {
      if (!active) return;
      const source = {};
      const sourceTriage = d.recorded_triage || d.source_triage || c.triage || {};
      for (const [k, raw] of Object.entries(sourceTriage)) {
        if (d.catalog.measurements[k] && d.catalog.measurements[k].kind !== "boolean"
          && (typeof raw === "number" || typeof raw === "string" && raw.trim()) && Number.isFinite(Number(raw))) {
          let value = Number(raw);
          if (k === "temperature" && sourceTriage.temperature_unit !== "C") value = (value - 32) * 5 / 9;
          const provenance = d.observation_provenance?.[k];
          source[k] = { state: provenance ? "recorded" : "source_recorded", value,
            note: provenance ? `Previously recorded by ${provenance.recorded_by_role || "clinician"} at ${provenance.observed_at || "unknown time"}; not reassessed` : "Original dataset measurement; nursing assessment not asserted" };
        }
      }
      setData({ ...d, sourceObservations: source });
      setForm(d.checklist ? { ...d.checklist, expected_revision: d.revision, expected_observations_at: d.observations_at } : {
        catalog_version: d.catalog.version, catalog_sha256: d.catalog.sha256,
        flowchart_id: d.proposal.flowchart_id || "", flowchart_confirmed: false,
        selection_reason: "", observations: source, notes: "", expected_revision: d.revision, expected_observations_at: d.observations_at,
      });
    }).catch(e => active && setError(e.detail || e.message));
    return () => { active = false; };
  }, [uid, c?.workflow_state?.mts_checklist_revision, c?.workflow_state?.latest_triage_updates_at, reload]);
  if (!uid) return null;
  if (error && !form) return <section aria-label="Flowchart observations">
    <ErrorNote>{error}</ErrorNote>
    <Btn kind="quiet" style={{ marginTop: 6 }} onClick={() => setReload(value => value + 1)}>Retry checklist</Btn>
  </section>;
  if (!data || !form) return <div style={{ marginTop: 18 }}><Spinner /> Loading flowchart checklist…</div>;
  const editForm = (update, autoSave = false) => {
    setDirty(true); setSaved(false); setForm(update);
    if (autoSave) setAutoSavePending(true);
  };
  const setObservation = (key, value) => { editForm(f => ({ ...f, observations: { ...f.observations, [key]: value },
    reassessed_measurements: value.state === "assessed" && key in data.catalog.measurements
      ? [...new Set([...(f.reassessed_measurements || []), key])]
      : (f.reassessed_measurements || []).filter(field => field !== key) }), true); };
  const applyChartChange = id => {
    const allowed = new Set([...(charts[id]?.measurement_fields || []), ...(charts[id]?.rules || []).map(r => r.id)]);
    const asksAboutVomiting = vomitingDiscriminators.some(discriminator => allowed.has(discriminator));
    setSaved(false);
    setMeasurementText(values => Object.fromEntries(Object.entries(values).filter(([key]) => allowed.has(key))));
    editForm(f => {
      const hadBlood = f.vomiting_pattern === "blood" || findingValue(f.observations.vomiting_blood) === "present";
      const carryBlood = hadBlood && !allowed.has("vomiting_blood");
      return { ...f, flowchart_id: id, flowchart_confirmed: false,
        vomiting_pattern: carryBlood ? "blood" : asksAboutVomiting ? f.vomiting_pattern : null,
        observations: Object.fromEntries(Object.entries(f.observations).filter(([k]) => allowed.has(k))),
        reassessed_measurements: (f.reassessed_measurements || []).filter(k => allowed.has(k)) };
    });
  };
  const changeChart = id => dirty ? setConfirmation({ kind: "chart", id }) : applyChartChange(id);
  const questions = chart?.rules.filter(rule => rule.applicability !== "paediatric" && rule.kind !== "measurement_predicate") || [];
  const isVomitingQuestion = rule => vomitingDiscriminators.includes(rule.id) || rule.id === vomitingHistoryId;
  const firstVomitingQuestion = questions.find(isVomitingQuestion);
  const vomitingRules = questions.filter(rule => vomitingDiscriminators.includes(rule.id));
  const vomitingHistory = questions.find(rule => rule.id === vomitingHistoryId);
  const currentVomiting = form.vomiting_pattern || recordedVomiting(form.observations, vomitingRules);
  const groups = findingGroups.map(group => ({
    ...group, rules: questions.filter(rule => group.ids.includes(rule.id)),
  })).filter(group => group.rules.length > 1);
  const groupsByRule = new Map(groups.flatMap(group => group.rules.map(rule => [rule.id, group])));
  const modelFields = data.catalog.model_measurement_fields || chart?.measurement_fields;
  const modelMeasurements = (chart?.measurement_fields || []).filter(key => modelFields.includes(key));
  const contextMeasurements = (chart?.measurement_fields || []).filter(key => !modelFields.includes(key));
  const disabled = !canEdit || busy;
  const renderFinding = (rule, label = rule.label) => {
    const observation = form.observations[rule.id] || unknown();
    return <fieldset key={rule.id} style={questionFrame}>
      <legend style={legendStyle}>{label}</legend>
      <AnswerChoices question={label} options={findingOptions} current={findingValue(observation)} disabled={disabled}
        onChoose={status => setObservation(rule.id, nextFinding(observation, status))} />
      <PriorFindingStatus observation={observation} />
    </fieldset>;
  };
  const renderVomiting = () => {
    const coversBlood = vomitingRules.some(({ id }) => id === "vomiting_blood");
    const patterns = coversBlood ? vomitingPatterns.map(([id, label]) => [id,
      ["regular", "persistent"].includes(id) ? label + ", no blood" : label,
    ]) : vomitingPatterns;
    const options = [...(firstVomitingQuestion ? patterns : [patterns[0], patterns[3]]), ...otherFindingOptions];
    const choose = value => {
      const pattern = vomitingPatterns.some(([answer]) => answer === value) ? value : null;
      editForm(f => {
        const observations = { ...f.observations };
        if (pattern) vomitingDiscriminators.forEach(id => {
          if (id !== "persistent_vomiting" || pattern !== "blood") delete observations[id];
        });
        else vomitingRules.forEach(({ id }) => { observations[id] = nextFinding(observations[id], value); });
        return { ...f, vomiting_pattern: firstVomitingQuestion || pattern === "blood" ? pattern : null, observations };
      }, true);
    };
    const recordedConflict = findingValue(form.observations.vomiting) === "absent"
      && (findingValue(form.observations.vomiting_blood) === "present"
        || findingValue(form.observations.persistent_vomiting) === "present");
    return <fieldset key="vomiting" style={questionFrame}>
      <legend style={legendStyle}>Vomiting</legend>
      <RecordedAnswerChoices question="Vomiting" options={options} current={recordedConflict ? undefined : currentVomiting}
        rules={vomitingRules} observations={form.observations} disabled={disabled} onChoose={choose} />
      {currentVomiting === "blood" && !coversBlood && (
        <div role="status" style={{ color: T.red, fontSize: 12, marginTop: 4 }}>
          Vomiting with blood is not covered by this flowchart. Check the flowchart selection or escalate if needed.
        </div>
      )}
      {vomitingHistory && <div style={{ marginTop: 5, paddingLeft: 12, borderLeft: `1px solid ${T.borderSoft}` }}>
        {renderFinding(vomitingHistory, "Previous episode of vomiting blood (last 24 hours)")}
      </div>}
    </fieldset>;
  };
  const renderGroup = group => {
    const clinical = clinicalAlternatives(group);
    const getStatus = id => findingValue(form.observations[id]);
    const current = clinical.find(choice => group.rules.every(rule => getStatus(rule.id) === choice.states[rule.id]))?.value
      ?? otherFindingOptions.find(([state]) => group.rules.every(rule => getStatus(rule.id) === state))?.[0];
    const choose = value => {
      const choice = clinical.find(option => option.value === value);
      editForm(f => ({ ...f, observations: { ...f.observations, ...Object.fromEntries(group.rules.map(rule => [
        rule.id, nextFinding(f.observations[rule.id], choice?.states[rule.id] || value),
      ])) } }), true);
    };
    return <fieldset key={group.label} style={questionFrame}>
      <legend style={legendStyle}>{group.label}</legend>
      <RecordedAnswerChoices question={group.label} options={[...clinical.map(({ value, label }) => [value, label]), ...otherFindingOptions]}
        current={current} rules={group.rules} observations={form.observations} disabled={disabled} onChoose={choose} />
    </fieldset>;
  };
  const renderMeasurement = key => {
    const definition = data.catalog.measurements[key];
    const unit = definition.unit === "C" ? "°C" : definition.unit;
    const observation = form.observations[key] || unknown();
    const boolean = definition.kind === "boolean";
    const legend = key === "on_supplemental_oxygen" ? "Receiving supplemental oxygen?" : definition.label;
    const recorded = data.sourceObservations[key];
    const numericOptions = [["assessed", "Record reading"]];
    if (recorded) numericOptions.push([recorded.state, "Use recorded reading"]);
    const selected = boolean && observation.state === "assessed" ? String(observation.value) : observation.state;
    const repeat = (form.reassessed_measurements || []).includes(key);
    return <fieldset key={key} style={questionFrame}>
      <legend style={legendStyle}>{legend}</legend>
      <AnswerChoices question={definition.label} disabled={disabled} current={selected}
        options={[...(boolean ? [["true", "Yes"], ["false", "No"]] : numericOptions), ...otherFindingOptions]}
        onChoose={state => {
          setMeasurementText(values => ({ ...values, [key]: undefined }));
          if (recorded && state === recorded.state) setObservation(key, recorded);
          else if (state === "true" || state === "false") setObservation(key, { state: "assessed", value: state === "true", note: "" });
          else setObservation(key, { state, value: null, note: "" });
        }} />
      {!boolean && observation.state === "assessed" && <div style={{ ...choiceLayout, marginTop: 5 }}>
        <input aria-label={`${definition.label} measurement`} type="text" inputMode="decimal" maxLength={14}
          value={measurementText[key] ?? displayReading(observation.value)} placeholder="New reading"
          aria-invalid={invalidObservation === key || undefined} disabled={disabled}
          onFocus={() => setEditingMeasurement(true)} onBlur={() => setEditingMeasurement(false)}
          onKeyDown={e => { if (e.key === "Enter") { e.preventDefault(); e.currentTarget.blur(); } }}
          style={{ ...control, width: 95, color: vitalState(key === "temperature" ? "tempC" : key, observation.value) === "crit" ? T.red : T.ink }}
          onChange={e => {
            const value = e.target.value;
            setMeasurementText(values => ({ ...values, [key]: value }));
            setObservation(key, { ...observation, value: parseReading(value) });
          }} />
        <span style={{ fontSize: 12 }}>{unit}</span>
        {recorded && observation.value == null && <small style={{ color: T.slate }}>Recorded: {displayReading(recorded.value)} {unit}</small>}
        {Number.isFinite(observation.value) && <button type="button" aria-label={`Repeat ${definition.label}`}
          aria-pressed={repeat} disabled={disabled} style={{ ...control, fontSize: 12, marginLeft: 4 }}
          onClick={() => editForm(f => ({ ...f, reassessed_measurements: repeat
            ? (f.reassessed_measurements || []).filter(field => field !== key)
            : [...new Set([...(f.reassessed_measurements || []), key])] }), true)}>Repeat reading{repeat && " ✓"}</button>}
      </div>}
      {!boolean && ["source_recorded", "recorded"].includes(observation.state) && <div style={{ marginTop: 4, fontSize: 12, color: T.slate }}>
        Recorded: {displayReading(observation.value)} {unit}
      </div>}
      <PriorFindingStatus observation={observation} />
    </fieldset>;
  };
  return <section aria-label="MTS flowchart observation checklist" style={{ marginTop: 14 }}>
    {confirmation && <Modal title={confirmation.kind === "chart" ? "Change flowchart?" : "Discard this draft?"} onClose={() => setConfirmation(null)}>
      <p>{confirmation.kind === "chart" ? "Compatible observations will be retained. Findings outside the new chart will be removed." : "Reloading restores the saved observations and discards your unsaved changes."}</p>
      <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
        <Btn kind="quiet" onClick={() => setConfirmation(null)}>Keep editing</Btn>
        <Btn onClick={() => { const action = confirmation; setConfirmation(null); if (action.kind === "chart") applyChartChange(action.id); else { loadedUid.current = null; setDirty(false); setReload(v => v + 1); } }}>{confirmation.kind === "chart" ? "Change flowchart" : "Discard and reload"}</Btn>
      </div>
    </Modal>}
    <h3 style={{ fontSize: 16, margin: "0 0 8px" }}>Flowchart observation checklist</h3>
    {data.previous_checklist_requires_reassessment && <p role="status">Saved evidence changed. Reassess the checklist.</p>}
    <label>Presenting-complaint flowchart {chart && !form.flowchart_confirmed && form.flowchart_id === data.proposal.flowchart_id && <small style={{ color: T.slate }}>· Proposed</small>}
    <select aria-label="MTS flowchart" value={form.flowchart_id} disabled={!canEdit || busy} onChange={e => changeChart(e.target.value)} style={{ ...control, width: "100%", marginTop: 4 }}>
      <option value="">Select a supported flowchart</option>{Object.entries(charts).map(([id, d]) => <option key={id} value={id}>{d.name}</option>)}
    </select></label>
    {form.flowchart_id !== data.proposal.flowchart_id && <div style={{ color: T.slate, fontSize: 12, margin: "5px 0" }}>Proposed: {charts[data.proposal.flowchart_id]?.name || "No supported mapping"}</div>}
    {!chart && <>
      <p style={{ fontSize: 12.5 }}>Choose a flowchart to open its checklist.</p>
      {onGeneralObservations && canEdit && <Btn kind="quiet" onClick={onGeneralObservations}>Record general observations</Btn>}
      <table className="mts-observation-table" style={{ width: "100%", fontSize: 12.5 }}><thead><tr><th align="left">Observation</th><th align="left">Status</th><th align="left">Measurement</th></tr></thead>
        <tbody>{["heartrate", "sbp", "dbp", "o2sat", "resprate", "temperature", "pain"].map(key => { const d = data.catalog.measurements[key], o = form.observations[key]; return <tr key={key}><td>{d.label}</td><td>{o?.state?.replaceAll("_", " ") || "Not assessed"}</td><td>{o?.value != null ? Number(o.value.toFixed(2)) : "Unavailable"} {d.unit}</td></tr>; })}</tbody>
      </table>
    </>}
    {chart && <>
      <div style={{ margin: "8px 0" }}><button type="button" aria-label="Confirm selected flowchart for this presentation"
        aria-pressed={form.flowchart_confirmed} disabled={disabled}
        style={{ ...control, minHeight: 34, fontWeight: 600, fontSize: 12, cursor: disabled ? "default" : "pointer",
          background: form.flowchart_confirmed ? T.green700 : T.surface, color: form.flowchart_confirmed ? "#fff" : T.ink }}
        onClick={() => editForm(f => ({ ...f, flowchart_confirmed: !f.flowchart_confirmed }))}>
        {form.flowchart_confirmed ? "Flowchart confirmed ✓" : "Confirm selected flowchart"}
      </button></div>
      {form.flowchart_id !== data.proposal.flowchart_id && <label>Clinical reason for chart selection<input aria-label="Flowchart selection reason" style={{ ...control, width: "100%", boxSizing: "border-box" }} value={form.selection_reason} disabled={!canEdit || busy} onChange={e => editForm(f => ({ ...f, selection_reason: e.target.value }))} maxLength={1000} /></label>}
      <div className="mts-savebar">
      {error && <ErrorNote>{error}</ErrorNote>}
      {error && <Btn kind="quiet" onClick={() => setConfirmation({ kind: "reload" })}>Reload saved observations</Btn>}
      {dirty && <span role="status" style={{ fontSize: 12, color: T.red }}>Unsaved checklist</span>}
      {dirty && invalidObservation && <span role="status" style={{ fontSize: 12, color: T.red }}>
        {data.catalog.measurements[invalidObservation]?.label} needs a valid reading.
      </span>}
      {canEdit && <Btn onClick={() => save()} disabled={!canSave || busy}>{busy ? "Saving…" : "Save"}</Btn>}
      {saved && <div role="status">{saved.status === "unchanged" ? "No observation changes." : saved.assessment_required && !assessment?.workflow_run_id ? "Observations saved · reassessment pending" : "Observations saved"}</div>}
      </div>
      <h4 style={{ margin: "10px 0 4px" }}>Clinical findings</h4>
      <div style={{ display: "grid", gap: 5 }}>
        {!firstVomitingQuestion && currentVomiting === "blood" && renderVomiting()}
        {questions.map(rule => {
          if (isVomitingQuestion(rule)) return rule === firstVomitingQuestion ? renderVomiting() : null;
          const group = groupsByRule.get(rule.id);
          if (!group) return renderFinding(rule);
          return group.rules[0].id === rule.id ? renderGroup(group) : null;
        })}
      </div>
      {contextMeasurements.length > 0 && <section aria-label="Additional flowchart observations" style={{ marginTop: 10 }}>
        <h4 style={{ margin: "0 0 5px" }}>Additional observations</h4>
        {contextMeasurements.map(renderMeasurement)}
      </section>}
      {modelMeasurements.length > 0 && <details open style={{ marginTop: 10 }}>
        <summary style={{ cursor: "pointer", fontWeight: 700 }}>Vitals and pain score</summary>
        {modelMeasurements.map(renderMeasurement)}
      </details>}
      <details style={{ marginTop: 10 }}><summary>Checklist notes{form.notes ? " · recorded" : ""}</summary><textarea aria-label="MTS contextual observations" style={{ ...control, width: "100%", boxSizing: "border-box" }} rows={2} value={form.notes} disabled={!canEdit || busy} maxLength={2000} onChange={e => editForm(f => ({ ...f, notes: e.target.value }))} /></details>
    </>}
  </section>;
}
