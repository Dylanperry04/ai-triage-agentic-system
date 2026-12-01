import React, { useEffect, useState } from "react";
import { Download } from "lucide-react";
import { api, saveDownload } from "./api.js";
import { Btn, Card, EmptyState, ErrorNote } from "./atoms.jsx";
import { T } from "./theme.js";

const label = (value) => String(value || "").replaceAll("_", " ");
const TOOL_LABELS = {
  "catboost.inference": "CatBoost inference",
  "catboost.decision_drivers": "CatBoost decision drivers",
  "mts.checklist": "MTS checklist",
  "triage.validate": "Data validation",
  "triage.summarise": "Case summary",
  "triage.safety_review": "Safety review",
  "triage.vital_safety_checks": "Vital safety checks",
  "autogen.explanation_team": "AutoGen explanation team",
  "azure_openai.chat_completion": "Azure OpenAI",
  "azure.service_bus": "Azure Service Bus",
  "azure.communication_services.sms": "Azure Communication Services SMS",
  "azure.messaging_connect.infobip": "Messaging Connect (Infobip)",
  "infobip.sms": "Infobip SMS",
  "azure.sms_delivery_report": "SMS delivery report",
  "supporting_files.store": "Supporting file upload",
  "supporting_files.attach": "Supporting file attached to case",
  "supporting_files.download": "Supporting file download",
};
const cell = { padding: "8px 10px", borderBottom: `1px solid ${T.borderSoft}`, textAlign: "left", verticalAlign: "top" };

export default function ToolCalls() {
  const [data, setData] = useState(null);
  const [refresh, setRefresh] = useState(0);
  const [error, setError] = useState("");
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState("");

  useEffect(() => {
    let active = true;
    setData(null);
    setError("");
    api.toolCalls()
      .then((result) => { if (active) setData(result); })
      .catch((err) => { if (active) setError(err.detail || err.message); });
    return () => { active = false; };
  }, [refresh]);

  async function exportLog() {
    setExporting(true);
    setExportError("");
    try {
      saveDownload(await api.downloadToolCalls());
    } catch (err) {
      setExportError(err.detail || err.message);
    } finally {
      setExporting(false);
    }
  }

  const rows = data?.tool_calls || [];
  const storageGap = data && (data.notification_audit_status !== "available" || data.receipt_write_failures_since_start > 0);

  return (
    <Card style={{ marginTop: 12, padding: "14px 16px" }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
        <div><strong>Tool calls</strong><div style={{ color: T.slate, fontSize: 12 }}>Up to 200 recent calls to models, rules and integrations.</div></div>
        <div style={{ display: "flex", gap: 6 }}>
          <Btn kind="quiet" onClick={() => setRefresh(refresh + 1)}>Refresh</Btn>
          <Btn kind="quiet" disabled={!data || !rows.length || exporting || storageGap} onClick={exportLog}>
            <Download size={14} style={{ marginRight: 6, verticalAlign: -2 }} />
            {exporting ? "Exporting…" : "Download JSONL"}
          </Btn>
        </div>
      </div>
      {error && <ErrorNote>{error}</ErrorNote>}
      {exportError && <ErrorNote>{exportError}</ErrorNote>}
      {storageGap && <ErrorNote>Some tool-call records are unavailable. The export is paused while the audit has a storage gap.</ErrorNote>}
      {!data && !error && <p role="status">Loading tool calls…</p>}
      {data && !rows.length && !storageGap && <EmptyState>No tool calls recorded yet.</EmptyState>}
      {!!rows.length && (
        <div style={{ overflowX: "auto", marginTop: 10 }}>
          <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
            <thead>
              <tr>{["Completed", "Tool and operation", "Outcome", "Duration", "Details"].map((heading) =>
                <th scope="col" style={cell} key={heading}>{heading}</th>)}</tr>
            </thead>
            <tbody>{rows.map((entry) => (
              <tr key={entry.record_id}>
                <td style={cell}>{new Date(entry.timestamp_utc).toLocaleString()}</td>
                <td style={cell}><strong>{TOOL_LABELS[entry.tool] || entry.tool}</strong><div style={{ color: T.slate }}>{label(entry.operation)}</div></td>
                <td style={cell}>
                  <strong>{label(entry.status)}</strong>
                  {entry.http_status && <span> · HTTP {entry.http_status}</span>}
                  {entry.reason_code && <div style={{ color: T.slate }}>{label(entry.reason_code)}</div>}
                </td>
                <td style={{ ...cell, whiteSpace: "nowrap" }}>{entry.duration_ms} ms</td>
                <td style={cell}>
                  <details>
                    <summary>Versions and references</summary>
                    <dl style={{ margin: "8px 0 0", overflowWrap: "anywhere", minWidth: 170 }}>
                      {Object.entries({
                        ...(entry.versions || {}),
                        "Application revision": entry.application_revision, "Workflow run": entry.workflow_run_id,
                        "Case": entry.case_uid, "Execution": entry.execution_id, "Notification": entry.notification_ref,
                        "Delivery": entry.delivery_ref, "Attachment": entry.attachment_ref,
                      }).filter(([, value]) => value).map(([field, value]) => (
                        <React.Fragment key={field}><dt>{label(field)}</dt><dd style={{ margin: "0 0 4px", fontFamily: T.mono }}>{value}</dd></React.Fragment>
                      ))}
                    </dl>
                  </details>
                </td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
