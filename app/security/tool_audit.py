"""Request-linked operational tool audit, independent of clinical decisions."""
from __future__ import annotations

from collections import deque
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from uuid import uuid4
from starlette.concurrency import run_in_threadpool

from app.notifications.tool_receipt import (
    capture_tool, receipt_write_failures, runtime_versions, safe_receipt, write_receipt,
)
from app.security.audit_sink import AuditSinkReadError, LocalJsonlAuditSink, get_audit_sink
from app.security.local_paths import credentialed_artifact_path, patient_data_mode
from app.storage.jsonl_io import iter_jsonl_dicts
from app.version import APP_VERSION

_context: ContextVar[dict | None] = ContextVar("tool_audit_context", default=None)


@contextmanager
def tool_execution(operation: str, *, case_uid: str | None = None, workflow_run_id: str | None = None):
    parent = _context.get() or {}
    token = _context.set({
        "operation": operation, "execution_id": parent.get("execution_id") or str(uuid4()),
        "case_uid": case_uid if case_uid is not None else parent.get("case_uid"),
        "workflow_run_id": workflow_run_id,
    })
    try:
        yield
    finally:
        _context.reset(token)


def _sink():
    from app.config import settings

    sink = get_audit_sink(settings.processed_dir / "tool_calls.jsonl")
    if isinstance(sink, LocalJsonlAuditSink):
        if patient_data_mode():
            raise AuditSinkReadError("Patient-data mode requires a durable tool audit store.")
        return LocalJsonlAuditSink(credentialed_artifact_path(sink.path, purpose="tool-call audit"))
    return sink


def _write(record: dict) -> bool:
    return _sink().write(record)


def _observe(writer, tool: str, versions):
    context = _context.get()
    if context is None:
        # Offline evaluation and training have their own provenance artifacts.
        return capture_tool(None, tool, "offline")
    return capture_tool(writer, tool, context["operation"], versions={"app": APP_VERSION, **(versions or {})},
                        **{key: context[key] for key in ("execution_id", "case_uid", "workflow_run_id")})


def observe_tool(tool: str, *, versions=None):
    return _observe(_write, tool, versions)


@asynccontextmanager
async def observe_async_tool(tool: str, *, versions=None):
    receipts = []
    try:
        with _observe(receipts.append, tool, versions) as result:
            yield result
    finally:
        if receipts:
            await run_in_threadpool(write_receipt, _write, receipts[0])


def audit_planner_completion(client, config: dict, **kwargs):
    versions = {**runtime_versions("openai"), "api_version": config["api_version"],
                "model": config.get("model", config["deployment"])}
    with tool_execution("itd_audit_planner"), observe_tool("azure_openai.chat_completion", versions=versions) as receipt:
        response = client.chat.completions.create(model=config["deployment"], **kwargs)
        receipt["versions"]["model"] = getattr(response, "model", None) or versions["model"]
        return response


def _application_tool_calls(limit: int):
    sink = _sink()
    if isinstance(sink, LocalJsonlAuditSink):
        return deque(iter_jsonl_dicts(sink.path, strict=True), maxlen=limit)
    if sink.client is None:
        raise AuditSinkReadError("Tool audit store is not configured.")
    return sink.read_recent(limit, record_kind="tool_call")


def _validated_receipts(records):
    for record in records:
        receipt = safe_receipt(record)
        if (receipt.get("record_kind") != "tool_call"
                or not {"record_id", "timestamp_utc", "tool", "operation", "status", "duration_ms"} <= receipt.keys()):
            raise AuditSinkReadError("Tool audit contains an invalid receipt.")
        yield receipt


def recent_tool_calls(limit: int) -> dict:
    from app.notifications.repository import get_notification_repository

    records = list(_validated_receipts(_application_tool_calls(limit)))
    worker_status = "available"
    try:
        records.extend(list(_validated_receipts(get_notification_repository().recent_tool_receipts(limit))))
    except Exception:
        # Return the web receipts, with an explicit indication that worker evidence is unavailable.
        worker_status = "unavailable"
    records.sort(key=lambda row: (row["timestamp_utc"], row["record_id"]), reverse=True)
    return {"tool_calls": records[:limit], "notification_audit_status": worker_status,
            "receipt_write_failures_since_start": receipt_write_failures()}
