"""Read-only post-deployment verification for the FastAPI/React service.

The script deliberately does not create assessments, follow-ups, alerts, or SMS
work. It logs endpoint/result metadata only, never notification bodies or case
identifiers.
"""
from __future__ import annotations

import argparse
import json
import re
import time
from typing import Any
from urllib.parse import urlsplit

import requests


PUBLIC_ENDPOINTS = ("/", "/health", "/status/uhl", "/runtime/status", "/ready")
NOTIFICATION_ENDPOINTS = ("/notifications", "/notifications/system/health")
EXPECTED_SOURCE_ROWS = 100
EXPECTED_MODEL_SCOPE_ROWS = 100
COHORT_COUNTS = {"demo_100": (100, 100), "demo_balanced_100": (100, 100), "full": (777176, 777174)}
EXPECTED_BALANCED_COHORT_SHA256 = "d98aba58c658662e0c6c5975c99ecd3c8340e5f630adf882eb31af37b144a2c0"
EXPECTED_DEMO_COHORT_SHA256 = "1fb5aad5fec098da3335065f7932da6e832104988b579d4c991209e5e561f691"
EXPECTED_DEMO_ACUITY_COUNTS = {"1": 1, "2": 59, "3": 27, "4": 8, "5": 5}


def _entra_sign_in_required(response: requests.Response, base_url: str) -> bool:
    if response.status_code != 401:
        return False
    scheme, _, parameters = response.headers.get("WWW-Authenticate", "").partition(" ")
    if scheme.lower() != "bearer":
        return False
    # App Service separates these quoted parameters with spaces, while
    # standard authentication challenges may use commas.
    pairs = re.findall(r'(?:^|[\s,]+)([a-zA-Z][a-zA-Z_0-9]*)="([^"]*)"', parameters)
    challenge = {name.lower(): value for name, value in pairs}
    if len(pairs) != len(challenge):
        return False
    target = urlsplit(base_url)
    authority = urlsplit(challenge.get("authorization_uri") or "")
    return bool(target.scheme == "https" and target.hostname
                and challenge.get("realm") == target.hostname
                and authority.scheme == "https" and authority.hostname == "login.windows.net"
                and authority.path.strip("/"))


def _request(
    session: requests.Session,
    base_url: str,
    path: str,
    *,
    timeout: float,
) -> tuple[int, Any]:
    response = session.get(
        base_url + path,
        timeout=timeout,
        allow_redirects=True,
    )
    payload: Any = None
    if response.headers.get("content-type", "").lower().startswith("application/json"):
        try:
            payload = response.json()
        except ValueError:
            payload = None
    return response.status_code, payload


def _post_json(
    session: requests.Session,
    base_url: str,
    path: str,
    payload: dict[str, Any],
    *,
    timeout: float,
) -> tuple[int, Any]:
    response = session.post(base_url + path, json=payload, timeout=timeout)
    value: Any = None
    if response.headers.get("content-type", "").lower().startswith("application/json"):
        try:
            value = response.json()
        except ValueError:
            value = None
    return response.status_code, value


