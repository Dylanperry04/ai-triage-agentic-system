import React, { useCallback, useEffect, useImperativeHandle, useState, useRef } from "react";
import { api } from "./api.js";
import { T } from "./theme.js";
import { Btn, ErrorNote, Spinner, Modal } from "./atoms.jsx";
import VitalReading, { formatReading, readingSafety } from "./VitalReading.jsx";

const control = { font: "inherit", border: `1px solid ${T.border}`, borderRadius: 5, padding: 6, maxWidth: "100%" };
const unknown = () => ({ state: "not_assessed", value: null, note: "" });
const findingValue = o => o?.state === "assessed" ? (o.value ? "present" : "absent") : o?.state || "not_assessed";
const vomitingDiscriminators = ["vomiting_blood", "persistent_vomiting", "vomiting"];
const vomitingHistoryId = "history_of_acutely_vomiting_blood";
const vomitingPatterns = [["none", "No vomiting"], ["regular", "Vomiting"],
  ["persistent", "Persistent vomiting"], ["blood", "Vomiting with blood"]];
const relatedQuestionIds = new Map([
  [...vomitingDiscriminators, vomitingHistoryId],
  ["cardiac_pain", "significant_cardiac_history"],
  ["severe_pain", "moderate_pain", "pleuritic_pain", "shoulder_tip_pain", "recent_mild_pain"],
  ["uncontrollable_major_haemorrhage", "uncontrollable_minor_haemorrhage"],
  ["new_neurological_deficit_less_than_24_hours_old", "new_neurological_deficit_more_than_24_hours_old"],
  ["altered_conscious_level", "history_of_unconsciousness"],
  ["gross_deformity", "deformity", "swelling"],
  ["pv_blood_loss_and_20_weeks_pregnant_or_more", "possibly_pregnant"],
  ["passing_fresh_or_altered_blood_pr", "black_or_redcurrant_stools"],
  ["inhalational_injury", "smoke_exposure"],
  ["acute_onset_after_injury", "chest_injury"],
].flatMap(ids => ids.map(id => [id, ids])));
const findingGroups = [
  { label: "Pain severity", ids: ["severe_pain", "moderate_pain"], alternatives: [
    ["Severe", ["severe_pain"]], ["Moderate", ["moderate_pain"]], ["Absent", []],
  ] },
  { label: "Skin temperature", ids: ["very_hot", "hot", "warm"], alternatives: [
    ["Very hot", ["warm", "hot", "very_hot"]], ["Hot", ["warm", "hot"]],
    ["Warm", ["warm"]], ["None of these", []],
  ] },
];
const otherFindingOptions = [
  ["not_assessed", "Not assessed"], ["repeat_pending", "Repeat pending"],
  ["unavailable", "Unavailable"],
];
const deformityGrades = [
  ["gross", "Gross deformity", "present", "not_assessed"],
  ["deformity", "Deformity", "absent", "present"],
  ["none", "No deformity", "absent", "absent"],
  ...otherFindingOptions.map(([value, label]) => [value, label, value, value]),
];
const findingOptions = [["present", "Present"], ["absent", "Absent"], ...otherFindingOptions];
const choiceLayout = { display: "flex", flexWrap: "wrap", alignItems: "center", gap: 5 };
const questionFrame = { minWidth: 0, padding: "8px 0", margin: 0, border: 0 };
const legendStyle = { fontSize: 13.5, fontWeight: 700, padding: 0 };
const priorStatusStyle = { fontSize: 12, marginTop: 4, color: T.slate };
const AUTO_SAVE_DELAY_MS = 450;

