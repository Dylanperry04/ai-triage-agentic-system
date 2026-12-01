import asyncio
import base64
from importlib.metadata import version
import json
from uuid import uuid4

import pytest
from starlette.testclient import TestClient

from app.config import settings
from app.main import app
from app.notifications.tool_receipt import capture_tool
from app.security.audit_sink import EncryptedDurableAuditSink


client = TestClient(app)
PDF = b"%PDF-1.7\nSynthetic QA report\n%%EOF\n"


def identity(group):
    claims = [{"typ": "oid", "val": f"test-{group}"}, {"typ": "groups", "val": group}]
    return {"X-MS-CLIENT-PRINCIPAL": base64.b64encode(json.dumps({"claims": claims}).encode()).decode()}


@pytest.fixture(autouse=True)
def isolate_operational_data(monkeypatch, tmp_path):
    from app import config

    monkeypatch.setattr(settings, "processed_dir", tmp_path)
    if config.settings is not settings:
        monkeypatch.setattr(config.settings, "processed_dir", tmp_path)
    monkeypatch.setenv("NOTIFICATION_SQLITE_PATH", str(tmp_path / "notifications.sqlite3"))
    monkeypatch.setenv("NOTIFICATION_BACKEND", "sqlite")
    monkeypatch.setenv("SMS_ENABLED", "false")
    monkeypatch.setenv("SMS_PUBLISH_ENABLED", "false")
    monkeypatch.setenv("AUDIT_SINK", "local")
    monkeypatch.setenv("ACCESS_AUDIT_DIR", str(tmp_path))
    monkeypatch.setenv("TRUSTED_AUTH_PROXY", "true")
    monkeypatch.delenv("AUTH_PROVIDER", raising=False)
    monkeypatch.delenv("LOCAL_CREDENTIALED_RESEARCH", raising=False)
    monkeypatch.delenv("PATIENT_DATA_MODE", raising=False)


def request(method, path, group="triage-nurses", **kwargs):
    return client.request(method, path, headers=identity(group), **kwargs)


def case_paths():
    response = request("GET", "/cases?limit=2")
    assert response.status_code == 200, response.text
    return [f"/cases/{item['case_uid']}" for item in response.json()["cases"]]


def test_real_model_calls_link_to_saved_run_and_export_separately(tmp_path):
    case, _ = case_paths()
    preview = request("POST", f"{case}/assessments?preview=true")
    assert preview.status_code == 200, preview.text
    run = request("POST", f"{case}/assessments?prefer_saved=true")
    assert run.status_code == 200, run.text
    workflow_run_id = run.json()["workflow_run_id"]

    def receipts():
        response = request("GET", "/audit/tool-calls", "security-admins")
        assert response.status_code == 200, response.text
        return response.json()["tool_calls"]

    rows = receipts()
    prediction = next(row for row in rows if row.get("workflow_run_id") == workflow_run_id
                      and row["tool"] == "catboost.inference")
    assert prediction["status"] == "succeeded"
    assert prediction["case_uid"] == case.rsplit("/", 1)[1]
    assert prediction["versions"]["catboost"] == version("catboost")
    assert prediction["versions"]["scikit-learn"] == version("scikit-learn")
    assert prediction["versions"]["model_version"] and prediction["versions"]["model_sha256"] == settings.expected_model_sha256
    assert len({row["record_id"] for row in rows}) == len(rows)
    assert all("workflow_run_id" not in row for row in rows if row["operation"] == "assessment_preview")
    assert (tmp_path / "tool_calls.jsonl").is_file()
    assert len((tmp_path / "workflow_runs.jsonl").read_text().splitlines()) == 1

    reused = request("POST", f"{case}/assessments?prefer_saved=true")
    assert reused.json()["workflow_run_id"] == workflow_run_id
    assert receipts() == rows
    assert request("GET", "/audit/tool-calls", "triage-nurses").status_code == 403
    assert request("GET", "/audit/tool-calls.jsonl", "ed-consultants").status_code == 403

    exported = request("GET", "/audit/tool-calls.jsonl", "governance-auditors")
    assert exported.status_code == 200, exported.text
    assert "tool_calls.jsonl" in exported.headers["Content-Disposition"]
    assert "no-store" in exported.headers["Cache-Control"]
    assert [json.loads(line) for line in exported.text.splitlines()] == rows
    assert "input_snapshot" not in exported.text


