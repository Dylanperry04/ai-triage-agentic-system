import React, { useState, useEffect, useImperativeHandle, useMemo, useRef } from "react";
import { CheckCircle2, ArrowUpRight, Ambulance, Footprints, Sparkles, UploadCloud, FileText, Trash2, Undo2 } from "lucide-react";
import { T, MTS, catOf, priorityFromCategory, toC, patientLabel, encounterLabel, patientWithEncounter, acuityLabel } from "../theme.js";
import { Card, Btn, Eyebrow, ConfBar, Modal, Pill, Spinner, EmptyState, ErrorNote } from "../atoms.jsx";
import { api, decisions } from "../api.js";
import DiscriminatorEvidence from "../DiscriminatorEvidence.jsx";
import MTSChecklist from "../MTSChecklist.jsx";
import { PredictionCategoryField, useCaseIntakeOptions } from "../CaseIntake.jsx";
import PendingDiscriminators, { mtsStatusLabel } from "../MTSChecklistStatus.jsx";
import { InformationRequestFields, pendingInformation, RequestedInformation, RequestedInformationFields } from "../RequestedInformation.jsx";

const QUEUE_STATES = new Set(["new_unreviewed", "request_more_info"]);
const DECIDED_REVIEW = new Set(["accepted_as_presented", "overridden", "uncertain"]);
export const isQueueRow = (c) => {
  const ws = c.workflow_state || {};
  const cs = String(ws.case_status || "").toLowerCase();
  if (!Object.keys(ws).length) return true;
  // Legacy rows written before the backend stamped case_status on decisions:
  // a recorded review decision means the case is on the review board, not in
  // the triage queue, even when case_status is empty.
  if (cs === "" && DECIDED_REVIEW.has(String(ws.review_status || "").toLowerCase())) return false;
  return QUEUE_STATES.has(cs) || cs === "" || cs === "reopened";
};
const CLOSED_CASE_STATES = new Set(["discharged", "closed", "case_closed"]);
export const isObservationRow = (c) => {
  const ws = c.workflow_state || {};
  const cs = String(ws.case_status || "").toLowerCase();
  return !CLOSED_CASE_STATES.has(cs) && !ws.discharged_at && !ws.notifications_suppressed;
};

/* request_more_info means information was REQUESTED; only after a followup is
   recorded (information_response_received_at) has it actually been supplied. */
const infoState = (c) => {
  const ws = c.workflow_state || {};
  if (!ws.request_timestamp && String(ws.case_status || "").toLowerCase() !== "request_more_info") return null;
  return ws.information_response_received_at ? "reassessed" : "requested";
};
const hasActiveEscalation = c => ["requested", "pending", "confirmed"].includes(
  String(c?.workflow_state?.escalation_status || c?.workflow_state?.escalation_state || "").toLowerCase()
) || c?.workflow_state?.case_status === "escalation_requested";

function QueueCard({ c, selected, onClick, prio }) {
  const cat = catOf(prio);
  const info = infoState(c);
  const patient = patientLabel(c);
  const encounter = encounterLabel(c);
  return (
    <div onClick={onClick} role="button" tabIndex={0} aria-label={`Open ${patientWithEncounter(c)}`}
      onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onClick(); } }}
      className="clickable" style={{ background: selected ? T.green50 : T.surface, borderTop: `1px solid ${selected ? T.green500 : T.borderSoft}`, borderRight: `1px solid ${selected ? T.green500 : T.borderSoft}`, borderBottom: `1px solid ${selected ? T.green500 : T.borderSoft}`, borderLeft: `5px solid ${cat.colour}`, borderRadius: 12, padding: "9px 11px", marginBottom: 7, boxShadow: selected ? "0 4px 14px rgba(2,89,76,0.14)" : "0 1px 5px rgba(33,43,50,0.08)" }}>
      <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-start", gap: 2 }}>
        <span style={{ fontSize: 13.5, fontWeight: 800, color: T.ink, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{patient}</span>
        {encounter && encounter !== patient && <span style={{ fontFamily: T.mono, fontSize: 12, fontWeight: 700, color: T.slate, whiteSpace: "nowrap" }}>{encounter}</span>}
      </div>
      <div style={{ fontSize: 14, fontWeight: 700, marginTop: 5, lineHeight: 1.35, textTransform: "capitalize", color: T.ink }}>{c.triage?.chiefcomplaint || "Chief complaint withheld for this role"}</div>
      <div style={{ display: "flex", gap: 8, marginTop: 8, fontSize: 12.5, color: T.slate, alignItems: "center", flexWrap: "wrap" }}>
        {c.demographics?.gender && <span>{c.demographics.gender}</span>}
        {c.demographics?.arrival_transport && <span style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>{String(c.demographics.arrival_transport).includes("AMB") ? <Ambulance size={12} /> : <Footprints size={12} />}{String(c.demographics.arrival_transport).toLowerCase()}</span>}
        {info === "requested" && <Pill colour="#8A4B00" bg={T.yellow50} border="#EEDD9A">INFO REQUESTED</Pill>}
        {info === "reassessed" && <Pill colour={T.green900} bg={T.green50} border="#CBEADF">REASSESSED</Pill>}
        {prio && <span style={{ marginLeft: "auto", fontFamily: T.mono, fontWeight: 800, color: cat.colour }}>{acuityLabel(prio)}</span>}
      </div>
    </div>
  );
}

export function CaseDetail({ c, permissions, onChecklistStateChange, onGeneralObservations, onChecklistSaved, assessment, checklistActions, observationBusy, pauseChecklistAutoSave }) {
  if (!c) return <EmptyState>Select a patient from the queue to begin triage.</EmptyState>;
  const t = c.triage || {}; const d = c.demographics || {};
  const ws = c.workflow_state || {};
  const tempC = toC(t.temperature, t.temperature_unit);
  const info = infoState(c);
  const encounter = encounterLabel(c);
  return (
    <div className="fade-up" key={c.case_uid} style={{ padding: "4px 2px" }}>
      <div className="triage-case-heading" style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 16, flexWrap: "wrap" }}>
        <div>
          <div style={{ fontSize: 21, fontWeight: 800, lineHeight: 1.2 }}>{patientLabel(c)}</div>
          <div style={{ fontSize: 16, color: T.ink, marginTop: 5, lineHeight: 1.35, textTransform: "capitalize", fontWeight: 700 }}>{t.chiefcomplaint || "Clinical presentation"}</div>
          {encounter && <div style={{ fontSize: 13.5, color: T.slate, marginTop: 6, fontFamily: T.mono, fontWeight: 700 }}>{encounter}</div>}
        </div>
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
          {t.age != null && <Pill>{Math.round(Number(t.age))} years</Pill>}
          {d.gender && <Pill>{d.gender === "F" ? "Female" : d.gender === "M" ? "Male" : d.gender}</Pill>}
          {d.arrival_transport && <Pill>{String(d.arrival_transport).toLowerCase()}</Pill>}
          {tempC != null && tempC >= 38 && <Pill colour="#8A4B00" bg={T.yellow50} border="#EEDD9A">● FEBRILE</Pill>}
        </div>
      </div>
      {c.record_origin === "staff_entered" && <div style={{ marginTop: 6, fontSize: 12, color: T.slate }}>Staff-entered case</div>}
      {c.record_origin === "preloaded" && <div style={{ marginTop: 6, fontSize: 12, color: T.slate }}>Preloaded case</div>}
      <RequestedInformation state={ws} onRespond={onGeneralObservations} disabled={observationBusy} />
      <MTSChecklist key={c.case_uid} c={c} permissions={permissions} onSaved={onChecklistSaved} assessment={assessment} onStateChange={onChecklistStateChange} onGeneralObservations={info === "requested" && pendingInformation(ws).length ? undefined : onGeneralObservations} checklistActions={checklistActions} pauseAutoSave={pauseChecklistAutoSave} />
      {ws.supporting_information?.note && <details style={{ marginTop: 10, fontSize: 13 }}>
        <summary>Latest test results or supporting information</summary>
        <p style={{ whiteSpace: "pre-wrap" }}>{ws.supporting_information.note}</p>
      </details>}
      {ws.latest_triage_updates_at && <div style={{ fontSize: 12, color: T.slate, marginTop: 8 }}>
        Observations updated {String(ws.latest_triage_updates_at).replace("T", " ").slice(0, 16)} UTC
      </div>}
    </div>
  );
}