function AnswerChoices({ question, options, current, onChoose, disabled }) {
  return <div style={choiceLayout}>
    {options.map(([value, label]) => {
      const active = current === value;
      const completed = active && !otherFindingOptions.some(([status]) => status === value);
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

function checklistDisplayOrder(questions) {
  const nonImmediate = new Map(questions.filter(rule => rule.priority !== 1).map(rule => [rule.id, rule]));
  const displayedGroups = new Set();
  // Keep immediate findings in place and use the first source occurrence to place each topic.
  return questions.flatMap(rule => {
    const related = relatedQuestionIds.get(rule.id);
    if (rule.priority === 1 || !related) return [rule];
    if (displayedGroups.has(related)) return [];
    displayedGroups.add(related);
    return related.map(id => nonImmediate.get(id)).filter(Boolean);
  });
}

function compactGroup(group, questions, observations) {
  const rules = questions.filter(rule => group.ids.includes(rule.id));
  if (rules.length < 2) return null;
  const ids = new Set(rules.map(rule => rule.id));
  const choices = group.alternatives.filter(([, present]) => present.every(id => ids.has(id)))
    .map(([label, present]) => ({ value: present.join(","), label, present }));
  const current = choices.find(({ present }) => rules.every(({ id }) =>
    findingValue(observations[id]) === (present.includes(id) ? "present" : "absent")))?.value
    ?? otherFindingOptions.find(([state]) => rules.every(({ id }) => findingValue(observations[id]) === state))?.[0];
  // Mixed saved states need their own controls so each answer stays editable.
  return current === undefined ? null : { label: group.label, rules, choices, current };
}

function PriorFindingStatus({ observation }) {
  if (observation?.state !== "not_applicable") return null;
  return <div style={priorStatusStyle}>Previously marked out of scope{observation.note ? " · " + observation.note : ""}</div>;
}

function recordedVomiting(observations, rules) {
  if (!rules.length) return "not_assessed";
  const patterns = [
    ["none", { vomiting: "absent", persistent_vomiting: "absent", vomiting_blood: "absent" }],
    ["regular", { vomiting: "present", persistent_vomiting: "absent", vomiting_blood: "absent" }],
    ["persistent", { vomiting: "present", persistent_vomiting: "present", vomiting_blood: "absent" }],
    ["blood", { vomiting: "present", persistent_vomiting: "not_assessed", vomiting_blood: "present" }],
  ];
  const match = patterns.find(([pattern, states]) =>
    (pattern !== "blood" || rules.some(({ id }) => id === "vomiting_blood"))
      && rules.every(({ id }) => findingValue(observations[id]) === states[id]));
  if (match) return match[0];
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
  const saving = useRef(null);
  const editVersion = useRef(0);
  const draft = useRef(null);
  draft.current = { form, dirty };
  const savedCallback = useRef(onSaved);
  savedCallback.current = onSaved;
  const [reload, setReload] = useState(0);
  const previousReload = useRef(reload);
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
    const request = { version: editVersion.current, measurementEdits: new Set() };
    saving.current = request;
    setBusy(true); setError(""); setSaved(false);
    try {
      const allowed = new Set([...chart.measurement_fields, ...chart.rules.map(r => r.id)]);
      const submitted = { ...form, observations: Object.fromEntries(Object.entries(form.observations).filter(([k]) => allowed.has(k))) };
      const result = await api.saveMtsChecklist(uid, submitted);
      if (loadedUid.current !== uid) return false;
      const acknowledged = { ...result.checklist, expected_revision: result.revision };
      setData(current => {
        const source = { ...current.sourceObservations };
        for (const id of current.catalog.model_measurement_fields || []) {
          const observation = acknowledged.observations[id];
          if (observation?.state === "assessed") source[id] = { ...observation, state: "recorded", note: "" };
          if (observation?.state === "unavailable") delete source[id];
        }
        return { ...current, sourceObservations: source };
      });
      if (editVersion.current !== request.version) {
        setForm(current => ({
          ...current, expected_revision: acknowledged.expected_revision,
          expected_observations_at: acknowledged.expected_observations_at,
          reassessed_measurements: (current.reassessed_measurements || []).filter(id =>
            request.measurementEdits.has(id) || !submitted.reassessed_measurements?.includes(id)),
        }));
        return false;
      }
      setDirty(false); setAutoSavePending(false); setError("");
      setForm(acknowledged); setSaved(result);
      if (result.status !== "unchanged" || result.assessment_required) savedCallback.current?.(uid, result, reassess);
      return true;
    } catch (e) {
      setError(typeof e.detail === "string" ? e.detail : e.message);
      return false;
    } finally {
      saving.current = null;
      setBusy(false);
    }
  }, [canSave, chart, form, uid]);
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
    const reset = loadedUid.current !== uid || previousReload.current !== reload;
    previousReload.current = reload;
    const conflict = () => setError("Recorded observations changed while you were editing. Reload before saving.");
    const olderThanDraft = (time, current) => {
      const latest = Date.parse(current?.expected_observations_at || "");
      const incoming = Date.parse(time || "");
      return Number.isFinite(latest) && (!Number.isFinite(incoming) || incoming < latest);
    };
    if (!reset && draft.current.form) {
      const { form: current, dirty: hasEdits } = draft.current;
      const state = c?.workflow_state;
      if (olderThanDraft(state?.latest_triage_updates_at, current) || saving.current) return;
      const sameRevision = (state?.mts_checklist_revision ?? null) === (current.expected_revision ?? null)
        && (state?.latest_triage_updates_at ?? null) === (current.expected_observations_at ?? null);
      if (sameRevision) return;
      if (hasEdits) { conflict(); return; }
    }
    if (reset) {
      loadedUid.current = uid;
      setDirty(false); setAutoSavePending(false); setEditingMeasurement(false);
      setData(null); setForm(null); setError(""); setSaved(false); setMeasurementText({});
    }
    if (!uid) return () => { active = false; };
    api.mtsChecklist(uid).then(d => {
      if (!active) return;
      if (!reset && draft.current.form) {
        const { form: current, dirty: hasEdits } = draft.current;
        if (olderThanDraft(d.observations_at, current)) return;
        const sameRevision = (d.revision ?? null) === (current.expected_revision ?? null)
          && (d.observations_at ?? null) === (current.expected_observations_at ?? null);
        // Acknowledge this editor's save without replacing its controls or newer draft.
        if (sameRevision) return;
        if (saving.current) return;
        if (hasEdits) { conflict(); return; }
        setSaved(false); setMeasurementText({});
      }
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
    editVersion.current += 1;
    setDirty(true); setSaved(false); setForm(update);
    if (autoSave) setAutoSavePending(true);
  };
  const setObservation = (key, value) => {
    if (key in data.catalog.measurements) saving.current?.measurementEdits.add(key);
    editForm(f => ({ ...f, observations: { ...f.observations, [key]: value },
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
  const vomitingRules = questions.filter(rule => vomitingDiscriminators.includes(rule.id));
  const firstVomitingQuestion = vomitingRules[0];
  const currentVomiting = form.vomiting_pattern || recordedVomiting(form.observations, vomitingRules);
  const groupedDeformity = questions.some(({ id }) => id === "gross_deformity")
    && questions.some(({ id }) => id === "deformity");
  const groups = findingGroups.map(group => compactGroup(group, questions, form.observations)).filter(Boolean);
  const groupsByRule = new Map(groups.flatMap(group => group.rules.map(rule => [rule.id, group])));
  const modelFields = data.catalog.model_measurement_fields || chart?.measurement_fields;
  const modelMeasurements = (chart?.measurement_fields || []).filter(key => modelFields.includes(key));
  const contextMeasurements = (chart?.measurement_fields || []).filter(key => !modelFields.includes(key));
  const disabled = !canEdit;
  const evidence = !dirty && (!assessment?.case_uid || assessment.case_uid === uid)
    ? assessment?.discriminator_evidence : null;
  const readingCard = (key, observation = unknown(), showLabel = true) => {
    const definition = data.catalog.measurements[key];
    const hasReading = ["assessed", "recorded", "source_recorded"].includes(observation.state)
      && Number.isFinite(observation.value);
    let safety = hasReading ? readingSafety(key, observation.value, definition.unit, evidence)
      : { tone: "neutral", label: otherFindingOptions.find(([state]) => state === observation.state)?.[1] || "Reading needed" };
    if (hasReading && ["dbp", "pain"].includes(key) && safety.tone === "neutral") safety = { ...safety, label: "" };
    return <VitalReading label={definition.label} unit={definition.unit} showLabel={showLabel}
      value={hasReading ? formatReading(observation.value, key, evidence) : "—"} safety={safety}
      caption={dirty && observation.state === "assessed" ? "Draft reading · not saved"
        : observation.state === "source_recorded" ? "Source recorded reading" : "Recorded reading"} />;
  };
  const renderFinding = rule => {
    const observation = form.observations[rule.id] || unknown();
    const label = {
      recent_mild_pain: "Pain in the last 7 days",
      [vomitingHistoryId]: "Previous episode of vomiting blood (last 24 hours)",
      acute_onset_after_injury: "Symptoms started immediately after an injury in the last 24 hours",
    }[rule.id] || rule.label;
    return <fieldset key={rule.id} style={questionFrame}>
      <legend style={legendStyle}>{label}</legend>
      <AnswerChoices question={label} options={findingOptions} current={findingValue(observation)} disabled={disabled}
        onChoose={status => setObservation(rule.id, nextFinding(observation, status))} />
      <PriorFindingStatus observation={observation} />
    </fieldset>;
  };
  const renderDeformity = () => {
    const gross = findingValue(form.observations.gross_deformity);
    const deformity = findingValue(form.observations.deformity);
    const current = gross === "present" && deformity === "present" ? "gross"
      : deformityGrades.find(([, , grossState, deformityState]) => gross === grossState && deformity === deformityState)?.[0];
    return <fieldset key="deformity-grade" style={questionFrame}>
      <legend style={legendStyle}>Deformity</legend>
      <AnswerChoices question="Deformity" options={deformityGrades} current={current} disabled={disabled}
        onChoose={value => {
          const [, , grossState, deformityState] = deformityGrades.find(([grade]) => grade === value);
          editForm(f => ({ ...f, observations: {
            ...f.observations,
            gross_deformity: nextFinding(f.observations.gross_deformity, grossState),
            deformity: nextFinding(f.observations.deformity, deformityState),
          } }), true);
        }} />
      {current === undefined && <div style={priorStatusStyle}>Confirm deformity grade.</div>}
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
    return <fieldset key="vomiting" style={questionFrame}>
      <legend style={legendStyle}>Vomiting</legend>
      <AnswerChoices question="Vomiting" options={options} current={currentVomiting} disabled={disabled} onChoose={choose} />
      {currentVomiting === "blood" && !coversBlood && (
        <div role="status" style={{ color: T.red, fontSize: 12, marginTop: 4 }}>
          Vomiting with blood is not covered by this flowchart. Check the flowchart selection or escalate if needed.
        </div>
      )}
    </fieldset>;
  };
  const renderGroup = group => {
    const choose = value => {
      const choice = group.choices.find(option => option.value === value);
      editForm(f => ({ ...f, observations: { ...f.observations, ...Object.fromEntries(group.rules.map(rule => [
        rule.id, nextFinding(f.observations[rule.id], choice ? (choice.present.includes(rule.id) ? "present" : "absent") : value),
      ])) } }), true);
    };
    return <fieldset key={group.label} style={questionFrame}>
      <legend style={legendStyle}>{group.label}</legend>
      <AnswerChoices question={group.label} options={[...group.choices.map(({ value, label }) => [value, label]), ...otherFindingOptions]}
        current={group.current} disabled={disabled} onChoose={choose} />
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
      {!boolean && <div style={{ margin: "6px 0 8px" }}>{readingCard(key, observation, false)}</div>}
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
          style={{ ...control, width: 125, minHeight: 42, boxSizing: "border-box", fontFamily: T.mono, fontSize: 22, fontWeight: 700, color: T.ink }}
          onChange={e => {
            const value = e.target.value;
            setMeasurementText(values => ({ ...values, [key]: value }));
            setObservation(key, { ...observation, value: parseReading(value) });
          }} />
        <span style={{ fontSize: 12 }}>{unit}</span>
        {recorded && observation.value == null && <small style={{ color: T.slate }}>Recorded: {displayReading(recorded.value)} {unit}</small>}
        {Number.isFinite(observation.value) && <button type="button" aria-label={`Repeat ${definition.label}`}
          aria-pressed={repeat} disabled={disabled} style={{ ...control, fontSize: 12, marginLeft: 4 }}
          onClick={() => {
            saving.current?.measurementEdits.add(key);
            editForm(f => ({ ...f, reassessed_measurements: repeat
              ? (f.reassessed_measurements || []).filter(field => field !== key)
              : [...new Set([...(f.reassessed_measurements || []), key])] }), true);
          }}>Repeat reading{repeat && " ✓"}</button>}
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
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 220px), 1fr))", gap: 10 }}>
        {["heartrate", "sbp", "dbp", "o2sat", "resprate", "temperature", "pain"].filter(key => data.catalog.measurements[key])
          .map(key => <React.Fragment key={key}>{readingCard(key, form.observations[key])}</React.Fragment>)}
      </div>
    </>}
    {chart && <>
      <div style={{ margin: "8px 0" }}><button type="button" aria-label="Confirm selected flowchart for this presentation"
        aria-pressed={form.flowchart_confirmed} disabled={disabled || busy}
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
        {checklistDisplayOrder(questions).map(rule => {
          if (groupedDeformity && rule.id === "gross_deformity") return renderDeformity();
          if (groupedDeformity && rule.id === "deformity") return null;
          if (currentVomiting !== undefined && vomitingDiscriminators.includes(rule.id)) {
            return rule === firstVomitingQuestion ? renderVomiting() : null;
          }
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
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 250px), 1fr))", gap: "10px 14px" }}>
          {modelMeasurements.map(renderMeasurement)}
        </div>
      </details>}
      <details style={{ marginTop: 10 }}><summary>Checklist notes{form.notes ? " · recorded" : ""}</summary><textarea aria-label="MTS contextual observations" style={{ ...control, width: "100%", boxSizing: "border-box" }} rows={2} value={form.notes} disabled={!canEdit || busy} maxLength={2000} onChange={e => editForm(f => ({ ...f, notes: e.target.value }))} /></details>
    </>}
  </section>;
}
