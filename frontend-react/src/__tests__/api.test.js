import { describe, it, expect, beforeEach, vi } from "vitest";
import { api, decisions, setDemoIdentity, asciiFold } from "../api.js";

/* Capture every fetch and answer with an empty JSON body. */
let calls;
const reviewResponse = (url) => url.endsWith("/reviews")
  ? { review_id: "review-1", case_uid: decodeURIComponent(url.split("/")[2]), status: "recorded" }
  : {};
beforeEach(() => {
  calls = [];
  global.fetch = vi.fn(async (url, opts) => {
    calls.push({ url, opts });
    return { ok: true, status: 200, headers: { get: () => "application/json" }, json: async () => reviewResponse(url) };
  });
  setDemoIdentity(null, null);
});
const lastBody = () => JSON.parse(calls[calls.length - 1].opts.body);

it("locks on authentication expiry and leaves a forbidden action as a permission error", async () => {
  const expire = vi.fn();
  window.addEventListener("alter:session-expired", expire);
  try {
    global.fetch.mockResolvedValueOnce({ status: 401 });
    await expect(api.getCase("case-1")).rejects.toMatchObject({ status: 401 });
    global.fetch.mockResolvedValueOnce({
      status: 200, redirected: true, headers: { get: () => "text/html" },
    });
    await expect(api.getCase("case-1")).rejects.toMatchObject({ status: 401 });
    global.fetch.mockResolvedValueOnce({
      ok: false, status: 403, headers: { get: () => "application/json" },
      json: async () => ({ detail: "Permission denied" }),
    });
    await expect(api.getCase("case-1")).rejects.toMatchObject({ status: 403, detail: "Permission denied" });
    expect(expire).toHaveBeenCalledTimes(2);
  } finally {
    window.removeEventListener("alter:session-expired", expire);
  }
});

describe("decision payloads match the backend review contract", () => {
  it("accept logs ACCEPTED_AS_PRESENTED with system prediction and clinician decision", async () => {
    await decisions.accept("case-1", { systemPrediction: "Very Urgent (Orange)" });
    const b = lastBody();
    expect(calls.at(-1).url).toBe("/cases/case-1/reviews");
    expect(b.review_status).toBe("ACCEPTED_AS_PRESENTED");
    expect(b.system_prediction).toBe("Very Urgent (Orange)");
    expect(b.clinician_decision).toBe("Very Urgent (Orange)");
    expect(b.action_id).toMatch(/^[A-Za-z0-9._:~-]+$/);
  });

  it("uses a fresh idempotency key for each distinct clinical submission", async () => {
    await decisions.accept("case-1", { workflowRunId: "run-1", systemPrediction: "2" });
    const first = lastBody().action_id;
    await decisions.accept("case-1", { workflowRunId: "run-1", systemPrediction: "2" });
    expect(lastBody().action_id).not.toBe(first);
  });

  it("reuses a review action ID after an uncertain response and coalesces a concurrent retry", async () => {
    global.fetch.mockImplementationOnce(async (url, opts) => {
      calls.push({ url, opts });
      throw new TypeError("Network connection lost");
    });
    const options = { workflowRunId: "run-1", systemPrediction: "2" };
    await expect(decisions.accept("case-1", options)).rejects.toThrow("Network connection lost");
    const first = lastBody().action_id;
    const retry = decisions.accept("case-1", options);
    expect(decisions.accept("case-1", options)).toBe(retry);
    await retry;
    expect(calls).toHaveLength(2);
    expect(lastBody().action_id).toBe(first);
    await decisions.accept("case-1", options);
    expect(lastBody().action_id).not.toBe(first);
  });

  it("retains the action ID for a server error and isolates changed payloads", async () => {
    global.fetch.mockImplementationOnce(async (url, opts) => {
      calls.push({ url, opts });
      return { ok: false, status: 503, headers: { get: () => "application/json" }, json: async () => ({ detail: "Unavailable" }) };
    });
    const options = { workflowRunId: "run-1", reason: "Senior review requested" };
    await expect(decisions.escalate("case-1", options)).rejects.toThrow("Unavailable");
    const first = lastBody().action_id;
    await decisions.escalate("case-1", { ...options, reason: "New clinical reason" });
    expect(lastBody().action_id).not.toBe(first);
    await decisions.escalate("case-1", options);
    expect(lastBody().action_id).toBe(first);
  });

  it("override carries clinician_override and the mandatory reason", async () => {
    await decisions.override("case-2", { systemPrediction: "Urgent (Yellow)", decision: "Very urgent (priority 2)", reason: "Rigors and new hypotension." });
    const b = lastBody();
    expect(b.review_status).toBe("OVERRIDDEN");
    expect(b.clinician_override).toBe("Very urgent (priority 2)");
    expect(b.override_reason).toBe("Rigors and new hypotension.");
  });

  it("requestInfo posts the routing action with requested fields", async () => {
    await decisions.requestInfo("case-3", { fields: ["ECG"], comment: "Awaiting tracing." });
    const b = lastBody();
    expect(b.review_status).toBe("REQUEST_MORE_INFORMATION");
    expect(b.requested_fields).toEqual(["ECG"]);
  });
});