const probability = (value) => typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 1 ? value : null;
const findingLabel = (trace, id) => trace?.executed_rules?.find(rule => rule.id === id)?.label || id?.replaceAll("_", " ");
const lessUrgentChartAcuity = (assessment) => {
  const trace = assessment?.mts_assessment;
  const recommendation = priorityFromCategory(assessment?.final_category ?? assessment?.predicted_acuity);
  return trace?.assessment_complete && Number.isInteger(trace.priority) && recommendation != null
    && trace.priority > recommendation ? trace.priority : null;
};

export function AdvisoryPanel({ c, assessment, loading, loadingLabel, error, onAccept, onOverride, onEscalate, onRequestInfo, onRetry, canRunAssessment, canAccept, canOverride, canEscalate, canRequestInfo, workflowRunId, checklistDirty = false, decisionPending = false }) {
  if (!c) return null;
  if (loading) return (
    <Card style={{ padding: 16 }}>
      <Eyebrow>Triage recommendation</Eyebrow>
      <div style={{ display: "flex", alignItems: "center", gap: 12, marginTop: 12 }}>
        <Spinner />
        <div style={{ fontSize: 13.5, color: T.slate, lineHeight: 1.45 }}>{loadingLabel || "Preparing the acuity estimate..."}</div>
      </div>
    </Card>
  );
  if (error) return (
    <Card style={{ padding: 16 }}>
      <Eyebrow style={{ marginBottom: 10 }}>Triage recommendation</Eyebrow>
      <ErrorNote>Assessment unavailable: {error}</ErrorNote>
      {canRunAssessment && <Btn kind="quiet" disabled={checklistDirty} style={{ width: "100%", marginTop: 10 }} onClick={() => onRetry(false)}>Try assessment again</Btn>}
    </Card>
  );
  if (!assessment) return (
    <Card style={{ padding: 16 }}>
      <Eyebrow>Triage recommendation</Eyebrow>
      <div style={{ fontSize: 13, color: T.slate, lineHeight: 1.5, marginTop: 8 }}>No estimate has been calculated for this patient yet.</div>
    </Card>
  );
  const prio = priorityFromCategory(assessment.final_category ?? assessment.predicted_acuity);
  const cat = catOf(prio);
  const mlDown = !assessment.ml_prediction_available;
  const probs = mlDown ? null : assessment.class_probabilities || assessment.mimic_acuity_probabilities || null;
  // A policy or safety override can change the displayed class. The modal
  // confidence must never be relabelled as that new class's probability.
  const conf = prio == null || mlDown ? null : probability(assessment.assigned_acuity_probability)
    ?? probability(probs?.[prio])
    ?? (assessment.argmax_acuity === prio ? probability(assessment.top_class_confidence ?? assessment.confidence) : null);
  const anyDecision = canAccept || canOverride || canEscalate || canRequestInfo;
  const trace = assessment.mts_assessment;
  const pathway = assessment.discriminator_evidence?.pathway;
  const mtsRaised = pathway?.kind === "structured_mts" ? pathway.affects_displayed_acuity : trace?.escalation_applied;
  const beforeMts = pathway?.kind === "structured_mts" ? pathway.advisory_before : trace?.advisory_before_mts;
  const checklistSummary = assessment.mts_checklist_summary;
  const chartAcuity = lessUrgentChartAcuity(assessment);
  return (
    <div className="fade-up" key={c.case_uid}>
      <Card style={{ overflow: "hidden" }}>
        <div style={{ height: 5, background: cat.colour }} />
        <div style={{ padding: 16 }}>
          <Eyebrow>Triage recommendation</Eyebrow>
          <div style={{ display: "flex", alignItems: "center", gap: 12, marginTop: 10 }}>
            <div style={{ width: 52, height: 52, borderRadius: 12, background: cat.colour, color: cat.text, display: "flex", alignItems: "center", justifyContent: "center", fontFamily: T.mono, fontSize: 26, fontWeight: 700 }}>{prio ?? "—"}</div>
            <div>
              <div style={{ fontSize: 16.5, fontWeight: 700 }}>{cat.name}</div>
              <div style={{ fontSize: 12.5, color: T.slate }}>{prio ? `Target to first physician contact: ${MTS[prio].target}` : "No acuity assigned"}</div>
            </div>
          </div>
          <div role="status" style={{ fontSize: 12.5, marginTop: 10 }}>
            {(trace?.selected_flowchart?.label || checklistSummary?.flowchart_label) && <div>
              <b>{trace?.selected_flowchart?.label || checklistSummary.flowchart_label}</b>{checklistSummary?.confirm_flowchart && " · confirmation pending"}
            </div>}
            {checklistSummary ? mtsStatusLabel(checklistSummary) : trace?.assessment_complete ? "MTS checklist complete" : "MTS checklist pending input"}
            {trace?.determining_discriminator && <div>Determining finding: {findingLabel(trace, trace.determining_discriminator)}</div>}
            {!trace?.assessment_complete && trace?.earliest_known_match && <div>Earliest known match: {findingLabel(trace, trace.earliest_known_match)}</div>}
            {checklistDirty && <b style={{ display: "block", color: T.red }}>Checklist changes pending. Confirm acuity after reassessment.</b>}
          </div>
          {chartAcuity && <div style={{ marginTop: 8, fontSize: 12.5 }}><b>Flowchart result</b> · {acuityLabel(chartAcuity)}</div>}
          {prio == null && <p style={{ margin: "9px 0 0", fontSize: 12.5, color: T.slate }}>
            Check the observations and MTS checklist.
            {canOverride && workflowRunId && !checklistDirty && !decisionPending && " Use Assign acuity to record your decision."}
          </p>}
          {mtsRaised && <div style={{ marginTop: 8, fontSize: 12.5 }}>MTS findings {beforeMts == null ? `set the advisory to ${acuityLabel(prio)}` : `raised the advisory from ${acuityLabel(beforeMts)} to ${acuityLabel(prio)}`}.</div>}
          {(mlDown || probs) && (
            <details style={{ marginTop: 14 }}>
              <summary style={{ cursor: "pointer", fontWeight: 700, fontSize: 12.5 }}>Model details</summary>
              {mlDown ? <>
                <div style={{ marginTop: 7, fontSize: 12.5, color: T.slate }}>
                  Model estimate unavailable.
                  {assessment.prediction_input_guidance && <div>{assessment.prediction_input_guidance}</div>}
                </div>
                {!assessment.prediction_input_guidance && canRunAssessment && onRetry && (
                  <Btn kind="quiet" disabled={checklistDirty || decisionPending} style={{ display: "block", marginTop: 8 }} onClick={() => onRetry(true)}>Retry prediction</Btn>
                )}
              </> : <>
                {assessment.ml_predicted_acuity && <div style={{ fontSize: 12.5, marginTop: 7 }}>Model estimate · {acuityLabel(assessment.ml_predicted_acuity)}</div>}
                {conf != null && <div><Eyebrow>Probability of {acuityLabel(prio)}</Eyebrow><span>{(conf * 100).toFixed(1)}%</span></div>}
                <Eyebrow>Model-estimated probabilities</Eyebrow>
                <div style={{ marginTop: 8, display: "flex", flexDirection: "column", gap: 7 }}>
                  {Object.entries(probs).filter(([k, p]) => /^[1-5]$/.test(k) && probability(p) != null).sort((a, b) => Number(a[0]) - Number(b[0])).map(([k, p]) => {
                    const kp = priorityFromCategory(k); const km = catOf(kp);
                    return (
                      <div key={k}>
                        <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12, marginBottom: 3 }}>
                          <span style={{ color: T.ink }}>{acuityLabel(kp ?? k)} · {km.name}</span>
                          <span style={{ fontFamily: T.mono, color: T.slate }}>{(Number(p) * 100).toFixed(1)}%</span>
                        </div>
                        <div style={{ height: 5, background: "#EAEEF0", borderRadius: 4 }}><div style={{ width: `${Math.min(100, Number(p) * 100)}%`, height: "100%", background: km.colour, borderRadius: 4 }} /></div>
                      </div>
                    );
                  })}
                </div>
              </>}
            </details>
          )}
        </div>
      </Card>
      {anyDecision && (
        <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 12 }}>
          {canAccept && <Btn kind="dark" onClick={onAccept} style={{ padding: "8px 10px", fontSize: 12.5 }} disabled={!prio || !workflowRunId || checklistDirty || decisionPending}><CheckCircle2 size={13} style={{ verticalAlign: -3, marginRight: 6 }} />{prio ? `Confirm ${acuityLabel(prio)}` : "Confirm acuity"}</Btn>}
          {(canOverride || canEscalate) && <div style={{ display: "grid", gridTemplateColumns: canOverride && canEscalate ? "1fr 1fr" : "1fr", gap: 8 }}>
            {canOverride && <Btn kind="quiet" disabled={!workflowRunId || checklistDirty || decisionPending} onClick={onOverride} style={{ padding: "7px 9px", fontSize: 12.5 }}>{chartAcuity ? "Use flowchart acuity…" : prio ? "Override…" : "Assign acuity…"}</Btn>}
            {canEscalate && <Btn kind="quiet" disabled={!workflowRunId || decisionPending} onClick={onEscalate} style={{ padding: "7px 9px", fontSize: 12.5 }}><ArrowUpRight size={13} style={{ verticalAlign: -2, marginRight: 5 }} />Escalate…</Btn>}
          </div>}
          {canRequestInfo && <Btn kind="quiet" disabled={!workflowRunId || decisionPending} onClick={onRequestInfo} style={{ padding: "7px 9px", fontSize: 12.5 }}><Undo2 size={13} style={{ verticalAlign: -2, marginRight: 6 }} />Request more information…</Btn>}
        </div>
      )}
      <DiscriminatorEvidence evidence={assessment.discriminator_evidence} />
    </div>
  );
}