def test_audit_surfaces_read_and_write_gaps(monkeypatch, tmp_path):
    from app.notifications.repository import SQLiteNotificationRepository
    from app.security import tool_audit
    monkeypatch.setattr("app.notifications.tool_receipt._failures", 0)

    def unavailable(*_):
        raise OSError("database unavailable")

    monkeypatch.setattr(SQLiteNotificationRepository, "recent_tool_receipts", unavailable)
    response = request("GET", "/audit/tool-calls", "security-admins")
    assert response.json()["notification_audit_status"] == "unavailable"
    assert request("GET", "/audit/tool-calls.jsonl", "security-admins").status_code == 503

    (tmp_path / "tool_calls.jsonl").write_text("damaged receipt\n", encoding="utf-8")
    assert request("GET", "/audit/tool-calls", "security-admins").status_code == 503

    before = tool_audit.receipt_write_failures()
    monkeypatch.setattr(tool_audit, "_write", unavailable)
    with tool_audit.tool_execution("software_test"):
        with tool_audit.observe_tool("catboost.inference") as receipt:
            receipt["status"] = "succeeded"
    assert tool_audit.receipt_write_failures() == before + 1


def test_durable_tool_calls_have_distinct_keys_and_exact_version_values():
    entities = {}

    class Table:
        def upsert_entity(self, row):
            entities[(row["PartitionKey"], row["RowKey"])] = row

        def query_entities(self, **kwargs):
            assert "'tool_call'" in kwargs["query_filter"]
            return iter(entities.values())

    sink = EncryptedDurableAuditSink(Table())
    run_id = str(uuid4())
    for _ in range(2):
        with capture_tool(sink.write, "azure_openai.chat_completion", "decision_explanation",
                          workflow_run_id=run_id, versions={"api_version": "2024-10-21"}):
            pass
    assert len(entities) == 2
    assert all(row["versions"]["api_version"] == "2024-10-21" and row["workflow_run_id"] == run_id
               for row in sink.read_recent(2, record_kind="tool_call"))


def test_autogen_receipt_keeps_provider_status_and_excludes_request_content(monkeypatch):
    from autogen_ext.models.openai import AzureOpenAIChatCompletionClient
    from app.agents.autogen_team import build_model_client
    from app.security.tool_audit import recent_tool_calls, tool_execution

    class ProviderRejected(Exception):
        status_code = 401

    async def rejected(*args, **kwargs):
        raise ProviderRejected("private exception body with a credential")

    monkeypatch.setattr(AzureOpenAIChatCompletionClient, "create", rejected)
    run_id = str(uuid4())

    async def use_model():
        model = build_model_client({"model": "gpt-4o-mini", "endpoint": "https://example.openai.azure.com",
                                   "deployment": "test-deployment", "api_version": "2024-10-21", "api_key": "test-key"})
        try:
            with tool_execution("decision_explanation", workflow_run_id=run_id):
                with pytest.raises(ProviderRejected):
                    await model.create(messages=["private assessment evidence"])
        finally:
            await model.close()

    asyncio.run(use_model())
    row, = recent_tool_calls(10)["tool_calls"]
    assert row["workflow_run_id"] == run_id
    assert row["status"] == "failed"
    assert row["http_status"] == 401
    assert row["versions"]["openai"] == version("openai")
    assert row["versions"]["api_version"] == "2024-10-21"
    assert "private" not in json.dumps(row)
    assert "test-key" not in json.dumps(row)


