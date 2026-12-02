import React, { useState, useEffect, useMemo } from "react";
import { Download } from "lucide-react";
import { T, patientWithEncounter, acuityLabel } from "../theme.js";
import { Card, Eyebrow, Btn, EmptyState, ErrorNote, Spinner, Pill } from "../atoms.jsx";
import { api } from "../api.js";
import MTSTrace from "../MTSTrace.jsx";
import ToolCalls from "../ToolCalls.jsx";

const toneFor = (a) => /DENIED/i.test(a) ? { c: T.red, bg: T.red50, b: "#EFC5D1" } : /overrid/i.test(a) ? { c: "#8A4B00", bg: T.yellow50, b: "#EEDD9A" } : /escalat/i.test(a) ? { c: T.red, bg: T.red50, b: "#EFC5D1" } : { c: T.slate, bg: "#F1F4F5", b: T.borderSoft };
const fmtAt = (value) => {
  const date = new Date(String(value || ""));
  return Number.isNaN(date.getTime()) ? "Time unavailable" : date.toISOString().slice(0, 19).replace("T", " ") + " UTC";
};

const ROLES = { "": "Any role", triage_nurse: "Triage Nurse", ed_doctor: "ED Consultant", security_admin: "ITD", governance_auditor: "Governance Auditor" };
const DECISIONS = ["", "ACCEPTED_AS_PRESENTED", "OVERRIDDEN", "REQUEST_MORE_INFORMATION", "ESCALATION_REQUIRED", "ESCALATION_CONFIRMED", "ESCALATION_RESOLVED", "DISCHARGED", "CASE_CLOSED", "UNCERTAIN"];
const ESCALATIONS = ["", "requested", "pending", "confirmed", "resolved", "rejected", "closed"];
const RANGES = [["24h", 1], ["7d", 7], ["30d", 30], ["all", null]];

const sel = { fontFamily: "inherit", fontSize: 12.5, padding: "7px 9px", borderRadius: 8, border: `1px solid ${T.border}`, background: T.surface, color: T.ink };

function auditParams(f, includeLimit = false, journey = null) {
  if (journey) return { case_uid: journey.caseUid, ...(includeLimit ? { limit: 5000 } : {}) };
  const params = includeLimit ? { limit: 1000 } : {};
  if (f.patient_or_case.trim()) params.patient_or_case = f.patient_or_case.trim();
  if (f.reviewer_role) params.reviewer_role = f.reviewer_role;
  if (f.decision_type) params.decision_type = f.decision_type;
  if (f.triage_level) params.triage_level = f.triage_level;
  if (f.escalation_status) params.escalation_status = f.escalation_status;
  if (f.override_status) params.override_status = f.override_status;
  if (f.days) params.start_utc = new Date(Date.now() - f.days * 86400000).toISOString();
  return params;
}

/* Decisions & workflow view: bound to /audit/dashboard, which supports the
   full week-6 filter set server-side (case, role, decision, action, triage
   level, escalation, override, dataset, time range). */