/* Reassessment / requested-information form. Record temperature in Celsius.
   The server converts it to the model's units when calculating an estimate. */
// Minimums mirror the backend allow-list (app/api/case_routes.py
// _ALLOWED_FOLLOWUP_VITALS): a perfusing vital of 0 is missing/erroneous data,
// not an observation, so the form rejects it inline instead of surfacing a 422.
// Pain 0 (no pain) stays valid.
const REASSESS_FIELDS = [
  { key: "heartrate", label: "Heart rate", unit: "bpm", min: 10, max: 350 },
  { key: "resprate", label: "Resp rate", unit: "/min", min: 2, max: 120 },
  { key: "o2sat", label: "SpO₂", unit: "%", min: 20, max: 100 },
  { key: "sbp", label: "Systolic BP", unit: "mmHg", min: 20, max: 400 },
  { key: "dbp", label: "Diastolic BP", unit: "mmHg", min: 10, max: 300 },
  { key: "temperature", label: "Temperature", unit: "°C", min: 10, max: 46.1 },
  { key: "pain", label: "Pain", unit: "/10", min: 0, max: 10 },
];

export function ReassessModal({ c, onClose, onDone, onSaved, onReload, toast, allowVitals = true, allowSupportingFiles = false }) {
  const [vals, setVals] = useState({});
  const [complaint, setComplaint] = useState("");
  const previousCategory = c.triage?.model_complaint_category || "";
  const [modelComplaintCategory, setModelComplaintCategory] = useState(previousCategory);
  const intakeOptions = useCaseIntakeOptions();
  const [context, setContext] = useState("");
  const [responseDrafts, setResponseDrafts] = useState({});
  const [scanFiles, setScanFiles] = useState([]);
  const completedUploads = useRef(new WeakMap());
  const supportingInput = useRef(null);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);
  const [submitError, setSubmitError] = useState("");
  const [sourceConflict, setSourceConflict] = useState(false);
  const saving = useRef(false);
  const observationsAt = useRef(c.workflow_state?.latest_triage_updates_at ?? null);
  const ws = c.workflow_state || {};
  const requestAt = useRef(ws.request_timestamp ?? null);
  const requestFieldsAtOpen = useRef(pendingInformation(ws));
  const requestedFields = requestFieldsAtOpen.current;
  const informationResponses = requestedFields.flatMap((field) => {
    const draft = responseDrafts[field];
    return draft?.status ? [{ field, status: draft.status, note: draft.note.trim() }] : [];
  });
  const responseMissingNote = informationResponses.some((response) => !response.note);
  const showVitals = allowVitals || requestedFields.some((field) =>
    field === "Repeat vital signs" || field === "Pain reassessment after analgesia");

  const updatedVitals = Object.fromEntries(REASSESS_FIELDS.flatMap(({ key }) => {
    const raw = vals[key]?.trim();
    if (!raw) return [];
    const decimal = raw.replace(",", ".");
    return [[key, /^(?:\d+(?:\.\d*)?|\.\d+)$/.test(decimal) ? Number(decimal) : NaN]];
  }));
  const problems = REASSESS_FIELDS.filter(({ key, min, max }) => {
    const value = updatedVitals[key];
    return key in updatedVitals && (!Number.isFinite(value) || value < min || value > max);
  });
  const filled = Object.keys(updatedVitals).length > 0 || complaint.trim()
    || modelComplaintCategory !== previousCategory || context.trim() || scanFiles.length > 0 || informationResponses.length > 0;

  const addFiles = (fileList) => {
    const incoming = Array.from(fileList || []);
    if (!incoming.length) return;
    const accepted = [];
    let rejected = false;
    for (const file of incoming) {
      if (file.size > 50 * 1024 * 1024) { rejected = true; continue; }
      accepted.push(file);
    }
    setScanFiles((prev) => [...prev, ...accepted].slice(0, 5));
    if (rejected) toast("File too large", "Supporting files must be 50MB or smaller.", "err");
    if (scanFiles.length + accepted.length > 5) toast("Upload limit reached", "Attach up to 5 supporting files per reassessment.", "warn");
  };

  const removeFile = (idx) => {
    setScanFiles((prev) => prev.filter((_, i) => i !== idx));
  };

  const submit = async () => {
    if (saving.current || sourceConflict || !filled || problems.length || responseMissingNote) return;
    saving.current = true;
    setSubmitError("");
    const body = { updated_vitals: updatedVitals, expected_observations_at: observationsAt.current };
    if ("temperature" in updatedVitals) body.updated_temperature_unit = "C";
    if (complaint.trim()) body.updated_complaint = complaint.trim();
    if (modelComplaintCategory !== previousCategory || (complaint.trim() && modelComplaintCategory)) {
      body.updated_model_complaint_category = modelComplaintCategory || null;
    }
    if (context.trim()) body.updated_context = context.trim();
    if (informationResponses.length) {
      body.information_request_at = requestAt.current;
      body.information_responses = informationResponses;
    }
    setBusy(true);
    try {
      if (scanFiles.length) {
        body.scan_uploads = [];
        for (const file of scanFiles) {
          if (!completedUploads.current.has(file)) {
            completedUploads.current.set(file, await api.uploadSupportingScan(c.case_uid, file));
          }
          body.scan_uploads.push(completedUploads.current.get(file));
        }
      }
      const r = await api.followupCase(c.case_uid, body);
      setResult(r);
      onSaved?.(r);
    } catch (e) {
      setSubmitError(e.detail || e.message || "The observations could not be saved.");
      if (e.status === 409) setSourceConflict(true);
    }
    finally { saving.current = false; setBusy(false); }
  };

  if (result) {
    const from = result.previous_acuity, to = result.new_acuity;
    const fc = catOf(from), tc = catOf(to);
    const advisoryDeteriorated = result.advisory_deteriorated ?? result.change === "escalation";
    const reassessmentTarget = result.review_target_role === "ed_doctor" ? "ED Consultant" : "Triage Nurse";
    const comparisonAvailable = result.ai_advisory_visible !== false && (from != null || to != null);
    const informationSaved = result.additional_information?.information_response_count > 0;
    const remaining = pendingInformation(result.workflow_state);
    return (
      <Modal title={`Reassessment recorded — ${patientWithEncounter(c)}`} onClose={() => onDone(result)} width={620}>
        {informationSaved && <p role="status" style={{ fontSize: 13, marginTop: 0 }}>
          {remaining.length ? `Information saved. Still pending: ${remaining.join(", ")}.` : "Requested information recorded."}
        </p>}
        {!comparisonAvailable && (
          <div style={{ fontSize: 12.5, color: T.slate, background: "#F5F7F7", border: `1px solid ${T.borderSoft}`, borderRadius: 8, padding: "9px 12px", marginBottom: 12, lineHeight: 1.5 }}>
            {result.result_summary || "The updated observations are saved with their time of entry."}
          </div>
        )}
        {comparisonAvailable && <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 14 }}>
          <span style={{ display: "inline-flex", alignItems: "center", gap: 8, background: fc.colour, color: fc.text, borderRadius: 9, padding: "8px 13px", fontWeight: 700 }}><span style={{ fontFamily: T.mono, fontSize: 17 }}>{from ?? "—"}</span> {fc.name}</span>
          <span style={{ color: T.grey500, fontWeight: 700 }}>→</span>
          <span style={{ display: "inline-flex", alignItems: "center", gap: 8, background: tc.colour, color: tc.text, borderRadius: 9, padding: "8px 13px", fontWeight: 700 }}><span style={{ fontFamily: T.mono, fontSize: 17 }}>{to ?? "—"}</span> {tc.name}</span>
        </div>}
        {comparisonAvailable && <div style={{ fontSize: 13.5, lineHeight: 1.55 }}>{result.change_summary}</div>}
        {(result.changed_vitals || []).length > 0 && (
          <div style={{ marginTop: 12 }}>
            <Eyebrow>Changed observations</Eyebrow>
            <div style={{ display: "flex", flexDirection: "column", gap: 5, marginTop: 7 }}>
              {result.changed_vitals.map((v, i) => {
                if (v.field === "temperature" && v.unit === "F") {
                  const celsius = (f) => f == null ? "—" : Number(((f - 32) * 5 / 9).toFixed(2));
                  return <div key={i} style={{ fontSize: 12.5, fontFamily: T.mono, color: T.slate }}>Temperature: {celsius(v.previous)} → {celsius(v.new)} °C</div>;
                }
                return <div key={i} style={{ fontSize: 12.5, fontFamily: T.mono, color: T.slate }}>{v.vital || v.field || v.key}: {v.previous ?? v.from ?? "—"} → {v.updated ?? v.new ?? v.to ?? "—"} {v.unit || ""}</div>;
              })}
            </div>
          </div>
        )}
        {advisoryDeteriorated && <div style={{ marginTop: 12, fontSize: 12.5, color: T.red, background: T.red50, border: "1px solid #EFC5D1", borderRadius: 8, padding: "8px 11px", lineHeight: 1.45 }}>The model advisory moved to a higher priority. The updated observations have returned to the {reassessmentTarget} for clinical review; this change does not open a new escalation automatically.</div>}
        <div style={{ display: "flex", justifyContent: "flex-end", marginTop: 16 }}>
          <Btn onClick={() => onDone(result)}>Done</Btn>
        </div>
      </Modal>
    );
  }

  return (
    <Modal title={`${requestedFields.length ? "Record requested information" : "Record observations"} — ${patientWithEncounter(c)}`} onClose={() => { if (!saving.current) onClose(); }} width={920} maxHeight="94vh">
      {submitError && <ErrorNote>{submitError}</ErrorNote>}
      <RequestedInformationFields fields={requestedFields} note={ws.information_request_note} values={responseDrafts}
        onChange={(field, value) => setResponseDrafts((previous) => ({ ...previous, [field]: value }))} />
      {showVitals && <Eyebrow style={{ marginBottom: 8 }}>Repeat measurements</Eyebrow>}
      {showVitals && <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(134px, 1fr))", gap: 10, marginBottom: 8 }}>
        {REASSESS_FIELDS.map((f) => (
          <label key={f.key} style={{ fontSize: 11, fontWeight: 700, color: T.slate, display: "flex", flexDirection: "column", gap: 4, minWidth: 0 }}>
            {f.label} <span style={{ fontWeight: 500, color: T.grey500 }}>({f.unit})</span>
            <input inputMode="decimal" value={vals[f.key] ?? ""} onChange={(e) => setVals((v) => ({ ...v, [f.key]: e.target.value }))}
              style={{ width: "100%", boxSizing: "border-box", fontFamily: T.mono, fontSize: 13.5, padding: "8px 9px", borderRadius: 8, border: `1px solid ${problems.some((p) => p.key === f.key) ? T.red : T.border}` }} />
          </label>
        ))}
      </div>}
      {problems.length > 0 && <div style={{ fontSize: 12, color: T.red, marginBottom: 8 }}>{problems.map((p) => `${p.label} must be ${p.min}–${p.max} ${p.unit}`).join(" · ")}</div>}
      <Eyebrow style={{ margin: "8px 0" }}>Updated complaint (optional)</Eyebrow>
      <input aria-label="Updated complaint" value={complaint} maxLength={240} onChange={(e) => {
        setComplaint(e.target.value);
        setModelComplaintCategory(e.target.value.trim() ? "" : previousCategory);
      }} placeholder="Only if the presenting complaint has changed" style={{ width: "100%", boxSizing: "border-box", fontFamily: T.font, fontSize: 13.5, padding: "9px 11px", borderRadius: 9, border: `1px solid ${T.border}`, marginBottom: 10 }} />
      <PredictionCategoryField value={modelComplaintCategory} onChange={setModelComplaintCategory} options={intakeOptions} />
      <Eyebrow style={{ marginBottom: 8 }}>Test results or supporting information (optional)</Eyebrow>
      <textarea aria-label="Test results or supporting information" value={context} maxLength={1000} onChange={(e) => setContext(e.target.value)} rows={2} placeholder="Record the result, units and time, or any other requested information" style={{ width: "100%", boxSizing: "border-box", fontFamily: T.font, fontSize: 13.5, padding: 10, borderRadius: 9, border: `1px solid ${T.border}`, resize: "vertical", marginBottom: 10 }} />
      {allowSupportingFiles && <>
      <Eyebrow style={{ marginBottom: 8 }}>Supporting scan or report</Eyebrow>
      <div style={{ border: `1px dashed ${T.border}`, borderRadius: 10, padding: 12, marginBottom: 12, background: "#FAFBFB" }}>
        <input ref={supportingInput} id={`supporting-upload-${c.case_uid}`} type="file" multiple accept="image/jpeg,image/png,image/tiff,image/webp,image/bmp,.heic,.heif,.dcm,.dicom,application/dicom,application/pdf" onChange={(e) => { addFiles(e.target.files); e.target.value = ""; }} style={{ display: "none" }} />
        <button type="button" onClick={() => supportingInput.current?.click()} className="clickable" style={{ display: "inline-flex", alignItems: "center", gap: 8, fontFamily: T.font, fontSize: 13.5, fontWeight: 700, color: T.green700, background: T.surface, border: `1px solid ${T.border}`, borderRadius: 9, padding: "9px 13px" }}>
          <UploadCloud size={16} /> Upload scan or document
        </button>
        {scanFiles.length > 0 && (
          <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 10 }}>
            {scanFiles.map((file, i) => (
              <div key={`${file.name}-${file.size}-${file.lastModified}-${i}`} style={{ display: "flex", alignItems: "center", gap: 8, border: `1px solid ${T.borderSoft}`, borderRadius: 8, padding: "7px 9px", background: T.surface }}>
                <FileText size={15} style={{ color: T.slate, flexShrink: 0 }} />
                <span style={{ minWidth: 0, flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", fontSize: 12.5, color: T.ink }}>{file.name}</span>
                <span style={{ fontFamily: T.mono, fontSize: 11.5, color: T.grey500, whiteSpace: "nowrap" }}>{Math.max(1, Math.round(file.size / 1024))} KB</span>
                <button type="button" aria-label={`Remove ${file.name}`} onClick={() => removeFile(i)} style={{ border: "none", background: "transparent", color: T.grey500, cursor: "pointer", padding: 2 }}>
                  <Trash2 size={14} />
                </button>
              </div>
            ))}
          </div>
        )}
      </div>
      </>}
      <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
        <Btn kind="quiet" onClick={onClose} disabled={busy}>Cancel</Btn>
        {sourceConflict ?
          <Btn onClick={onReload || onClose}>Close and reload observations</Btn> :
          <Btn disabled={!filled || problems.length > 0 || busy || responseMissingNote} onClick={submit}>{busy ? (scanFiles.length ? "Uploading & reassessing…" : "Reassessing…") : "Save & reassess"}</Btn>}
      </div>
    </Modal>
  );
}