describe("multi-agent case-acuity explanation endpoint", () => {
  it("posts to the multiagent-explanations route with the question", async () => {
    await api.multiagentExplainCase("case-7", "Why not a higher category?");
    expect(calls.at(-1).url).toBe("/cases/case-7/multiagent-explanations");
    expect(lastBody()).toEqual({ question: "Why not a higher category?" });
  });
  it("omits the question body when none is given", async () => {
    await api.multiagentExplainCase("case-7");
    expect(calls.at(-1).url).toBe("/cases/case-7/multiagent-explanations");
    expect(lastBody()).toEqual({});
  });

  it("accepts a saved explanation after the ordinary request deadline", async () => {
    vi.useFakeTimers();
    try {
      global.fetch.mockImplementation((_url, { signal }) => new Promise((resolve, reject) => {
        const reply = setTimeout(() => resolve({
          ok: true, status: 200, headers: { get: () => "application/json" },
          json: async () => ({ status: "PASS", workflow_run_id: "run-7" }),
        }), 55_000);
        signal.addEventListener("abort", () => {
          clearTimeout(reply);
          reject(new DOMException("Aborted", "AbortError"));
        }, { once: true });
      }));

      const saved = expect(api.multiagentExplainCase("case-7", undefined, "run-7"))
        .resolves.toMatchObject({ status: "PASS", workflow_run_id: "run-7" });
      const ordinary = expect(api.getCase("case-7")).rejects.toMatchObject({ status: 408 });
      await vi.advanceTimersByTimeAsync(55_000);
      await Promise.all([saved, ordinary]);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("read-only preview assessment", () => {
  it("previewAssessment targets the non-auditing preview endpoint", async () => {
    await api.previewAssessment("case-9");
    expect(calls.at(-1).url).toBe("/cases/case-9/assessments?preview=true&prefer_saved=true");
  });
  it("runAssessment (opened case) targets the auditing endpoint", async () => {
    await api.runAssessment("case-9");
    expect(calls.at(-1).url).toBe("/cases/case-9/assessments");
  });
  it("ensures a saved assessment in one auditing request", async () => {
    await api.ensureAssessment("case-9");
    expect(calls.at(-1).url).toBe("/cases/case-9/assessments?prefer_saved=true");
    expect(calls.at(-1).opts.method).toBe("POST");
  });
});

describe("durable notification API", () => {
  it("loads notifications and records read state through same-origin routes", async () => {
    await api.notifications(30);
    expect(calls.at(-1).url).toBe("/notifications?limit=30");
    expect(calls.at(-1).opts.method).toBe("GET");

    await api.markNotificationRead("ntf-v1-abc");
    expect(calls.at(-1).url).toBe("/notifications/ntf-v1-abc/read");
    expect(calls.at(-1).opts.method).toBe("POST");

    await api.acknowledgeNotification("ntf-v1-abc");
    expect(calls.at(-1).url).toBe("/notifications/ntf-v1-abc/acknowledge");
    expect(calls.at(-1).opts.method).toBe("POST");
    expect(calls.at(-1).opts.credentials).toBe("same-origin");
  });
});

describe("complete audit journey download", () => {
  it("uses the server CSV endpoint and preserves active filters", async () => {
    global.fetch = vi.fn(async (url, opts) => {
      calls.push({ url, opts });
      return {
        ok: true, status: 200,
        headers: { get: (name) => name.toLowerCase() === "content-disposition"
          ? 'attachment; filename="audit-complete-patient-journeys.csv"'
          : "text/csv" },
        blob: async () => new Blob(["journey"]),
      };
    });
    const result = await api.downloadAuditJourney({ reviewer_role: "ed_nurse", start_utc: "2026-09-01T00:00:00Z" });
    expect(calls.at(-1).url).toContain("/audit/journey.csv?");
    expect(calls.at(-1).url).toContain("reviewer_role=ed_nurse");
    expect(calls.at(-1).opts.headers.Accept).toBe("text/csv");
    expect(result.filename).toBe("audit-complete-patient-journeys.csv");
  });
});

describe("reassessment endpoint", () => {
  it("posts followups with updated vitals in backend (MIMIC/°F) units", async () => {
    await api.followupCase("case-4", { updated_vitals: { heartrate: 128, temperature: 102.2 }, updated_context: "ECG done." });
    expect(calls.at(-1).url).toBe("/cases/case-4/followups");
    const b = lastBody();
    expect(b.updated_vitals.temperature).toBe(102.2);
    expect(b.updated_context).toBe("ECG done.");
  });

  it("uploads supporting scans as multipart form data", async () => {
    const file = new File(["scan"], "chest-xray.png", { type: "image/png" });
    await api.uploadSupportingScan("case-4", file);
    expect(calls.at(-1).url).toBe("/cases/case-4/supporting-uploads");
    expect(calls.at(-1).opts.method).toBe("POST");
    expect(calls.at(-1).opts.body).toBeInstanceOf(FormData);
    expect(calls.at(-1).opts.headers["Content-Type"]).toBeUndefined();
  });
});

describe("demo identity headers", () => {
  it("folds fadas out of X-Demo-User (h11 rejects non-ASCII header bytes)", () => {
    expect(asciiFold("Sinéad Ó Dálaigh")).toBe("Sinead O Dalaigh");
  });
  it("sends X-Demo-Role / X-Demo-User only when set", async () => {
    setDemoIdentity("triage_nurse", "Sinéad Hartigan");
    await api.listCases({ limit: 5 });
    const h = calls.at(-1).opts.headers;
    expect(h["X-Demo-Role"]).toBe("triage_nurse");
    expect(h["X-Demo-User"]).toBe("Sinead Hartigan");
  });
});