function DecisionsView() {
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const [exportBusy, setExportBusy] = useState(false);
  const [exportErr, setExportErr] = useState(null);
  const [journey, setJourney] = useState(null);
  const [visibleCount, setVisibleCount] = useState(200);
  const [f, setF] = useState({ patient_or_case: "", reviewer_role: "", decision_type: "", triage_level: "", escalation_status: "", override_status: "", days: 30 });

  useEffect(() => {
    let dead = false;
    setBusy(true);
    const params = auditParams(f, true, journey);
    const t = setTimeout(() => {
      api.auditDashboard(params)
        .then((d) => { if (!dead) { setData(d); setErr(null); } })
        .catch((e) => { if (!dead) setErr(e.detail || e.message); })
        .finally(() => !dead && setBusy(false));
    }, 250);
    return () => { dead = true; clearTimeout(t); };
  }, [f, journey]);

  const records = data?.entries || [];
  const entries = journey ? [...records].reverse() : records;
  const changeJourney = (selection) => {
    setData(null);
    setErr(null);
    setExportErr(null);
    setVisibleCount(200);
    setJourney(selection);
  };
  const exportCsv = async () => {
    setExportBusy(true); setExportErr(null);
    try {
      const result = await api.downloadAuditJourney(auditParams(f, false, journey));
      const url = URL.createObjectURL(result.blob);
      const a = document.createElement("a");
      a.href = url; a.download = result.filename; a.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      setExportErr(e.detail || e.message);
    } finally {
      setExportBusy(false);
    }
  };
  const set = (k) => (e) => setF((x) => ({ ...x, [k]: e.target.value }));

  return (
    <>
      <Card style={{ padding: "12px 14px", marginTop: 12 }}>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
          {journey ? <>
            <Btn kind="quiet" onClick={() => changeJourney(null)}>Back to audit log</Btn>
            <strong>Patient journey · {journey.label}</strong>
          </> : <>
          <input aria-label="Patient or stay" value={f.patient_or_case} onChange={set("patient_or_case")} placeholder="Patient or stay contains…" style={{ ...sel, width: 210 }} />
          <select aria-label="Reviewer role" value={f.reviewer_role} onChange={set("reviewer_role")} style={sel}>{Object.entries(ROLES).map(([role, label]) => <option key={role} value={role}>{label}</option>)}</select>
          <select value={f.decision_type} onChange={set("decision_type")} style={sel}>{DECISIONS.map((d) => <option key={d} value={d}>{d ? d.replace(/_/g, " ").toLowerCase() : "Any decision"}</option>)}</select>
          <select value={f.triage_level} onChange={set("triage_level")} style={sel}><option value="">Any acuity</option>{[1, 2, 3, 4, 5].map((n) => <option key={n} value={String(n)}>{acuityLabel(n)}</option>)}</select>
          <select value={f.escalation_status} onChange={set("escalation_status")} style={sel}>{ESCALATIONS.map((e) => <option key={e} value={e}>{e || "Any escalation"}</option>)}</select>
          <select value={f.override_status} onChange={set("override_status")} style={sel}><option value="">Overrides: any</option><option value="yes">Overridden only</option><option value="no">Not overridden</option></select>
          <div style={{ display: "flex", gap: 4 }}>
            {RANGES.map(([label, days]) => (
              <button key={label} onClick={() => setF((x) => ({ ...x, days }))} style={{ ...sel, cursor: "pointer", fontWeight: 700, padding: "7px 11px", background: f.days === days ? T.green700 : T.surface, color: f.days === days ? "#fff" : T.ink, border: `1px solid ${f.days === days ? T.green700 : T.border}` }}>{label}</button>
            ))}
          </div>
          </>}
          <Btn kind="quiet" onClick={exportCsv} disabled={!entries.length || exportBusy} style={{ marginLeft: "auto" }}><Download size={14} style={{ verticalAlign: -2, marginRight: 6 }} />{exportBusy ? "Preparing complete journey…" : `Download complete journey CSV (${data?.matched ?? entries.length})`}</Btn>
        </div>
        <div style={{ fontSize: 11.5, color: T.slate, marginTop: 8, lineHeight: 1.45 }}>One chronological row per recorded event, with every safe audit field, complete model-input/vital snapshots, explicit previous/new/delta observations, decisions, reasons, escalation state and exact workflow-run linkage.</div>
      </Card>
      {err && <div style={{ marginTop: 12 }}><ErrorNote>{err}</ErrorNote></div>}
      {exportErr && <div style={{ marginTop: 12 }}><ErrorNote>{exportErr}</ErrorNote></div>}
      {!err && !data && <div style={{ display: "flex", gap: 10, alignItems: "center", color: T.slate, fontSize: 13.5, marginTop: 16 }}><Spinner /> Loading audit evidence…</div>}
      {data && (
        <>
          <div style={{ fontSize: 12.5, color: T.slate, marginTop: 12 }}>{busy ? "Filtering… " : ""}{data.matched?.toLocaleString?.() ?? data.count?.toLocaleString?.() ?? entries.length} matching record{(data.matched ?? entries.length) === 1 ? "" : "s"}{journey ? " · earliest first" : " in the window"}</div>
          <Card style={{ marginTop: 10, overflow: "hidden" }}>
            {entries.slice(0, visibleCount).map((e, i) => {
              const action = e.decision_type || e.action_type || e.record_kind || "record";
              const role = e.reviewer_role || (e.reviewer_roles || [])[0];
              const label = patientWithEncounter(e);
              const tone = toneFor(String(action));
              return (
                <div key={i} style={{ display: "flex", flexWrap: "wrap", gap: 12, alignItems: "flex-start", padding: "10px 14px", borderTop: i ? `1px solid ${T.borderSoft}` : "none", fontSize: 12.5 }}>
                  <span style={{ fontFamily: T.mono, color: T.grey500, whiteSpace: "nowrap" }}>{fmtAt(e.timestamp_utc)}</span>
                  <Pill colour={tone.c} bg={tone.bg} border={tone.b}>{String(action).replace(/_/g, " ").toLowerCase()}</Pill>
                  {e.review_outcome && e.review_outcome !== "applied" && <Pill colour="#8A4B00" bg={T.yellow50} border="#EEDD9A">Attempt · {e.review_outcome} · not counted as a decision</Pill>}
                  {journey ? <span style={{ fontWeight: 700, color: T.slate }}>{e.actor_display_name || ROLES[role]}</span>
                    : e.case_uid ? <Btn kind="quiet" aria-label={"View patient journey for " + label} onClick={() => changeJourney({ caseUid: e.case_uid, label })}>{label}</Btn>
                    : <span style={{ fontWeight: 700, color: T.slate }}>{label}</span>}
                  {!journey && role && <span style={{ color: T.slate, whiteSpace: "nowrap" }}>{ROLES[role] || role.replace(/_/g, " ")}</span>}
                  {e.escalation_status && <Pill colour={T.red} bg={T.red50} border="#EFC5D1">esc: {e.escalation_status}</Pill>}
                  {e.override_status === "yes" && <Pill colour="#8A4B00" bg={T.yellow50} border="#EEDD9A">override</Pill>}
                  <span style={{ color: T.ink, flex: 1, minWidth: 120, lineHeight: 1.45 }}>{e.review_comment || e.override_reason || (journey ? e.summary : "")}</span>
                  {journey && e.workflow_run_id && <div style={{ flexBasis: "100%", color: T.slate, fontFamily: T.mono, overflowWrap: "anywhere" }}>Assessment {e.workflow_run_id}</div>}
                  {e.mts_assessment?.catalog_version && <div style={{ flexBasis: "100%", minWidth: 0 }}><MTSTrace trace={e.mts_assessment} /></div>}
                </div>
              );
            })}
            {!entries.length && <EmptyState>No audit records match these filters.</EmptyState>}
          </Card>
          {entries.length > visibleCount && <Btn kind="quiet" onClick={() => setVisibleCount((count) => count + 200)}>Show more records</Btn>}
          {(data.matched || 0) > entries.length && <div style={{ fontSize: 12, color: T.grey500, marginTop: 8 }}>The CSV contains the retained history for these filters.</div>}
        </>
      )}
    </>
  );
}