const savedExplanationFallback = {
  NOT_CONFIGURED: "Saved assessment · AutoGen is not configured",
  DISABLED: "Saved assessment · AutoGen is disabled",
  ERROR: "Saved assessment · AutoGen unavailable",
  SAFETY_FAIL: "Saved assessment · AutoGen's response could not be verified",
};

/* Explain the exact displayed run. */
export function MultiAgentExplanation({ caseUid, assessmentKey, awaitingAssessment = false, canExplain, toast }) {
  const [state, setState] = useState("idle");   // idle | loading | done | error
  const [result, setResult] = useState(null);
  const [err, setErr] = useState(null);
  const requestVersion = useRef(0);

  // Reset when the selected case changes.
  useEffect(() => {
    requestVersion.current += 1;
    setState("idle"); setResult(null); setErr(null);
    return () => { requestVersion.current += 1; };
  }, [caseUid, assessmentKey]);

  if (!canExplain) return null;

  const run = () => {
    if (state === "loading" || awaitingAssessment) return;
    const version = ++requestVersion.current;
    setState("loading"); setErr(null); setResult(null);
    api.multiagentExplainCase(caseUid, undefined, assessmentKey)
      .then((r) => {
        if (requestVersion.current !== version) return;
        if (assessmentKey && r?.workflow_run_id !== assessmentKey) {
          setErr("The explanation does not match the displayed assessment. Reopen this case and try again.");
          setState("error");
          return;
        }
        if (!["PASS", "NOT_CONFIGURED", "SAFETY_FAIL"].includes(r?.status)) {
          setErr(r?.reason || "The explanation service did not return a usable result.");
          setState("error");
          return;
        }
        setResult(r); setState("done");
        if (r.status === "SAFETY_FAIL") toast("Explanation withheld", "The safety filter blocked the generated explanation.", "err");
      })
      .catch((e) => {
        if (requestVersion.current !== version) return;
        setErr(e.detail?.reason || e.detail || e.message); setState("error");
      });
  };

  const notConfigured = result && result.status === "NOT_CONFIGURED";
  const passed = result && result.status === "PASS";
  const explanationSource = result?.explanation_source === "recorded_evidence"
    ? savedExplanationFallback[result.generation_status] || "Based on the saved assessment"
    : result?.explanation_source === "autogen_verified_evidence" ? "AutoGen · saved assessment"
    : "AutoGen explanation";

  return (
    <Card style={{ marginTop: 12, padding: 12 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 4 }}>
        <Sparkles size={15} style={{ color: T.green700 }} />
        <div style={{ fontSize: 13.5, fontWeight: 700 }}>Decision explanation</div>
      </div>

      {state === "idle" && (
        <Btn kind="quiet" disabled={awaitingAssessment} style={{ width: "100%" }} onClick={run}>Explain this decision</Btn>
      )}

      {state === "loading" && (
        <div style={{ display: "flex", alignItems: "center", gap: 10, color: T.slate, fontSize: 12.5, padding: "6px 0" }}>
          <Spinner /> Loading the explanation…
        </div>
      )}

      {state === "error" && (
        <>
          <ErrorNote>Explanation unavailable: {String(err)}</ErrorNote>
          <Btn kind="quiet" style={{ width: "100%", marginTop: 8 }} onClick={run}>Try again</Btn>
        </>
      )}

      {notConfigured && (
        <div style={{ fontSize: 12.5, color: "#8A4B00", background: T.yellow50, border: "1px solid #EEDD9A", borderRadius: 8, padding: "9px 11px", lineHeight: 1.5 }}>
          The multi-agent explanation service is not configured in this environment (no Azure OpenAI connection), so no narrative was generated. The deterministic model and rules evidence above is unchanged and remains the basis for review.
        </div>
      )}

      {passed && <>
        <p style={{ fontSize: 12, color: T.slate }}>{explanationSource}</p>
        <p style={{ margin: 0, fontSize: 13, color: T.ink, lineHeight: 1.6, background: T.green50, border: "1px solid #CBEADF", borderRadius: 9, padding: "11px 13px" }}>{result.final_explanation}</p>
        <PendingDiscriminators summary={result.mts_checklist_summary} />
        <Btn kind="ghost" style={{ width: "100%", marginTop: 10, fontSize: 12 }} onClick={run}>Run again</Btn>
      </>}

      {result && result.status === "SAFETY_FAIL" && (
        <div style={{ fontSize: 12.5, color: T.red, background: T.red50, border: "1px solid #EFC5D1", borderRadius: 8, padding: "9px 11px", lineHeight: 1.5 }}>
          The generated explanation was withheld by the safety filter. The recorded decision evidence is available above.
        </div>
      )}
    </Card>
  );
}

