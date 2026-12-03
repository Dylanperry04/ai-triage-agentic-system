/* API layer — same-origin calls into the FastAPI backend (app/main.py).
   Mirrors frontend/api_client.py. In the demo profile the backend accepts
   X-Demo-Role (and X-Demo-User for persona display); both are ignored by the
   backend in every real-auth / patient-data / local-research profile. */

let demoRole = null;
let demoUser = null;
const pendingReviewActions = new Map();
const SAVED_EXPLANATION_TIMEOUT_MS = 90_000;
/* HTTP header values must be ASCII: fold diacritics (Sinéad -> Sinead) for the
   header/audit identity; the UI keeps the accented display name. */
export const asciiFold = (s) => s ? s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/[^\x20-\x7E]/g, "").trim() : null;
export function setDemoIdentity(role, user) {
  pendingReviewActions.clear();
  demoRole = role || null; demoUser = asciiFold(user);
}

export class ApiError extends Error {
  constructor(status, detail) { super(detail || `HTTP ${status}`); this.status = status; this.detail = detail; }
}

function requireCurrentSession(response) {
  const redirectedToSignIn = response.redirected
    && (response.headers.get("content-type") || "").includes("text/html");
  if (response.status !== 401 && !redirectedToSignIn) return;
  if (typeof window !== "undefined") window.dispatchEvent(new Event("alter:session-expired"));
  throw new ApiError(401, "Session expired. Sign in again to continue.");
}

