import React, { useEffect, useState } from "react";
import { api } from "./api.js";
import { ErrorNote, Spinner } from "./atoms.jsx";
import MTSTrace from "./MTSTrace.jsx";
import { mtsStatusLabel } from "./MTSChecklistStatus.jsx";

export default function MTSReviewSummary({ caseUid, runId }) {
  const [run, setRun] = useState(null), [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    setRun(null); setError("");
    if (runId) api.mtsAssessment(caseUid, runId).then(r => active && setRun(r)).catch(e => active && setError(e.detail || e.message));
    return () => { active = false; };
  }, [caseUid, runId]);
  if (!runId) return <p>No exact recorded assessment is linked to this case.</p>;
  if (error) return <ErrorNote>{error}</ErrorNote>;
  if (!run) return <p><Spinner /> Loading the recorded assessment…</p>;
  const trace = run.mts_assessment;
  if (!trace) return <p>The recorded assessment has no MTS trace.</p>;
  const summary = run.mts_checklist_summary;
  const finding = trace.executed_rules?.find(rule => rule.id === trace.determining_discriminator)?.label;
  return <section aria-label="Recorded MTS assessment" style={{ fontSize: 12.5, marginTop: 12 }}>
    <b>{trace.selected_flowchart?.label || summary?.flowchart_label || "Flowchart selection pending"}</b>
    <p>ML: {run.ml_acuity ?? "unavailable"}. MTS: {trace.priority ?? "pending"}. Hybrid advisory: {run.final_acuity ?? "unavailable"}.</p>
    <p>{mtsStatusLabel(summary)}.{finding && ` Determining finding: ${finding}.`}</p>
    {trace.notes && <p>Recorded symptoms/context: {trace.notes}</p>}
    <MTSTrace trace={trace} checklistSummary={summary} />
  </section>;
}