def _attempt(
    *,
    base_url: str,
    timeout: float,
    demo_role: str,
    expected_build_id: str,
    check_notifications: bool,
    require_notification_worker: bool,
    check_assistant: bool = False,
    check_mts: bool = False,
    case_cohort: str = "demo_100",
    allow_entra_sign_in: bool = False,
) -> dict[str, Any]:
    expected_source_rows, expected_model_rows = COHORT_COUNTS[case_cohort]
    session = requests.Session()
    if demo_role:
        session.headers.update(
            {"X-Demo-Role": demo_role, "X-Demo-User": "deployment-smoke"}
        )
    if allow_entra_sign_in and not require_notification_worker:
        health_check = session.get(base_url + "/health", timeout=timeout, allow_redirects=False)
        if _entra_sign_in_required(health_check, base_url):
            return {"status": "ENTRA_SIGN_IN_REQUIRED", "checks": {"/health": 401},
                    "authenticated_app_checks": False}

    checks: dict[str, int] = {}
    payloads: dict[str, Any] = {}
    for path in PUBLIC_ENDPOINTS:
        status, payload = _request(session, base_url, path, timeout=timeout)
        checks[path] = status
        payloads[path] = payload
        if not 200 <= status < 300:
            raise RuntimeError(f"{path} returned HTTP {status}")

    if not isinstance(payloads["/health"], dict):
        raise RuntimeError("/health did not return a JSON object")
    if not isinstance(payloads["/status/uhl"], dict):
        raise RuntimeError("/status/uhl did not return a JSON object")
    uhl = payloads["/status/uhl"]
    if uhl.get("case_cohort", case_cohort) != case_cohort:
        raise RuntimeError("Active case cohort does not match the requested release")
    if not all(uhl.get(key) is True for key in (
        "dataset_ready", "model_ready", "data_hash_verified", "model_hash_verified",
    )):
        raise RuntimeError("UHL dataset/model assets are not ready and hash-verified")
    if case_cohort == "demo_100" and (
        uhl.get("serving_data_sha256") != EXPECTED_DEMO_COHORT_SHA256
        or uhl.get("expected_matched_cases") != 60
        or uhl.get("expected_acuity_counts") != EXPECTED_DEMO_ACUITY_COUNTS
    ):
        raise RuntimeError("Deployed demo cohort does not match the reviewed 60-match release")
    if case_cohort == "demo_balanced_100" and uhl.get("serving_data_sha256") != EXPECTED_BALANCED_COHORT_SHA256:
        raise RuntimeError("Deployed balanced cohort does not match the reviewed release")
    readiness = payloads.get("/ready")
    if not isinstance(readiness, dict) or readiness.get("ready") is not True:
        raise RuntimeError("deep readiness endpoint did not report ready=true")
    if readiness.get("model_loadable") is not True:
        raise RuntimeError("pinned UHL model is not loadable")
    if readiness.get("runtime_storage_writable") is not True:
        raise RuntimeError("runtime storage is not writable")
    if (
        readiness.get("source_rows") != expected_source_rows
        or readiness.get("model_scope_rows") != expected_model_rows
    ):
        raise RuntimeError("UHL case repository row counts do not match the pinned release")
    runtime = payloads.get("/runtime/status")
    if not isinstance(runtime, dict) or (runtime.get("model") or {}).get("loadable") is not True:
        raise RuntimeError("runtime status does not report a loadable model")
    if (runtime.get("uhl") or {}).get("case_count") != expected_source_rows:
        raise RuntimeError("runtime case index count does not match the pinned UHL release")

    if check_notifications:
        for path in NOTIFICATION_ENDPOINTS:
            status, payload = _request(session, base_url, path, timeout=timeout)
            checks[path] = status
            payloads[path] = payload
            if not 200 <= status < 300:
                raise RuntimeError(f"{path} returned HTTP {status}")
        notifications = payloads["/notifications"]
        health = payloads["/notifications/system/health"]
        if not isinstance(notifications, dict) or (
            notifications.get("source") != "durable_notification_store"
        ):
            raise RuntimeError("durable notification API source mismatch")
        if not isinstance(health, dict) or not health.get("available"):
            raise RuntimeError("notification repository is unavailable")
        rollout = health.get("rollout_policy") or {}
        if (
            not rollout.get("active_version")
            or rollout.get("configured_version") != rollout.get("active_version")
            or not rollout.get("version_match")
        ):
            raise RuntimeError("durable rollout policy has not converged")
        worker = health.get("submission_worker") or {}
        if expected_build_id and worker.get("web_build_id") != expected_build_id:
            raise RuntimeError("web notification build identity mismatch")
        if require_notification_worker and (
            not worker.get("build_match") or not worker.get("last_heartbeat_at")
        ):
            raise RuntimeError("matching worker heartbeat has not arrived")

    if check_assistant:
        status, payload = _post_json(
            session,
            base_url,
            "/system/assistant",
            {
                "question": (
                    "How many patients have been escalated today and which staff member "
                    "has escalated the most?"
                )
            },
            timeout=timeout,
        )
        checks["/system/assistant"] = status
        if not 200 <= status < 300 or not isinstance(payload, dict):
            raise RuntimeError("ITD assistant smoke question failed")
        answer = str(payload.get("answer") or "").lower()
        if (
            "escalat" not in answer
            or "could not" in answer
            or "unsupported" in answer
            or "configuration" in answer
        ):
            raise RuntimeError("ITD assistant did not answer the escalation audit question")

    if check_mts:
        from app.rules.mts_catalog import VERSION, catalog_hash
        for path in ("/mts/catalog", "/research/mts/evaluation"):
            status, payload = _request(session, base_url, path, timeout=timeout)
            checks[path] = status
            payloads[path] = payload
            if status != 200 or not isinstance(payload, dict):
                raise RuntimeError(f"MTS research endpoint {path} failed")
        catalog, report = payloads["/mts/catalog"], payloads["/research/mts/evaluation"]
        if catalog.get("version") != VERSION or catalog.get("sha256") != catalog_hash():
            raise RuntimeError("MTS catalog does not match this release")
        if report.get("catalog_sha256") != catalog_hash():
            raise RuntimeError("MTS evaluation is using a different catalog")
        if set(report.get("by_presenting_complaint", {})) != {"chest_pain", "abdominal_pain", "trauma", "respiratory_symptoms", "all"}:
            raise RuntimeError("MTS complaint evaluation groups are incomplete")
        if report.get("reference_cases") == 0 and report.get("flowchart_selection", {}).get("accuracy") is not None:
            raise RuntimeError("MTS evaluation reports accuracy without reference cases")

    return {
        "status": "PASS",
        "checks": checks,
        "notification_source": check_notifications,
        "worker_required": require_notification_worker,
        "assistant_checked": check_assistant,
        "mts_checked": check_mts,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Run read-only health checks against a deployed ALTER service."
    )
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--demo-role", default="security_admin")
    parser.add_argument("--expected-build-id", default="")
    parser.add_argument("--check-notifications", action="store_true")
    parser.add_argument("--require-notification-worker", action="store_true")
    parser.add_argument("--check-assistant", action="store_true")
    parser.add_argument("--check-mts", action="store_true")
    parser.add_argument("--allow-entra-sign-in", action="store_true",
                        help="Recognise an Entra sign-in challenge after verifying the installed package.")
    parser.add_argument("--cohort", choices=tuple(COHORT_COUNTS), default="demo_100")
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--attempts", type=int, default=30)
    parser.add_argument("--retry-seconds", type=float, default=10.0)
    # Retained only so old operator commands fail safely without mutating a case.
    parser.add_argument("--case-uid", default="", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if not 1 <= args.attempts <= 60:
        parser.error("--attempts must be between 1 and 60")
    if args.require_notification_worker and not args.check_notifications:
        parser.error("--require-notification-worker requires --check-notifications")

    base_url = args.base_url.rstrip("/")
    last_error = "not started"
    for attempt in range(1, args.attempts + 1):
        try:
            result = _attempt(
                base_url=base_url,
                timeout=args.timeout,
                demo_role=args.demo_role,
                expected_build_id=args.expected_build_id,
                check_notifications=args.check_notifications,
                require_notification_worker=args.require_notification_worker,
                check_assistant=args.check_assistant,
                check_mts=args.check_mts,
                case_cohort=args.cohort,
                allow_entra_sign_in=args.allow_entra_sign_in,
            )
            result["attempt"] = attempt
            result["base_url"] = base_url
            print(json.dumps(result, indent=2, sort_keys=True))
            if result["status"] == "ENTRA_SIGN_IN_REQUIRED":
                print("::warning::Installed files verified. Microsoft Entra sign-in is required for application smoke tests.")
            return 0
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt < args.attempts:
                time.sleep(args.retry_seconds)

    print(
        json.dumps(
            {
                "status": "FAIL",
                "attempts": args.attempts,
                "base_url": base_url,
                "error": last_error,
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
