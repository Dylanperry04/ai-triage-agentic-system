"""Content-free execution receipts shared with the notification worker."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version
import logging
import os
from platform import python_version
import re
from threading import Lock
from time import perf_counter
from uuid import uuid4

logger = logging.getLogger(__name__)
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+~-]{0,199}\Z")
_CASE_UID = re.compile(r"[A-Za-z0-9_.-]+~[0-9a-f]{24}\Z")
_OPAQUE_ID = re.compile(r"[0-9a-f]{8}(-?[0-9a-f]{4}){3}-?[0-9a-f]{12}\Z")
_RECEIPT_FIELDS = {
    "record_kind", "record_id", "schema_version", "timestamp_utc", "duration_ms",
    "tool", "operation", "status", "case_uid", "workflow_run_id",
    "execution_id", "notification_ref", "delivery_ref", "attachment_ref", "application_revision", "versions",
    "reason_code", "http_status",
}
_VERSION_FIELDS = {
    "app", "python", "catboost", "scikit-learn", "joblib", "numpy", "pandas",
    "autogen-agentchat", "autogen-core", "autogen-ext", "openai", "requests",
    "azure-servicebus", "azure-communication-sms", "wandb", "api_version", "model",
    "model_version", "model_sha256", "expected_model_sha256", "method", "rules", "catalog_sha256",
}
_NOTIFICATION_REF = re.compile(r"(?:ntf|sch)-v1-[0-9a-f]{40}\Z")
_failure_lock = Lock()
_failures = 0


@lru_cache(maxsize=32)
def runtime_versions(*distributions: str) -> dict[str, str]:
    versions = {}
    for distribution in distributions:
        try:
            versions[distribution] = version(distribution)
        except PackageNotFoundError:
            versions[distribution] = "not_installed"
    return versions


def safe_receipt(record: dict) -> dict:
    """Keep only the receipt schema and narrowly formatted metadata."""
    safe = {}
    for field in _RECEIPT_FIELDS - {"versions", "http_status", "duration_ms", "schema_version"}:
        value = record.get(field)
        pattern = _CASE_UID if field == "case_uid" else (
            _NOTIFICATION_REF if field == "notification_ref" else
            _OPAQUE_ID if field in {"record_id", "execution_id", "delivery_ref", "attachment_ref"} else _TOKEN
        )
        if isinstance(value, str) and pattern.fullmatch(value):
            safe[field] = value
    for field in ("http_status", "duration_ms", "schema_version"):
        value = record.get(field)
        if type(value) is int and value >= 0:
            safe[field] = value
    versions = record.get("versions")
    if isinstance(versions, dict):
        safe["versions"] = {
            key: value for key, value in versions.items()
            if key in _VERSION_FIELDS and isinstance(value, str) and _TOKEN.fullmatch(value)
        }
    return safe


def receipt_row_key(record: dict) -> str:
    """Azure Tables sort by RowKey, so encode newest-first within the partition."""
    completed = datetime.fromisoformat(record["timestamp_utc"])
    micros = int(completed.timestamp() * 1_000_000)
    return f"{10**17 - micros:018d}-{record['record_id']}"


def receipt_write_failures() -> int:
    with _failure_lock:
        return _failures


def write_receipt(writer, record: dict) -> None:
    global _failures
    try:
        if writer(record) is False:
            raise RuntimeError("tool receipt write was refused")
    except Exception as exc:
        with _failure_lock:
            _failures += 1
        # A logging outage must not replay a chargeable send or change acuity.
        logger.error("Tool receipt write failed tool=%s error_type=%s", record["tool"], type(exc).__name__)


@contextmanager
def capture_tool(writer, tool: str, operation: str, *, versions=None, **correlation):
    """Record the outcome of an actual invocation, without its arguments or output."""
    started = perf_counter()
    result = {"status": "succeeded", "versions": {"python": python_version(), **(versions or {})}}
    try:
        yield result
    except BaseException as exc:
        if result["status"] == "succeeded":
            result.update(status="cancelled" if type(exc).__name__ == "CancelledError" else "failed",
                          reason_code=type(exc).__name__)
            code = getattr(exc, "status_code", None)
            if type(code) is int:
                result["http_status"] = code
        raise
    finally:
        if writer is not None:
            revision = os.environ.get("ALTER_BUILD_ID", "")
            record = safe_receipt({
                **correlation, **result,
                "record_kind": "tool_call", "schema_version": 1, "record_id": str(uuid4()),
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "duration_ms": round((perf_counter() - started) * 1000),
                "application_revision": revision if re.fullmatch(r"[a-fA-F0-9]{7,64}", revision) else None,
                "tool": tool, "operation": operation,
            })
            write_receipt(writer, record)
