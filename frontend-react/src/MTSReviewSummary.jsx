import React, { useEffect, useState } from "react";
import { api } from "./api.js";
import { Btn, ErrorNote, Spinner } from "./atoms.jsx";
import MTSTrace from "./MTSTrace.jsx";
import PendingDiscriminators, { mtsStatusLabel } from "./MTSChecklistStatus.jsx";
import { acuityLabel } from "./theme.js";

export default function MTSReviewSummary({ caseUid, runId }) {
  const [run, setRun] = useState(null), [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  useEffect(() => {
    let active = true;
    setRun(null); setError("");
    if (runId) api.mtsAssessment(caseUid, runId).then(r => active && setRun(r)).catch(e => active && setError(e.detail || e.message));
    return () => { active = false; };
  }, [caseUid, runId, reload]);
  if (!runId) return <p>No saved assessment</p>;
  if (error) return <section aria-label="Recorded MTS assessment">
    <ErrorNote>{error}</ErrorNote>
    <Btn kind="quiet" style={{ marginTop: 6 }} onClick={() => setReload(value => value + 1)}>Retry assessment details</Btn>
  </section>;
  if (!run) return <p><Spinner /> Loading the recorded assessment…</p>;
  const trace = run.mts_assessment;
  if (!trace) return <p>No recorded flowchart findings</p>;
  const summary = run.mts_checklist_summary;
  const finding = trace.executed_rules?.find(rule => rule.id === trace.determining_discriminator)?.label;
  return <section aria-label="Recorded MTS assessment" style={{ fontSize: 12.5, marginTop: 12 }}>
    <b>{trace.selected_flowchart?.label || summary?.flowchart_label || "Flowchart selection pending"}</b>
    <div>{mtsStatusLabel(summary)}{finding && (" · " + finding)}</div>
    {run.final_acuity != null && <div>Recommendation · {acuityLabel(run.final_acuity)}</div>}
    {trace.notes && <p>{trace.notes}</p>}
    <PendingDiscriminators summary={summary} />
    <MTSTrace trace={trace} showChart={false} />
  </section>;
}