export default function Triage({ cases, casesError, casesLoading = false, refresh, selectedUid, setSelectedUid, query, searchActive, searchBusy, toast, onDecision, onNewCase, permissions = [], canExplainAcuity, canAttachSupportingFiles, presentation, serverTotal, hasMore, onLoadMore, loadingMore, navigationGuard }) {
  const [assessments, setAssessments] = useState({});
  const [checklistState, setChecklistState] = useState({ dirty: false, hasChart: false });
  const [assessState, setAssessState] = useState({});
  const [detail, setDetail] = useState(null);
  const [modal, setModal] = useState(null);
  const [dialogAssessment, setDialogAssessment] = useState(null);
  const [decisionPending, setDecisionPending] = useState(false);
  const [pendingNavigation, setPendingNavigation] = useState(null);
  const checklistActions = useRef(null);
  const [ovCat, setOvCat] = useState(null);
  const [reason, setReason] = useState("");
  const [infoFields, setInfoFields] = useState([]);
  const [visibleCount, setVisibleCount] = useState(30);
  const busyRef = useRef(false);
  const assessmentRequests = useRef({});
  const observedRevisions = useRef({});
  const openedAssessmentCase = useRef(null);
  const detailRequest = useRef(0);
  const selectedUidRef = useRef(selectedUid);
  selectedUidRef.current = selectedUid;
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; assessmentRequests.current = {}; openedAssessmentCase.current = null; detailRequest.current += 1; };
  }, []);
  const permissionSet = useMemo(() => new Set(permissions), [permissions]);
  const canRunAssessment = permissionSet.has("can_run_triage_assessment");
  const canAccept = permissionSet.has("can_accept_acuity");
  const canOverride = permissionSet.has("can_override_acuity");
  const canRequestInfo = permissionSet.has("can_request_information");
  const canEscalate = permissionSet.has("can_escalate_case");
  const canUpdateVitals = permissionSet.has("can_update_vitals") || permissionSet.has("can_record_vitals") || permissionSet.has("can_provide_requested_information");
  const requestNavigation = (navigate, discardLabel = "Discard and leave", sameViewCaseUid = null) => {
    if ((checklistState.dirty || checklistState.busy) && (!sameViewCaseUid || sameViewCaseUid !== selectedUid)) {
      setPendingNavigation({ navigate, discardLabel });
    } else {
      navigate();
    }
  };
  useImperativeHandle(navigationGuard, () => requestNavigation);
  const saveThenNavigate = async () => {
    const pending = pendingNavigation;
    if (await checklistActions.current?.save()) {
      setPendingNavigation(null);
      pending.navigate();
    } else {
      setPendingNavigation({ ...pending, failed: true });
    }
  };
  const openPatient = uid => {
    setChecklistState({ dirty: false, hasChart: false });
    if (uid === selectedUid) return;
    setSelectedUid(uid);
  };
  const selectExplicit = uid => {
    if (uid === selectedUid && checklistState.dirty) { toast("Unsaved checklist", "Save your changes before running another estimate."); return; }
    requestNavigation(() => openPatient(uid), "Discard and switch patient");
  };

  const queue = useMemo(() => {
    const rows = (cases || []).filter(c => isObservationRow(c) && (isQueueRow(c)
      || (canUpdateVitals && (searchActive || c.workflow_state?.overdue_vitals_alert_active || infoState(c) === "requested"))));
    const arrivedAt = (c) => String(c.queue_metadata?.intime || c.queue_metadata?.arrival_time || c.queue_metadata?.arrival_time_utc || "");
    const arrivedMs = (c) => {
      const raw = arrivedAt(c);
      if (!raw) return Number.POSITIVE_INFINITY;
      const n = Date.parse(raw.replace(" ", "T"));
      return Number.isNaN(n) ? Number.POSITIVE_INFINITY : n;
    };
    // The model estimate can colour a row, but it must not reshuffle the queue.
    return rows.map((c, i) => ({ c, i }))
      .sort((a, b) => (arrivedMs(a.c) - arrivedMs(b.c)) || a.i - b.i)
      .map((row) => row.c);
  }, [cases, canUpdateVitals, searchActive]);
  const visible = queue.slice(0, visibleCount);
  // Queue searches, remote workflow updates and refresh errors can hide a row.
  // Keep its editor mounted until the draft is saved or deliberately discarded.
  const sel = queue.find(c => c.case_uid === selectedUid)
    || (canUpdateVitals && (cases || []).find(c => c.case_uid === selectedUid && isObservationRow(c)))
    || ((checklistState.dirty || checklistState.busy) && detail?.case_uid === selectedUid ? detail : null);
  const canDecideSelected = sel && isObservationRow(sel) && isQueueRow(sel) && !hasActiveEscalation(sel);

  useEffect(() => { setVisibleCount(30); }, [searchActive, query]);

  useEffect(() => { if (!selectedUid && queue.length) setSelectedUid(queue[0].case_uid); }, [queue, selectedUid, setSelectedUid]);

  const loadDetail = (uid, fallback = sel) => {
    const version = ++detailRequest.current;
    const current = () => mounted.current && selectedUidRef.current === uid && detailRequest.current === version;
    return api.getCase(uid).then((d) => { if (current()) setDetail(d); }).catch(() => {
      if (current()) setDetail(previous => previous?.case_uid === uid ? previous : fallback);
    });
  };
  const requestAssessment = (uid, supersede = false, forceNewRun = false) => {
    if (!canRunAssessment || (!supersede && assessmentRequests.current[uid]?.state === "loading")) return;
    const request = { state: "loading" };
    assessmentRequests.current[uid] = request;
    const current = () => mounted.current && assessmentRequests.current[uid] === request;
    setAssessState((s) => ({ ...s, [uid]: request.state }));
    (forceNewRun ? api.runAssessment(uid) : api.ensureAssessment(uid))
      .then((result) => {
        if (!current()) return;
        if (!result?.workflow_run_id || result.preview === true || (result.case_uid && result.case_uid !== uid)) {
          throw new Error("A saved assessment could not be linked to this case.");
        }
        request.state = "done";
        setAssessments((m) => ({ ...m, [uid]: result }));
        setAssessState((s) => ({ ...s, [uid]: "done" }));
      })
      .catch((e) => {
        if (!current()) return;
        request.state = "error";
        setAssessState((s) => ({ ...s, [uid]: e.detail || e.message || "The assessment could not be saved." }));
      });
  };

  useEffect(() => {
    setDetail(current => current?.case_uid === sel?.case_uid ? current : null);
    detailRequest.current += 1;
    if (!sel) { openedAssessmentCase.current = null; return; }
    loadDetail(sel.case_uid, sel);
    return () => { detailRequest.current += 1; };
  }, [sel?.case_uid, sel?.workflow_state?.updated_at_utc]);

  useEffect(() => {
    if (!sel || !canRunAssessment) { openedAssessmentCase.current = null; return; }
    if (checklistState.dirty || checklistState.busy) return;
    const openingCase = openedAssessmentCase.current !== sel.case_uid;
    openedAssessmentCase.current = sel.case_uid;
    const observedAt = sel.workflow_state?.latest_triage_updates_at || "";
    const previousObservedAt = observedRevisions.current[sel.case_uid];
    const observedMs = Date.parse(observedAt);
    const previousObservedMs = Date.parse(previousObservedAt || "");
    // The checklist response can acknowledge a save before the worklist refresh arrives.
    const staleQueueObservations = Number.isFinite(previousObservedMs)
      && (!Number.isFinite(observedMs) || observedMs < previousObservedMs);
    if (staleQueueObservations && !openingCase) return;
    if (!staleQueueObservations) observedRevisions.current[sel.case_uid] = observedAt;
    const assessmentAt = Date.parse(assessments[sel.case_uid]?.assessment_timestamp_utc || "");
    const changedObservations = !staleQueueObservations && previousObservedAt !== undefined && previousObservedAt !== observedAt;
    const currentAssessmentIsNewer = Number.isFinite(assessmentAt) && assessmentAt >= Date.parse(observedAt);
    if (changedObservations && !currentAssessmentIsNewer) {
      // A different staff member may update observations while this screen is
      // open. Invalidate both cached and pending estimates before showing new evidence.
      setAssessments((m) => { const next = { ...m }; delete next[sel.case_uid]; return next; });
      requestAssessment(sel.case_uid, true);
      return;
    }
    const savedId = sel.workflow_state?.latest_workflow_run_id;
    const savedAssessmentAt = Date.parse(sel.workflow_state?.latest_assessment_at || "");
    const newerSavedRun = savedId && savedId !== assessments[sel.case_uid]?.workflow_run_id
      && (!Number.isFinite(assessmentAt) || !Number.isFinite(savedAssessmentAt) || savedAssessmentAt >= assessmentAt);
    if (openingCase || newerSavedRun) {
      requestAssessment(sel.case_uid, !openingCase && !!newerSavedRun);
    }
  }, [sel?.case_uid, sel?.workflow_state?.latest_triage_updates_at, sel?.workflow_state?.latest_workflow_run_id, sel?.workflow_state?.latest_assessment_at, canRunAssessment, checklistState.dirty, checklistState.busy]);

  const savedAssessment = sel ? assessments[sel.case_uid] : null;
  const selectedAssessState = sel ? assessState[sel.case_uid] : null;
  const selectedAssessError = selectedAssessState && !["loading", "done"].includes(selectedAssessState) ? selectedAssessState : null;
  const savedAssessmentAt = Date.parse(savedAssessment?.assessment_timestamp_utc || "");
  const recordedObservationsAt = Date.parse(sel?.workflow_state?.latest_triage_updates_at || "");
  const observationsNewer = Number.isFinite(savedAssessmentAt) && recordedObservationsAt > savedAssessmentAt;
  const selectedAssessLoading = selectedAssessState === "loading"
    || (!selectedAssessError && (!savedAssessment || observationsNewer || openedAssessmentCase.current !== sel?.case_uid));
  const a = selectedAssessLoading || selectedAssessError ? null : savedAssessment;
  const sysPred = a?.final_category ?? (a?.predicted_acuity != null ? String(a.predicted_acuity) : null);
  // A decision may refer only to the exact assessment currently displayed.
  const workflowRunId = a?.workflow_run_id || null;
  const dialogIsCurrent = dialogAssessment?.uid === sel?.case_uid && dialogAssessment?.runId === workflowRunId && !!workflowRunId;
  const openDecision = (kind) => {
    setDialogAssessment({ uid: sel?.case_uid, runId: workflowRunId });
    setReason("");
    setModal(kind);
  };
  const advance = () => { const i = queue.findIndex((c) => c.case_uid === sel?.case_uid); const nxt = queue[i + 1] || queue[0]; setSelectedUid(nxt && nxt.case_uid !== sel?.case_uid ? nxt.case_uid : null); };

  /* decidedAcuity is passed EXPLICITLY by each caller and forwarded to
     onDecision for optimistic queue colouring. It is deliberately not derived
     from the toast text: the authoritative value is the acuity the backend
     persists on the case, and a display string must never be load-bearing. */
  const doDecision = async (fn, okTitle, okBody, decidedAcuity = null, advanceSelection = true) => {
    if (busyRef.current) return; busyRef.current = true;
    setDecisionPending(true);
    const uid = sel?.case_uid;
    try {
      const result = await fn();
      if (uid) onDecision?.(uid, decidedAcuity, result?.workflow_state);
      toast(okTitle, okBody);
      setModal(null); setReason("");
      // Urgent escalation remains available during a draft and does not discard it.
      if (advanceSelection && !checklistState.dirty && !checklistState.busy && selectedUidRef.current === uid) advance();
      if (!advanceSelection && selectedUidRef.current === uid) loadDetail(uid);
      refresh();
    }
    catch (e) {
      toast("Action failed", e.detail || e.message, "err");
      if (e.status === 409) {
        setModal(null);
        requestAssessment(uid, true);
        refresh?.();
      }
    }
    finally { busyRef.current = false; setDecisionPending(false); }
  };

  const onReassessSaved = (result) => {
    /* The backend merged the new observations into workflow state; the advisory
       and detail must be recomputed against them. */
    setAssessments((m) => { const n = { ...m }; delete n[sel.case_uid]; return n; });
    if (canRunAssessment) requestAssessment(sel.case_uid, true);
    loadDetail(sel.case_uid);
    refresh();
    toast("Observations recorded", `${patientWithEncounter(sel)}: ${result.result_summary || "The current observations are saved."}`);
  };

  return (
    <div className="triage-workspace" style={{ display: "flex", gap: 16, height: "100%", minHeight: 0 }}>
      <div className="triage-queue" style={{ width: 252, flexShrink: 0, display: "flex", flexDirection: "column", minHeight: 0 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6, flexWrap: "wrap", padding: "2px 2px 10px" }}>
          <div style={{ fontSize: 17, fontWeight: 800 }}>{searchActive ? "Search results" : "Triage worklist"}</div>
          {searchBusy && <span style={{ fontFamily: T.mono, fontSize: 12, color: T.slate }}>searching…</span>}
          {onNewCase && <Btn kind="quiet" onClick={onNewCase}>New case</Btn>}
        </div>
        <div style={{ overflowY: "auto", paddingRight: 4, flex: 1 }}>
          {casesError && <ErrorNote>{casesError}</ErrorNote>}
          {visible.map((c) => <QueueCard key={c.case_uid} c={c} selected={c.case_uid === selectedUid} prio={priorityFromCategory(assessments[c.case_uid]?.final_category)} onClick={() => selectExplicit(c.case_uid)} />)}
          {visibleCount < queue.length && (
            <Btn kind="quiet" style={{ width: "100%", marginBottom: 8 }} onClick={() => setVisibleCount((n) => n + 30)}>Show 30 more</Btn>
          )}
          {!searchActive && visibleCount >= queue.length && hasMore && (
            <Btn kind="quiet" style={{ width: "100%", marginBottom: 8 }} disabled={loadingMore} onClick={onLoadMore}>{loadingMore ? "Loading…" : "Load more patients"}</Btn>
          )}
          {!casesError && casesLoading && !searchBusy && <EmptyState>Loading patients…</EmptyState>}
          {!casesError && !casesLoading && queue.length === 0 && !searchBusy && <EmptyState>{searchActive ? "No patients match that search." : "Queue clear. New arrivals appear here automatically."}</EmptyState>}
        </div>
      </div>
      {canRunAssessment && sel && <a className="triage-mobile-recommendation" href="#triage-recommendation">
        <span>{priorityFromCategory(sysPred) ? `${acuityLabel(sysPred)} · ${catOf(priorityFromCategory(sysPred)).name}` : selectedAssessLoading ? "Assessment loading" : "Assessment pending"}</span>
        <span>{checklistState.dirty ? "Unsaved checklist" : "View recommendation"}</span>
      </a>}
      <Card className="triage-detail" style={{ flex: 1, minWidth: 0, padding: 20, overflowY: "auto" }}>
        <CaseDetail c={detail?.case_uid === sel?.case_uid ? detail : null} observationBusy={checklistState.dirty || checklistState.busy} pauseChecklistAutoSave={Boolean(modal || pendingNavigation || decisionPending)}
          permissions={permissions} assessment={a} checklistActions={checklistActions} onChecklistStateChange={setChecklistState} onGeneralObservations={canUpdateVitals ? () => setModal("reassess") : undefined} onChecklistSaved={(uid, result, reassess) => {
            if (selectedUidRef.current !== uid) return;
            observedRevisions.current[uid] = result.checklist.expected_observations_at || "";
            setAssessments(m => ({ ...m, [uid]: null }));
            loadDetail(uid); refresh?.();
            if (canRunAssessment && reassess) requestAssessment(uid, true);
          }} />
      </Card>
      {canRunAssessment && <div id="triage-recommendation" className="triage-advisory" tabIndex={-1} style={{ width: 330, flexShrink: 0, overflowY: "auto", paddingRight: 2 }}>
        {canRunAssessment && <AdvisoryPanel c={sel} assessment={a} loading={selectedAssessLoading} error={selectedAssessError}
          checklistDirty={checklistState.dirty || checklistState.busy} decisionPending={decisionPending} canRunAssessment={canRunAssessment} canAccept={canDecideSelected && canAccept} canOverride={canDecideSelected && canOverride} canEscalate={canDecideSelected && canEscalate} canRequestInfo={canDecideSelected && canRequestInfo && !pendingInformation(detail?.workflow_state ?? sel.workflow_state).length} workflowRunId={workflowRunId}
          onAccept={() => !a?.mts_assessment?.assessment_complete ? openDecision("assessment_exception") : doDecision(() => decisions.accept(sel.case_uid, { workflowRunId, systemPrediction: sysPred }), `${acuityLabel(sysPred)} confirmed`, `${patientWithEncounter(sel)} moved to the Review Queue.`, priorityFromCategory(sysPred))}
          onOverride={() => { setOvCat(lessUrgentChartAcuity(a)); openDecision("override"); }}
          onEscalate={() => openDecision("escalate")}
          onRequestInfo={() => { setInfoFields([]); openDecision("info"); }}
          onRetry={(forceNewRun) => requestAssessment(sel.case_uid, false, forceNewRun)} />}
        {canRunAssessment && sel && <MultiAgentExplanation key={`${sel.case_uid}:${workflowRunId}`} caseUid={sel.case_uid} assessmentKey={workflowRunId} awaitingAssessment={!workflowRunId || checklistState.dirty || checklistState.busy} canExplain={canExplainAcuity} toast={toast} />}
      </div>}

      {pendingNavigation && <Modal title="Discard unsaved checklist changes?" onClose={() => { if (!checklistState.busy) setPendingNavigation(null); }}>
        <p>Save your observations, discard this draft, or stay on this case.</p>
        {pendingNavigation.failed && <ErrorNote>Could not save the draft. Keep editing to see the checklist error.</ErrorNote>}
        {!checklistState.canSave && <p>Confirm the flowchart and provide a reason if it differs from the proposed chart before saving.</p>}
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", justifyContent: "flex-end" }}>
          <Btn kind="quiet" disabled={checklistState.busy} onClick={() => setPendingNavigation(null)}>Keep editing</Btn>
          <Btn kind="quiet" disabled={checklistState.busy} onClick={() => { setPendingNavigation(null); pendingNavigation.navigate(); }}>{pendingNavigation.discardLabel}</Btn>
          <Btn disabled={checklistState.busy || !checklistState.canSave} onClick={saveThenNavigate}>{checklistState.busy ? "Saving observations…" : "Save and continue"}</Btn>
        </div>
      </Modal>}
      {modal === "assessment_exception" && sel && (
        <Modal title={`Confirm ${acuityLabel(sysPred)} with pending MTS input`} onClose={() => setModal(null)}>
          <p>Record why you are confirming this acuity before the outstanding MTS input is available. The decision and reason will be recorded, and the patient will move to the Review Queue.</p>
          <PendingDiscriminators summary={a?.mts_checklist_summary} />
          {!dialogIsCurrent && <ErrorNote>The saved assessment has changed. Close this form and open the current recommendation.</ErrorNote>}
          <label>Reason for confirming acuity<textarea aria-label="Assessment exception reason" value={reason} maxLength={1000} rows={3} onChange={e => setReason(e.target.value)} style={{ width: "100%", boxSizing: "border-box" }} /></label>
          <Btn disabled={decisionPending || !canDecideSelected || reason.trim().length < 5 || checklistState.dirty || checklistState.busy || !dialogIsCurrent} onClick={() => doDecision(() => decisions.accept(sel.case_uid, { workflowRunId, systemPrediction: sysPred, exceptionReason: reason.trim() }), `${acuityLabel(sysPred)} confirmed`, `${patientWithEncounter(sel)} moved to the Review Queue. MTS exception recorded.`, priorityFromCategory(sysPred))}>Confirm acuity with reason</Btn>
        </Modal>
      )}
      {modal === "override" && sel && (
        <Modal title={`${priorityFromCategory(sysPred) ? "Override advisory" : "Assign acuity"} — ${patientWithEncounter(sel)}`} onClose={() => setModal(null)}>
          <Eyebrow style={{ marginBottom: 8 }}>Set acuity</Eyebrow>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(5, 1fr)", gap: 7, marginBottom: 14 }}>
            {[1, 2, 3, 4, 5].map((cN) => (
              <button key={cN} type="button" aria-label={acuityLabel(cN)} aria-pressed={ovCat === cN} onClick={() => setOvCat(cN)} style={{ fontFamily: T.mono, fontSize: 17, fontWeight: 700, padding: "11px 0", borderRadius: 9, cursor: "pointer", border: `2px solid ${ovCat === cN ? MTS[cN].colour : T.border}`, background: ovCat === cN ? MTS[cN].colour : T.surface, color: ovCat === cN ? MTS[cN].text : T.ink }}>{cN}</button>
            ))}
          </div>
          {ovCat && <div style={{ fontSize: 12.5, color: T.slate, marginBottom: 14 }}>{MTS[ovCat].name} · target {MTS[ovCat].target}{ovCat === priorityFromCategory(sysPred) ? " · matches advisory" : ""}</div>}
          <Eyebrow style={{ marginBottom: 8 }}>Clinical reason (required, recorded in the audit trail)</Eyebrow>
          <textarea value={reason} onChange={(e) => setReason(e.target.value)} rows={3} placeholder="e.g. Pain settled after analgesia; repeat observations within normal limits." style={{ width: "100%", boxSizing: "border-box", fontFamily: T.font, fontSize: 13.5, padding: 11, borderRadius: 9, border: `1px solid ${T.border}`, resize: "vertical", marginBottom: 16 }} />
          <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
            <Btn kind="quiet" onClick={() => setModal(null)}>Cancel</Btn>
            <Btn disabled={decisionPending || !canDecideSelected || !ovCat || !reason.trim() || checklistState.dirty || checklistState.busy || !dialogIsCurrent || ovCat === priorityFromCategory(sysPred)} onClick={() => doDecision(() => decisions.override(sel.case_uid, { workflowRunId, systemPrediction: sysPred, decision: `${MTS[ovCat].name} (acuity ${ovCat})`, finalAcuity: ovCat, reason: reason.trim() }), `${acuityLabel(ovCat)} recorded`, `${patientWithEncounter(sel)} moved to the Review Queue with your reason.`, ovCat)}>{ovCat ? `Record ${acuityLabel(ovCat)}` : "Record selected acuity"}</Btn>
          </div>
        </Modal>
      )}
      {modal === "escalate" && sel && (
        <Modal title={`Escalate ${patientWithEncounter(sel)} to the ED Consultant`} onClose={() => setModal(null)}>
          <div style={{ fontSize: 13, color: T.slate, background: "#F5F7F7", border: `1px solid ${T.borderSoft}`, borderRadius: 8, padding: "9px 11px", marginBottom: 14 }}>The ED Consultant will receive the escalation for a final decision.</div>
          <Eyebrow style={{ marginBottom: 8 }}>Reason for escalation</Eyebrow>
          <textarea value={reason} onChange={(e) => setReason(e.target.value)} rows={3} placeholder="e.g. Possible ACS — requesting senior review before the acuity is finalised." style={{ width: "100%", boxSizing: "border-box", fontFamily: T.font, fontSize: 13.5, padding: 11, borderRadius: 9, border: `1px solid ${T.border}`, resize: "vertical", marginBottom: 16 }} />
          <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
            <Btn kind="quiet" onClick={() => setModal(null)}>Cancel</Btn>
            <Btn disabled={decisionPending || !canDecideSelected || !reason.trim() || !dialogIsCurrent} onClick={() => doDecision(() => decisions.escalate(sel.case_uid, { workflowRunId, systemPrediction: sysPred, reason: reason.trim() }), "Escalation sent", `${patientWithEncounter(sel)} is awaiting ED Consultant review.`)}>Send escalation</Btn>
          </div>
        </Modal>
      )}
      {modal === "info" && sel && (
        <Modal title={`Request more information — ${patientWithEncounter(sel)}`} onClose={() => setModal(null)}>
          <InformationRequestFields fields={infoFields} onChange={setInfoFields} />
          <textarea value={reason} onChange={(e) => setReason(e.target.value)} rows={2} placeholder="Optional note for the record…" style={{ width: "100%", boxSizing: "border-box", fontFamily: T.font, fontSize: 13.5, padding: 11, borderRadius: 9, border: `1px solid ${T.border}`, resize: "vertical", marginBottom: 16 }} />
          <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
            <Btn kind="quiet" onClick={() => setModal(null)}>Cancel</Btn>
            <Btn disabled={decisionPending || !canDecideSelected || !dialogIsCurrent || (!infoFields.length && !reason.trim())} onClick={() => doDecision(() => decisions.requestInfo(sel.case_uid, { workflowRunId, fields: infoFields, comment: reason.trim() }), "Information requested", patientWithEncounter(sel), null, false)}>Log request</Btn>
          </div>
        </Modal>
      )}
      {modal === "reassess" && sel && <ReassessModal key={sel.case_uid} c={detail?.case_uid === sel.case_uid ? detail : sel} allowVitals={!checklistState.hasChart || !permissions.includes("can_record_mts_checklist")} allowSupportingFiles={canAttachSupportingFiles} onClose={() => setModal(null)} onDone={() => setModal(null)} onSaved={onReassessSaved} onReload={() => {
        setModal(null);
        loadDetail(sel.case_uid);
        refresh?.();
      }} toast={toast} />}
    </div>
  );
}
