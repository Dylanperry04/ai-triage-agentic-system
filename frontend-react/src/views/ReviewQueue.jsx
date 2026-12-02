import React, { useState, useEffect, useMemo, useRef, useCallback } from "react";
import { BadgeCheck, Undo2 } from "lucide-react";
import { T, MTS, catOf, NEUTRAL_CAT, priorityFromCategory, patientWithEncounter, acuityLabel, fmtTime, fmtDate } from "../theme.js";
import { Btn, Eyebrow, Modal, Pill, EmptyState, ErrorNote } from "../atoms.jsx";
import { api, decisions } from "../api.js";
import { isQueueRow } from "./Triage.jsx";
import MTSReviewSummary from "../MTSReviewSummary.jsx";
import SupportingFiles from "../SupportingFiles.jsx";
import { InformationRequestFields, pendingInformation, RequestedInformation } from "../RequestedInformation.jsx";

const CLOSED = new Set(["discharged", "closed", "case_closed"]);
const QUEUEISH = new Set(["new_unreviewed", "request_more_info", "", "reopened"]);
const isClosed = (c) => CLOSED.has(String(c.workflow_state?.case_status || "").toLowerCase()) || !!c.workflow_state?.discharged_at;
const escState = (c) => String(c.workflow_state?.escalation_status || "").toLowerCase();
const ACTIVE_ESCALATIONS = new Set(["requested", "pending", "confirmed"]);
const activeEscalation = (c) => {
  const ws = c.workflow_state || c || {};
  const es = String(ws.escalation_status || ws.escalation_state || "").toLowerCase();
  const cs = String(ws.case_status || "").toLowerCase();
  return ACTIVE_ESCALATIONS.has(es) || cs === "escalation_requested";
};
const reviewTimestamp = (c) => {
  const ws = c.workflow_state || {};
  return ws.accepted_timestamp || ws.review_state_updated_at || ws.updated_at_utc || ws.submitted_at_utc || c.queue_metadata?.intime || "";
};
const reviewTimeMs = (c) => {
  const raw = reviewTimestamp(c);
  if (!raw) return 0;
  const n = Date.parse(String(raw).replace(" ", "T"));
  return Number.isNaN(n) ? 0 : n;
};