def test_report_stays_on_case_and_consultant_access_ends_after_escalation(tmp_path):
    case, other = case_paths()
    upload = f"{case}/supporting-uploads"
    files = {"file": ("qa-report.pdf", PDF, "application/pdf")}
    assert request("POST", upload, "ed-consultants", files=files).status_code == 403
    saved = request("POST", upload, files=files)
    assert saved.status_code == 200, saved.text
    attachment = saved.json()
    assert "storage_ref" not in attachment
    url = f"{upload}/{attachment['upload_id']}"
    assert request("GET", url).status_code == 404  # uploaded but not attached
    assert request("POST", f"{other}/followups", json={"scan_uploads": [attachment]}).status_code == 422

    attached = request("POST", f"{case}/followups", json={"scan_uploads": [
        {**attachment, "filename": "other-name.pdf", "storage_ref": "irrelevant-client-input"},
    ]})
    assert attached.status_code == 200, attached.text
    assert request("GET", url, "ed-consultants").status_code == 404
    assert request("GET", upload, "security-admins").status_code == 403
    run = attached.json()["workflow_state"]["latest_workflow_run_id"]
    escalated = request("POST", f"{case}/reviews", json={"review_status": "ESCALATION_REQUIRED",
                        "workflow_run_id": run, "review_comment": "Review the supporting report."})
    assert escalated.status_code == 200, escalated.text

    listed = request("GET", upload, "ed-consultants").json()
    assert listed == {"files": [{key: attachment[key] for key in ("upload_id", "filename", "content_type", "size_bytes")}],
                      "unavailable_count": 0}
    downloaded = request("GET", url, "ed-consultants")
    assert downloaded.status_code == 200
    assert downloaded.content == PDF
    assert downloaded.headers["Content-Disposition"] == 'attachment; filename="qa-report.pdf"'
    assert "no-store" in downloaded.headers["Cache-Control"]
    assert request("GET", f"{other}/supporting-uploads/{attachment['upload_id']}").status_code == 404

    downloaded_receipt = next(row for row in request("GET", "/audit/tool-calls", "security-admins").json()["tool_calls"]
                              if row["tool"] == "supporting_files.download" and row["status"] == "verified_for_download")
    assert downloaded_receipt["attachment_ref"] == attachment["upload_id"]
    assert downloaded_receipt["workflow_run_id"] == run
    assert attachment["filename"] not in json.dumps(downloaded_receipt)

    data_path, = tmp_path.glob(f"supporting_uploads/*/{attachment['upload_id']}_*")
    data_path.write_bytes(b"X" + PDF[1:])
    assert request("GET", url, "ed-consultants").status_code == 503
    data_path.unlink()
    assert request("GET", upload, "ed-consultants").json() == {"files": [], "unavailable_count": 1}
    resolved = request("POST", f"{case}/reviews", "ed-consultants", json={
        "review_status": "ESCALATION_RESOLVED", "workflow_run_id": run,
        "review_comment": "Disposition recorded.", "final_clinician_acuity": 3,
    })
    assert resolved.status_code == 200, resolved.text
    assert request("GET", upload, "ed-consultants").status_code == 404


def test_file_signature_validation_leaves_no_bytes_and_real_mode_is_gated(monkeypatch, tmp_path):
    case, _ = case_paths()
    upload = f"{case}/supporting-uploads"
    response = request("POST", upload, files={"file": ("qa.pdf", b"unrecognised format", "application/pdf")})
    assert response.status_code == 415
    assert not (tmp_path / "supporting_uploads").exists()
    assert request("POST", upload, files={"file": ("qa.pdf", b"", "application/pdf")}).status_code == 422
    monkeypatch.setattr("app.api.case_routes._patient_data_mode", lambda: True)
    assert request("POST", upload, files={"file": ("qa.pdf", PDF, "application/pdf")}).status_code == 503
    assert request("GET", upload).status_code == 503


def test_hosted_role_selector_cannot_share_files(monkeypatch):
    case, _ = case_paths()
    monkeypatch.delenv("TRUSTED_AUTH_PROXY", raising=False)
    monkeypatch.delenv("AUTH_REQUIRED", raising=False)
    monkeypatch.setenv("AUTH_PROVIDER", "demo")
    monkeypatch.setenv("WEBSITE_SITE_NAME", "test-app")
    local_client = TestClient(app, client=("127.0.0.1", 50000))
    headers = {"X-Demo-Role": "triage_nurse"}
    hosted = local_client.get("/auth/session", headers=headers).json()
    assert hosted["supporting_file_handoff_available"] is False
    upload = local_client.post(f"{case}/supporting-uploads", headers=headers,
                               files={"file": ("qa.pdf", PDF, "application/pdf")})
    assert upload.status_code == 403
    monkeypatch.delenv("WEBSITE_SITE_NAME")
    monkeypatch.delenv("AZURE_SUPERVISOR_DEMO_MODE", raising=False)
    local = local_client.get("/auth/session", headers=headers).json()
    assert local["supporting_file_handoff_available"] is True
    assert local_client.get(f"{case}/supporting-uploads", headers=headers).json()["files"] == []