/* Access-events view: authentication / permission decisions from the access
   audit trail (unchanged data source). */
function AccessView() {
  const [rows, setRows] = useState(null);
  const [err, setErr] = useState(null);
  const [q, setQ] = useState("");
  useEffect(() => {
    let dead = false;
    api.auditEvents(400).then((r) => { if (!dead) setRows(r.events || r.entries || []); })
      .catch((e) => { if (!dead) { setErr(e.detail || e.message); setRows([]); } });
    return () => { dead = true; };
  }, []);
  const filtered = useMemo(() => (rows || []).filter((r) => {
    const s = q.trim().toLowerCase();
    return !s || JSON.stringify(r).toLowerCase().includes(s);
  }), [rows, q]);
  return (
    <>
      <Card style={{ padding: "12px 14px", marginTop: 12 }}>
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Filter access events…" style={{ ...sel, width: 260 }} />
      </Card>
      {err && <div style={{ marginTop: 12 }}><ErrorNote>{err}</ErrorNote></div>}
      {!rows && !err && <div style={{ display: "flex", gap: 10, alignItems: "center", color: T.slate, fontSize: 13.5, marginTop: 16 }}><Spinner /> Loading access events…</div>}
      {rows && (
        <Card style={{ marginTop: 12, overflow: "hidden" }}>
          {filtered.slice(0, 200).map((r, i) => {
            const action = `${r.action || "access"} · ${r.decision || ""}`.trim();
            const tone = toneFor(action);
            return (
              <div key={i} style={{ display: "flex", gap: 12, alignItems: "center", padding: "10px 14px", borderTop: i ? `1px solid ${T.borderSoft}` : "none", fontSize: 12.5 }}>
                <span style={{ fontFamily: T.mono, color: T.grey500, whiteSpace: "nowrap" }}>{fmtAt(r.timestamp_utc || r.timestamp)}</span>
                <Pill colour={tone.c} bg={tone.bg} border={tone.b}>{action}</Pill>
                <span style={{ color: T.slate }}>{r.display_name || r.user_id || "—"}</span>
                <span style={{ fontFamily: T.mono, color: T.grey500, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{r.permission || r.action || ""}</span>
              </div>
            );
          })}
          {!filtered.length && <EmptyState>No access events match.</EmptyState>}
        </Card>
      )}
    </>
  );
}

export default function AuditLog() {
  const [view, setView] = useState("decisions");
  return (
    <div>
      <div style={{ display: "flex", alignItems: "baseline", justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
        <div>
          <div style={{ fontSize: 19, fontWeight: 700 }}>Audit log</div>
          <div style={{ fontSize: 13, color: T.slate, marginTop: 2 }}>Recorded decisions, access events and tool calls.</div>
        </div>
        <div style={{ display: "flex", gap: 6 }}>
          {[["decisions", "Decisions & workflow"], ["access", "Access events"], ["tools", "Tool calls"]].map(([k, label]) => (
            <button key={k} aria-pressed={view === k} onClick={() => setView(k)} style={{ fontFamily: T.font, fontSize: 12.5, fontWeight: 700, padding: "6px 13px", borderRadius: 999, cursor: "pointer", border: `1px solid ${view === k ? T.green700 : T.border}`, background: view === k ? T.green700 : T.surface, color: view === k ? "#fff" : T.ink }}>{label}</button>
          ))}
        </div>
      </div>
      {view === "decisions" && <DecisionsView />}
      {view === "access" && <AccessView />}
      {view === "tools" && <ToolCalls />}
    </div>
  );
}