export default function ReviewQueue({ cases, casesError, refresh, caseChangeRevision, decisionMap, toast, session, escalationsOnly = false, focusUid = null, onFocusHandled, onRecordObservations }) {
  const [filter, setFilter] = useState(0);
  const [open, setOpen] = useState(null);
  const [note, setNote] = useState("");
  const [requestFields, setRequestFields] = useState(null);
  const [rows, setRows] = useState(null);          // authoritative worklist rows
  const [rowsFailed, setRowsFailed] = useState(false);
  const [fetchedCases, setFetchedCases] = useState({}); // lazy details for rows outside the loaded page
  const [finalAcuity, setFinalAcuity] = useState(null);
  const busy = useRef(false);
  const rowsRequest = useRef(0);
  const roles = new Set(session?.roles || []);
  const senior = roles.has("ed_doctor") || roles.has("security_admin");
  const permissions = new Set(session?.permissions || []);
  const canRequestInfo = permissions.has("can_request_information");
  const canRecordObservations = permissions.has("can_record_mts_checklist") && permissions.has("can_update_vitals");
  const canReviewEscalation = permissions.has("can_review_escalation");
  const canViewSupportingFiles = session?.supporting_file_handoff_available &&
    (roles.has("triage_nurse") || (roles.has("ed_doctor") && canReviewEscalation));
  const canResolveEscalation = permissions.has("can_resolve_escalation");
  const canClose = permissions.has("can_close_case") && senior;
  const canAct = canRequestInfo || canReviewEscalation || canResolveEscalation || canClose;

  /* Worklist membership comes from the backend workflow queue (bounded 500),
     NOT from whichever page of cases happens to be loaded — otherwise an
     escalation on case 250 would be invisible behind a 200-case page. Case
     DETAILS are joined from the loaded page, with a capped lazy fetch for the
     rest. Falls back to page-filtering only if the worklist read fails. */
  const reloadRows = useCallback(() => {
    const request = ++rowsRequest.current;
    if (!(session?.permissions || []).includes("can_view_workflow_queue")) { setRows([]); return; }
    /* Reviewed cases must stay visible until discharged or closed. This view has
       its own fetch, separate from the notification poll in App.jsx: raising
       only that one left the queue itself capped, so cases past the 500th
       oldest active entry silently vanished from the worklist. */
    api.workflowQueue({ limit: 5000 })
      .then((r) => { if (request === rowsRequest.current) { setRows(r.rows || []); setRowsFailed(false); } })
      .catch(() => { if (request === rowsRequest.current) { setRows(null); setRowsFailed(true); } });
  }, [session]);
  useEffect(() => {
    reloadRows();
    return () => { rowsRequest.current += 1; };
  }, [reloadRows, caseChangeRevision]);

  const caseByUid = useMemo(() => {
    const m = {};
    (cases || []).forEach((c) => { m[c.case_uid] = c; });
    Object.entries(fetchedCases).forEach(([uid, c]) => { if (c && !m[uid]) m[uid] = c; });
    return m;
  }, [cases, fetchedCases]);

  const pool = useMemo(() => {
    if (Array.isArray(rows)) {
      const wanted = rows.filter((row) => {
        const cs = String(row.case_status || "").toLowerCase();
        const es = String(row.escalation_status || "").toLowerCase();
        if (escalationsOnly) return ACTIVE_ESCALATIONS.has(es);
        if (activeEscalation(row)) return false;
        if (CLOSED.has(cs)) return false;
        if (QUEUEISH.has(cs)) {
          const rs = String(row.review_status || "").toLowerCase();
          if (!["accepted_as_presented", "overridden", "uncertain"].includes(rs)) return false;
        }
        return true;
      });
      return wanted.map((row) => {
        const detail = caseByUid[row.case_uid];
        return {
          case_uid: row.case_uid,
          source_dataset: detail?.source_dataset || row.source_dataset || "",
          patient_display_name: detail?.patient_display_name || row.patient_display_name,
          patient_display_label: detail?.patient_display_label || row.patient_display_label,
          encounter_display_label: detail?.encounter_display_label || row.encounter_display_label,
          display_identifier: detail?.display_identifier || row.display_identifier,
          triage: detail?.triage || {},
          demographics: detail?.demographics || {},
          queue_metadata: detail?.queue_metadata || row.queue_metadata || {},
          workflow_state: { ...(detail?.workflow_state || {}), ...row },
          _detail_loaded: Boolean(detail),
        };
      });
    }
    /* Fallback: worklist unavailable — filter the loaded page as before. */
    return (cases || []).filter((c) => {
      if (isClosed(c)) return false;
      if (escalationsOnly) return ACTIVE_ESCALATIONS.has(escState(c));
      if (activeEscalation(c)) return false;
      return !isQueueRow(c);
    });
  }, [rows, cases, caseByUid, escalationsOnly]);

  /* Capped lazy fetch of case details the loaded page doesn't cover. */
  useEffect(() => {
    let dead = false;
    const missing = pool.filter((c) => !c._detail_loaded && fetchedCases[c.case_uid] === undefined).slice(0, 30);
    if (!missing.length) return;
    (async () => {
      for (const c of missing) {
        if (dead) return;
        try { const d = await api.getCase(c.case_uid); if (!dead) setFetchedCases((m) => ({ ...m, [c.case_uid]: d })); }
        catch { if (!dead) setFetchedCases((m) => ({ ...m, [c.case_uid]: null })); }
      }
    })();
    return () => { dead = true; };
  }, [pool, fetchedCases]);

  /* Escalation notifications land here with the referenced case: open it. */
  useEffect(() => {
    if (!focusUid) return;
    const target = pool.find((c) => c.case_uid === focusUid);
    if (target) { setOpen(target); onFocusHandled?.(); }
  }, [focusUid, pool, onFocusHandled]);

  /* A notification may open an off-page worklist row before its case detail has
     loaded. Keep the modal joined to the fresh pool object so the exact current
     workflow-run link and clinical details appear as soon as that fetch lands,
     instead of leaving a permanently stale snapshot that cannot be actioned. */
  useEffect(() => {
    if (!open?.case_uid) return;
    const fresh = pool.find((c) => c.case_uid === open.case_uid);
    if (fresh && fresh !== open) setOpen(fresh);
    else if (!fresh && rows !== null) setOpen(null);
  }, [pool, open?.case_uid, rows]);

  /* Card colour comes from the acuity the backend PERSISTED with the decision
     (workflow_state.assigned_acuity). decisionMap is only an optimistic
     in-session fallback for a decision made moments ago whose queue reload has
     not landed yet — it is never the source of truth, so colours survive a
     reload and stay until the case is closed. */
  const prioOf = (c) => {
    const persisted = priorityFromCategory(
      c.workflow_state?.assigned_acuity ?? c.assigned_acuity, null,
    );
    return persisted ?? decisionMap[c.case_uid] ?? null;
  };
  const list = (filter ? pool.filter((c) => prioOf(c) === filter) : pool)
    .slice()
    .sort((a, b) => reviewTimeMs(b) - reviewTimeMs(a));
  const counts = [1, 2, 3, 4, 5].map((cN) => pool.filter((p) => prioOf(p) === cN).length);

  const act = async (fn, okTitle, okBody) => {
    if (busy.current) return; busy.current = true;
    try { await fn(); toast(okTitle, okBody); setOpen(null); setNote(""); refresh(); reloadRows(); }
    catch (e) { toast("Action failed", e.detail || e.message, "err"); }
    finally { busy.current = false; }
  };
  useEffect(() => { setRequestFields(null); setNote(""); }, [open?.case_uid]);
  useEffect(() => {
    if (!open) return;
    const system = priorityFromCategory(open.workflow_state?.latest_system_acuity, null);
    const assigned = prioOf(open);
    setFinalAcuity(system || assigned || null);
  }, [open?.case_uid, open?.workflow_state?.latest_system_acuity]);

  return (
    <div>
      <div style={{ display: "flex", alignItems: "baseline", justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
        <div>
          <div style={{ fontSize: 19, fontWeight: 700 }}>{escalationsOnly ? "Escalations awaiting senior review" : "Patient disposition"}</div>
          <div style={{ fontSize: 13, color: T.slate, marginTop: 2 }}>{pool.length} case{pool.length === 1 ? "" : "s"} · sorted by latest review time</div>
        </div>
        {!escalationsOnly && (
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            <button onClick={() => setFilter(0)} style={{ fontFamily: T.font, fontSize: 12.5, fontWeight: 700, padding: "6px 13px", borderRadius: 999, cursor: "pointer", border: `1px solid ${!filter ? T.green700 : T.border}`, background: !filter ? T.green700 : T.surface, color: !filter ? "#fff" : T.ink }}>All</button>
            {[1, 2, 3, 4, 5].map((cN, i) => (
              <button key={cN} onClick={() => setFilter(filter === cN ? 0 : cN)} style={{ fontFamily: T.font, fontSize: 12.5, fontWeight: 700, padding: "6px 13px", borderRadius: 999, cursor: "pointer", border: `1px solid ${filter === cN ? MTS[cN].colour : T.border}`, background: filter === cN ? MTS[cN].colour : T.surface, color: filter === cN ? MTS[cN].text : T.ink }}>{MTS[cN].name} <span style={{ opacity: 0.75, fontFamily: T.mono }}>{counts[i]}</span></button>
            ))}
          </div>
        )}
      </div>
      {casesError && <div style={{ marginTop: 14 }}><ErrorNote>{casesError}</ErrorNote></div>}
      {rowsFailed && !casesError && <div style={{ marginTop: 14 }}><ErrorNote>Workflow worklist unavailable — showing decisions from the loaded case page only.</ErrorNote></div>}
      <div style={{ display: "flex", flexDirection: "column", gap: 10, marginTop: 18, maxWidth: 860 }}>
        {list.map((c) => {
          const p = prioOf(c); const m = p ? MTS[p] : NEUTRAL_CAT;
          const es = escState(c);
          const ts = reviewTimestamp(c);
          return (
            <div key={c.case_uid} onClick={() => setOpen(c)} role="button" tabIndex={0} aria-label={`Open ${patientWithEncounter(c)}`}
              onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setOpen(c); } }}
              className="clickable fade-up" style={{ background: T.surface, color: T.ink, border: `1px solid ${T.borderSoft}`, borderLeft: `7px solid ${m.colour}`, borderRadius: 12, padding: "13px 15px", boxShadow: "0 2px 7px rgba(33,43,50,0.10)" }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 14 }}>
                <div style={{ minWidth: 0, flex: 1 }}>
                  <div style={{ fontSize: 13.5, fontWeight: 800, color: T.ink, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{patientWithEncounter(c)}</div>
                  <div style={{ fontSize: 16, fontWeight: 800, marginTop: 5, textTransform: "capitalize", lineHeight: 1.35, color: T.ink }}>{c.triage?.chiefcomplaint || (c._detail_loaded === false ? "Loading case details..." : "Chief complaint withheld")}</div>
                  <div style={{ display: "flex", gap: 10, flexWrap: "wrap", marginTop: 7, fontSize: 12, color: T.slate, fontFamily: T.mono }}>
                    <span>{p ? `${acuityLabel(p)} · ${MTS[p].target}` : "acuity pending"}</span>
                    {ts && <span>Reviewed {fmtTime(ts)} · {fmtDate(ts)}</span>}
                    {c.demographics?.gender && <span>{c.demographics.gender}</span>}
                  </div>
                </div>
                <span style={{ fontSize: 10.5, fontWeight: 800, letterSpacing: "0.04em", color: m.text, background: m.colour, padding: "4px 9px", borderRadius: 999, whiteSpace: "nowrap" }}>
                  {es === "requested" || es === "pending" ? "ESCALATED" : es === "confirmed" ? "ESC CONFIRMED" : String(c.workflow_state?.case_status || (p ? m.name : "reviewed")).replace(/_/g, " ").toUpperCase()}
                </span>
              </div>
            </div>
          );
        })}
        {list.length === 0 && !casesError && <div style={{ gridColumn: "1 / -1" }}><EmptyState>{escalationsOnly ? "No open escalations. New ones appear here with a notification." : "No reviewed patients in this view yet — decisions made in the triage queue land here."}</EmptyState></div>}
      </div>

      {open && (
        <Modal title={patientWithEncounter(open)} onClose={() => setOpen(null)} width={560}>
          <div style={{ display: "flex", gap: 8, alignItems: "center", marginBottom: 12, flexWrap: "wrap" }}>
            {prioOf(open) && <span style={{ display: "inline-flex", alignItems: "center", gap: 7, background: MTS[prioOf(open)].colour, color: MTS[prioOf(open)].text, borderRadius: 8, padding: "6px 12px", fontSize: 14, fontWeight: 700 }}><span style={{ fontFamily: T.mono }}>{prioOf(open)}</span> {MTS[prioOf(open)].name}</span>}
            {["requested", "pending"].includes(escState(open)) && <Pill colour={T.red} bg={T.red50} border="#EFC5D1">Escalation requested{open.workflow_state?.escalation_target_role ? ` → ${open.workflow_state.escalation_target_role.replace(/_/g, " ")}` : ""}</Pill>}
            {escState(open) === "confirmed" && <Pill colour="#8A4B00" bg={T.yellow50} border="#EEDD9A">Escalation confirmed — resolution pending</Pill>}
            {open.workflow_state?.overdue_vitals_alert_active && <Pill colour={T.red} bg={T.red50} border="#EFC5D1">Vitals recheck overdue</Pill>}
          </div>
          <div style={{ fontSize: 13.5, lineHeight: 1.6, color: T.ink, textTransform: "capitalize" }}>{open.triage?.chiefcomplaint || "Chief complaint withheld for this role"}.</div>
          <MTSReviewSummary caseUid={open.case_uid} runId={open.workflow_state?.latest_workflow_run_id} />
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(115px, 1fr))", gap: 7, marginTop: 12 }}>
            {[
              ["HR", open.triage?.heartrate, "bpm"], ["RR", open.triage?.resprate, "/min"],
              ["SpO₂", open.triage?.o2sat, "%"], ["BP", open.triage?.sbp != null ? `${open.triage.sbp}/${open.triage.dbp ?? "—"}` : null, "mmHg"],
              ["Temp", open.triage?.temperature, open.triage?.temperature_unit || ""], ["Pain", open.triage?.pain, "/10"],
            ].map(([label, value, unit]) => <div key={label} style={{ background: "#F5F7F7", border: `1px solid ${T.borderSoft}`, borderRadius: 8, padding: "7px 9px" }}><Eyebrow>{label}</Eyebrow><div style={{ fontFamily: T.mono, fontSize: 14, fontWeight: 700, marginTop: 3 }}>{value ?? "—"} <span style={{ fontSize: 10.5, color: T.grey500 }}>{unit}</span></div></div>)}
          </div>
          <div style={{ fontSize: 12.5, color: T.slate, marginTop: 10, fontFamily: T.mono }}>Review state: {String(open.workflow_state?.review_status || open.workflow_state?.case_status || "recorded").replace(/_/g, " ")}</div>
          {open.workflow_state?.escalation_reason && <div style={{ fontSize: 12.5, color: T.ink, background: T.yellow50, border: "1px solid #EEDD9A", borderRadius: 8, padding: "9px 11px", marginTop: 10, lineHeight: 1.5 }}><b>Triage Nurse escalation reason:</b> {open.workflow_state.escalation_reason}</div>}
          <RequestedInformation state={open.workflow_state} />
          {open.workflow_state?.supporting_information?.note && <details style={{ marginTop: 10, fontSize: 13 }}>
            <summary>Latest test results or supporting information</summary>
            <p style={{ whiteSpace: "pre-wrap" }}>{open.workflow_state.supporting_information.note}</p>
          </details>}
          {canViewSupportingFiles && (roles.has("triage_nurse") || activeEscalation(open)) &&
            <SupportingFiles key={`${open.case_uid}:${open.workflow_state?.latest_workflow_run_id || ""}`} caseUid={open.case_uid} />}
          {canRecordObservations && onRecordObservations && !isClosed(open) && <Btn kind="quiet" style={{ marginTop: 10 }} onClick={() => onRecordObservations(open)}>{pendingInformation(open.workflow_state).length ? "Open requested information in Triage Queue" : "Record observations or test results"}</Btn>}
          {open.workflow_state?.latest_system_acuity != null && <div style={{ fontSize: 12.5, color: T.slate, marginTop: 10 }}>Linked AI recommendation: <b>{acuityLabel(open.workflow_state.latest_system_acuity)} · {catOf(open.workflow_state.latest_system_acuity).name}</b></div>}
          {!open.workflow_state?.latest_workflow_run_id && canAct && <ErrorNote>This historical case has no exact workflow-run link. Record a new assessment before taking a new clinical action.</ErrorNote>}
          {canAct && open.workflow_state?.latest_workflow_run_id && (
            <div style={{ borderTop: `1px solid ${T.borderSoft}`, marginTop: 16, paddingTop: 16 }}>
              <Eyebrow style={{ marginBottom: 10 }}>{activeEscalation(open) ? "ED Consultant final review" : "Clinical disposition"}</Eyebrow>
              {activeEscalation(open) && canResolveEscalation && <>
                <div style={{ fontSize: 12.5, color: T.slate, marginBottom: 8 }}>Select the final acuity. The decision will be recorded under the ED Consultant's account.</div>
                <div style={{ display: "grid", gridTemplateColumns: "repeat(5, 1fr)", gap: 6, marginBottom: 12 }}>
                  {[1, 2, 3, 4, 5].map((n) => <button key={n} type="button" aria-pressed={finalAcuity === n} onClick={() => setFinalAcuity(n)} style={{ fontFamily: T.mono, fontWeight: 800, padding: "8px 0", cursor: "pointer", borderRadius: 8, border: `2px solid ${finalAcuity === n ? MTS[n].colour : T.border}`, color: finalAcuity === n ? MTS[n].text : T.ink, background: finalAcuity === n ? MTS[n].colour : T.surface }}>{n}</button>)}
                </div>
              </>}
              {requestFields && !pendingInformation(open.workflow_state).length && <InformationRequestFields fields={requestFields} onChange={setRequestFields} />}
              <textarea aria-label="Clinical note" value={note} onChange={(e) => setNote(e.target.value)} rows={2} placeholder={requestFields ? "Add a note about the request" : "Reason or comment"} style={{ width: "100%", boxSizing: "border-box", fontFamily: T.font, fontSize: 13, padding: 10, borderRadius: 9, border: `1px solid ${T.border}`, resize: "vertical", marginBottom: 12 }} />
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
                {canReviewEscalation && ["requested", "pending"].includes(escState(open)) && <Btn kind="quiet" disabled={!note.trim()} onClick={() => act(() => decisions.confirmEscalation(open.case_uid, { workflowRunId: open.workflow_state.latest_workflow_run_id, note: note.trim() }), "Escalation accepted", `You have taken ownership of ${patientWithEncounter(open)}.`)}>Take ownership</Btn>}
                {canResolveEscalation && activeEscalation(open) && <Btn disabled={!note.trim() || !finalAcuity} onClick={() => act(() => decisions.resolveEscalation(open.case_uid, { workflowRunId: open.workflow_state.latest_workflow_run_id, note: note.trim(), decision: `Acuity ${finalAcuity}`, finalAcuity }), "Final acuity recorded", `${patientWithEncounter(open)} escalation resolved at Acuity ${finalAcuity}.`)}>{finalAcuity && finalAcuity === priorityFromCategory(open.workflow_state.latest_system_acuity, null) ? "Confirm acuity & resolve" : "Change acuity & resolve"}</Btn>}
                {canRequestInfo && !pendingInformation(open.workflow_state).length && (requestFields ? <>
                  <Btn disabled={!requestFields.length && !note.trim()} onClick={() => act(() => decisions.requestInfo(open.case_uid, { workflowRunId: open.workflow_state.latest_workflow_run_id, fields: requestFields, comment: note.trim() }), "Information requested", patientWithEncounter(open))}>Send information request</Btn>
                  <Btn kind="quiet" onClick={() => setRequestFields(null)}>Cancel request</Btn>
                </> : <Btn kind="quiet" onClick={() => setRequestFields([])}><Undo2 size={14} style={{ verticalAlign: -2, marginRight: 6 }} />Request more info</Btn>)}
                {canClose && !activeEscalation(open) && <Btn onClick={() => act(() => decisions.discharge(open.case_uid, { workflowRunId: open.workflow_state.latest_workflow_run_id, comment: note.trim() || undefined }), "Patient discharged", `${patientWithEncounter(open)} removed from live queues; the full record stays in the audit trail.`)}><BadgeCheck size={15} style={{ verticalAlign: -3, marginRight: 6 }} />Discharge patient</Btn>}
                {canClose && !activeEscalation(open) && <Btn kind="quiet" onClick={() => act(() => decisions.closeAdmitted(open.case_uid, { workflowRunId: open.workflow_state.latest_workflow_run_id, comment: note.trim() || "Case closed — admitted to ward." }), "Case closed — admitted", `${patientWithEncounter(open)} removed from live queues; recorded as admitted, not discharged.`)}>Close case (admitted)</Btn>}
              </div>
            </div>
          )}
        </Modal>
      )}
    </div>
  );
}