async function request(method, path, body, timeoutMs = 45_000) {
  const headers = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (demoRole) headers["X-Demo-Role"] = demoRole;
  if (demoUser) headers["X-Demo-User"] = demoUser;
  const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
  const timeout = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
  let resp;
  try {
    resp = await fetch(path, {
      method, headers, credentials: "same-origin", signal: controller?.signal,
      ...(method === "GET" ? { cache: "no-store" } : {}),
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (e) {
    if (e?.name === "AbortError") {
      throw new ApiError(408, "Request timed out. The server may still have completed it; refresh the case before retrying.");
    }
    throw e;
  } finally {
    if (timeout) clearTimeout(timeout);
  }
  requireCurrentSession(resp);
  const ctype = resp.headers.get("content-type") || "";
  const payload = ctype.includes("json") ? await resp.json().catch(() => null) : await resp.text();
  if (!resp.ok) {
    const detail = payload && typeof payload === "object" ? payload.detail ?? JSON.stringify(payload) : String(payload || resp.statusText);
    throw new ApiError(resp.status, typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return payload;
}
async function uploadFile(path, file) {
  const headers = { Accept: "application/json" };
  if (demoRole) headers["X-Demo-Role"] = demoRole;
  if (demoUser) headers["X-Demo-User"] = demoUser;
  const data = new FormData();
  data.append("file", file);
  const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
  const timeout = controller ? setTimeout(() => controller.abort(), 60000) : null;
  let resp;
  try {
    resp = await fetch(path, {
      method: "POST", headers, credentials: "same-origin", signal: controller?.signal, body: data,
    });
  } catch (e) {
    if (e?.name === "AbortError") {
      throw new ApiError(408, "Upload timed out. Try again with a smaller file or check the backend logs.");
    }
    throw e;
  } finally {
    if (timeout) clearTimeout(timeout);
  }
  requireCurrentSession(resp);
  const ctype = resp.headers.get("content-type") || "";
  const payload = ctype.includes("json") ? await resp.json().catch(() => null) : await resp.text();
  if (!resp.ok) {
    const detail = payload && typeof payload === "object" ? payload.detail ?? JSON.stringify(payload) : String(payload || resp.statusText);
    throw new ApiError(resp.status, typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return payload;
}
async function downloadFile(path, fallbackFilename = "download.csv", mediaType = "text/csv") {
  const headers = { Accept: mediaType };
  if (demoRole) headers["X-Demo-Role"] = demoRole;
  if (demoUser) headers["X-Demo-User"] = demoUser;
  const resp = await fetch(path, { method: "GET", headers, credentials: "same-origin" });
  requireCurrentSession(resp);
  if (!resp.ok) {
    const payload = await resp.json().catch(() => null);
    throw new ApiError(resp.status, payload?.detail || resp.statusText);
  }
  const disposition = resp.headers.get("content-disposition") || "";
  const match = disposition.match(/filename\*?=(?:UTF-8''|\")?([^\";]+)/i);
  return { blob: await resp.blob(), filename: decodeURIComponent(match?.[1] || fallbackFilename) };
}
export function saveDownload({ blob, filename }) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
const get = (p) => request("GET", p);
const post = (p, b, timeoutMs) => request("POST", p, b, timeoutMs);
const qs = (params) => {
  const u = new URLSearchParams();
  Object.entries(params || {}).forEach(([k, v]) => { if (v !== undefined && v !== null && v !== "") u.set(k, v); });
  const s = u.toString(); return s ? `?${s}` : "";
};

function submitReview(uid, body = {}) {
  const path = `/cases/${encodeURIComponent(uid)}/reviews`;
  if (body.action_id) return post(path, body);
  // Keep an unresolved action's identity only in this browser session. A
  // confirmed response closes the action so a later deliberate repeat is new.
  const key = JSON.stringify([uid, Object.fromEntries(Object.entries(body).sort(([a], [b]) => a.localeCompare(b)))]);
  let action = pendingReviewActions.get(key);
  if (action?.request) return action.request;
  if (!action) {
    action = { id: globalThis.crypto?.randomUUID?.() || `review-${Date.now()}-${Math.random().toString(16).slice(2)}` };
    pendingReviewActions.set(key, action);
  }
  const forget = () => { if (pendingReviewActions.get(key) === action) pendingReviewActions.delete(key); };
  action.request = post(path, { ...body, action_id: action.id }).then(result => {
    if (result?.case_uid !== uid || typeof result?.review_id !== "string"
      || !["recorded", "already_recorded"].includes(result?.status)) {
      throw new Error("The review response was unreadable. Retry the same action to check its outcome.");
    }
    forget();
    return result;
  }).catch(error => {
    if (error.status >= 400 && error.status < 500 && error.status !== 408) forget();
    throw error;
  }).finally(() => { action.request = null; });
  return action.request;
}

export const api = {
  mtsChecklist: (uid) => get(`/cases/${encodeURIComponent(uid)}/mts-checklist`),
  mtsCatalog: () => get("/mts/catalog"),
  saveMtsChecklist: (uid, body) => post(`/cases/${encodeURIComponent(uid)}/mts-checklist`, body),
  mtsEvaluation: () => get("/research/mts/evaluation"),
  recordMtsReference: (body) => post("/research/mts/references", body),
  mtsAssessment: (uid, runId) => get(`/cases/${encodeURIComponent(uid)}/mts-assessment${qs({ workflow_run_id: runId })}`),
  mtsReviewableAssessments: (params) => get(`/research/mts/assessments${qs(params)}`),
  mtsReferenceHistory: (uid) => get(`/research/mts/references${qs({ case_uid: uid })}`),
  recordMtsGuidelineReview: (body) => post("/research/mts/guideline-reviews", body),
  recordMtsExplanationReview: (body) => post("/research/mts/explanation-reviews", body),
  mtsExplanations: (uid, runId) => get(`/cases/${encodeURIComponent(uid)}/mts-explanations${qs({ workflow_run_id: runId })}`),
  authSession: () => get("/auth/session"),
  uiAccess: (b) => post("/auth/ui-access", b),
  systemMeta: () => get("/system/meta"),
  health: () => get("/health"),
  runtimeStatus: () => get("/runtime/status"),
  uhlStatus: () => get("/status/uhl"),
  llmStatus: () => get("/status/llm"),
  securityStatus: () => get("/security/status"),
  listCases: (params) => get(`/cases${qs(params)}`),
  getCase: (uid) => get(`/cases/${encodeURIComponent(uid)}`),
  currentAssessment: (uid) => get(`/cases/${encodeURIComponent(uid)}/assessments/current`),
  workflowQueue: (params) => get(`/workflow/queue${qs(params)}`),
  notifications: (limit = 200, offset = 0) =>
    get(`/notifications${qs({ limit, offset: offset > 0 ? offset : undefined })}`),
  markNotificationRead: (notificationId) =>
    post(`/notifications/${encodeURIComponent(notificationId)}/read`),
  acknowledgeNotification: (notificationId) =>
    post(`/notifications/${encodeURIComponent(notificationId)}/acknowledge`),
  notificationHealth: () => get("/notifications/system/health"),
  runAssessment: (uid) => post(`/cases/${encodeURIComponent(uid)}/assessments`),
  ensureAssessment: (uid) => post(`/cases/${encodeURIComponent(uid)}/assessments?prefer_saved=true`),
  /* Read-only acuity for queue colouring: computes the advisory
     category WITHOUT writing a workflow-run audit record, so rendering or
     scrolling a queue never creates review evidence or clinician attribution. */
  previewAssessment: (uid) => post(`/cases/${encodeURIComponent(uid)}/assessments?preview=true&prefer_saved=true`),
  uploadSupportingScan: (uid, file) => uploadFile(`/cases/${encodeURIComponent(uid)}/supporting-uploads`, file),
  supportingFiles: (uid) => get(`/cases/${encodeURIComponent(uid)}/supporting-uploads`),
  downloadSupportingFile: (uid, fileId) => downloadFile(
    `/cases/${encodeURIComponent(uid)}/supporting-uploads/${encodeURIComponent(fileId)}`,
    "supporting-file", "application/octet-stream"
  ),
  /* Triage Nurse reassessment / requested-information response.
     body: { updated_vitals?, updated_complaint?, updated_context?, scan_uploads? }
     UHL model inputs use temperature in °F (convert from °C before calling).
     Note: patient-specific LLM explanation routes are disabled server-side by
     default (see _require_patient_explanation_route_enabled), so no explain
     helper exists here by design. */
  followupCase: (uid, body) => post(`/cases/${encodeURIComponent(uid)}/followups`, body),
  intakeOptions: () => get("/case-intake/options"),
  createCase: (body) => post("/case-intake/cases", body),
  /* Clinician-facing explanation of THIS case's acuity. Internal validation
     turns are never returned to the UI; only the concise ExplanationAgent
     summary is exposed. Returns { status, final_explanation, safety_failures }.
     status may be PASS, NOT_CONFIGURED
     (no Azure OpenAI), SAFETY_FAIL, or ERROR. */
  multiagentExplainCase: (uid, question, workflowRunId) => post(
    `/cases/${encodeURIComponent(uid)}/multiagent-explanations`,
    { ...(question ? { question } : {}), ...(workflowRunId ? { workflow_run_id: workflowRunId } : {}) },
    workflowRunId && !question?.trim() ? SAVED_EXPLANATION_TIMEOUT_MS : undefined,
  ),
  submitReview,
  sweepOverdueVitals: () => post("/workflow/overdue-vitals/sweep?limit=50000"),
  acknowledgeOverdue: (uid) => post(`/cases/${encodeURIComponent(uid)}/vitals/acknowledge-overdue`),
  auditEvents: (limit = 300) => get(`/audit/events${qs({ limit })}`),
  toolCalls: (limit = 200) => get(`/audit/tool-calls${qs({ limit })}`),
  downloadToolCalls: () => downloadFile("/audit/tool-calls.jsonl", "tool_calls.jsonl", "application/x-ndjson"),
  auditRecords: (limit = 400) => get(`/audit/records${qs({ limit })}`),
  auditDashboard: (filters) => get(`/audit/dashboard${qs(filters)}`),
  downloadAuditJourney: (filters) => downloadFile(
    `/audit/journey.csv${qs(filters)}`, "audit-complete-patient-journeys.csv"
  ),
  modelPerformance: () => get("/model/performance"),
  systemAssistant: (question) => post("/system/assistant", { question }),
  demoReset: (confirmation, dryRun = false) =>
    post("/system/demo-reset", { confirmation, dry_run: dryRun }),
  governanceReport: () => get("/governance/report"),
  retrainingExports: () => get("/retraining/exports"),
  generateRetrainingExport: (reportingMonth) => post(`/retraining/exports/generate${qs({ reporting_month: reportingMonth })}`),
  downloadRetrainingExport: (reportingMonth) => downloadFile(`/retraining/exports/${encodeURIComponent(reportingMonth)}/download`),
  currentRetrainingPreview: () => get("/retraining/preview/current"),
  downloadCurrentRetrainingPreview: () => downloadFile("/retraining/preview/current/download"),
};

/* Decision helpers — exact review_status vocabulary from app/schemas/review.py. */
export const decisions = {
  accept: (uid, { workflowRunId, systemPrediction, comment, exceptionReason }) => api.submitReview(uid, {
    review_status: "ACCEPTED_AS_PRESENTED",
    workflow_run_id: workflowRunId,
    review_comment: comment || "Advisory accepted at triage.",
    system_prediction: systemPrediction ?? null,
    clinician_decision: systemPrediction ?? null,
    assessment_exception_reason: exceptionReason || null,
  }),
  override: (uid, { workflowRunId, systemPrediction, decision, finalAcuity, reason }) => api.submitReview(uid, {
    review_status: "OVERRIDDEN",
    workflow_run_id: workflowRunId,
    review_comment: `Clinical acuity override recorded.`,
    system_prediction: systemPrediction ?? null,
    clinician_decision: decision,
    clinician_override: decision,
    final_clinician_acuity: finalAcuity,
    override_reason: reason,
  }),
  escalate: (uid, { workflowRunId, systemPrediction, reason }) => api.submitReview(uid, {
    review_status: "ESCALATION_REQUIRED",
    workflow_run_id: workflowRunId,
    review_comment: reason,
    system_prediction: systemPrediction ?? null,
    escalation_target_role: "ed_doctor",
  }),
  requestInfo: (uid, { workflowRunId, fields, comment }) => api.submitReview(uid, {
    review_status: "REQUEST_MORE_INFORMATION",
    workflow_run_id: workflowRunId,
    review_comment: comment || "Further information requested before triage decision.",
    requested_fields: fields || [],
  }),
  confirmEscalation: (uid, { workflowRunId, note, decision }) => api.submitReview(uid, {
    review_status: "ESCALATION_CONFIRMED",
    workflow_run_id: workflowRunId,
    review_comment: note,
    clinician_decision: decision ?? null,
  }),
  resolveEscalation: (uid, { workflowRunId, note, decision, finalAcuity }) => api.submitReview(uid, {
    review_status: "ESCALATION_RESOLVED",
    workflow_run_id: workflowRunId,
    review_comment: note,
    clinician_decision: decision ?? null,
    final_clinician_acuity: finalAcuity,
    // The backend decides whether this differs from the trusted linked model
    // acuity. Supplying the doctor's mandatory reason in structured form keeps
    // changed final decisions visible to monitoring/retraining exports.
    override_reason: note,
  }),
  discharge: (uid, { workflowRunId, comment }) => api.submitReview(uid, {
    review_status: "DISCHARGED",
    workflow_run_id: workflowRunId,
    review_comment: comment || "Discharged from ED.",
  }),
  closeAdmitted: (uid, { workflowRunId, comment }) => api.submitReview(uid, {
    review_status: "CASE_CLOSED",
    workflow_run_id: workflowRunId,
    review_comment: comment || "Case closed — admitted to ward.",
  }),
};
