"""Tests for the read-only deployment smoke verifier."""
from __future__ import annotations

import pytest

from scripts import azure_smoke_test


class _Response:
    def __init__(self, payload=None, *, text="ok", status=200):
        self._payload = payload
        self.text = text
        self.status_code = status
        self.headers = {
            "content-type": "application/json" if payload is not None else "text/html"
        }

    def json(self):
        return self._payload


class _Session:
    def __init__(self, responses):
        self.responses = responses
        self.headers = {}
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        path = "/" + url.split("/", 3)[-1] if url.count("/") >= 3 else "/"
        return self.responses[path]

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        path = "/" + url.split("/", 3)[-1] if url.count("/") >= 3 else "/"
        return self.responses[path]


def _responses(*, heartbeat=True):
    return {
        "/": _Response(text="<html>ALTER</html>"),
        "/health": _Response({"status": "ok"}),
        "/status/uhl": _Response({
            "dataset_ready": True, "model_ready": True,
            "data_hash_verified": True, "model_hash_verified": True,
            "serving_data_sha256": azure_smoke_test.EXPECTED_DEMO_COHORT_SHA256,
            "expected_matched_cases": 60,
            "expected_acuity_counts": azure_smoke_test.EXPECTED_DEMO_ACUITY_COUNTS,
        }),
        "/runtime/status": _Response({
            "model": {"loadable": True},
            "uhl": {"case_count": azure_smoke_test.EXPECTED_SOURCE_ROWS},
        }),
        "/ready": _Response({
            "ready": True, "model_loadable": True,
            "runtime_storage_writable": True,
            "source_rows": azure_smoke_test.EXPECTED_SOURCE_ROWS,
            "model_scope_rows": azure_smoke_test.EXPECTED_MODEL_SCOPE_ROWS,
        }),
        "/system/assistant": _Response({
            "answer": "0 unique patient cases were escalated today; no staff member submitted one."
        }),
        "/notifications": _Response({"source": "durable_notification_store"}),
        "/notifications/system/health": _Response(
            {
                "available": True,
                "rollout_policy": {
                    "active_version": "20260817T1200000000000Z-test",
                    "configured_version": "20260817T1200000000000Z-test",
                    "version_match": True,
                },
                "submission_worker": {
                    "web_build_id": "build-1",
                    "build_match": heartbeat,
                    "last_heartbeat_at": "2026-08-17T12:00:00Z" if heartbeat else "",
                },
            }
        ),
    }


def test_smoke_recognises_verified_entra_challenge_after_cold_start(monkeypatch, capsys):
    health = _Response(status=401)
    health.headers["WWW-Authenticate"] = (
        'Bearer realm="edtriage.test.invalid" authorization_uri="https://login.windows.net/tenant/oauth2/authorize" '
        'resource_id="application-id"'
    )
    attempts = iter([azure_smoke_test.requests.Timeout(), health])

    def get(url, **kwargs):
        assert url == "https://edtriage.test.invalid/health"
        assert kwargs["allow_redirects"] is False
        outcome = next(attempts)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    session = _Session({})
    monkeypatch.setattr(session, "get", get)
    monkeypatch.setattr(azure_smoke_test.requests, "Session", lambda: session)
    assert azure_smoke_test.main([
        "--base-url", "https://edtriage.test.invalid", "--allow-entra-sign-in", "--attempts", "2", "--retry-seconds", "0"
    ]) == 0
    status = capsys.readouterr().out
    assert '"attempt": 2' in status
    assert '"status": "ENTRA_SIGN_IN_REQUIRED"' in status
    assert '"authenticated_app_checks": false' in status


@pytest.mark.parametrize("realm, auth_host", [
    ("other.test.invalid", "login.windows.net"), ("edtriage.test.invalid", "login.windows.net.test.invalid"),
])
def test_smoke_rejects_an_unrelated_401_even_when_entra_is_expected(monkeypatch, realm, auth_host):
    health = _Response(status=401)
    health.headers["WWW-Authenticate"] = (
        f'Bearer realm="{realm}", authorization_uri="https://{auth_host}/tenant/oauth2/authorize"'
    )
    monkeypatch.setattr(azure_smoke_test.requests, "Session", lambda: _Session({"/health": health, "/": health}))
    with pytest.raises(RuntimeError, match="/ returned HTTP 401"):
        azure_smoke_test._attempt(base_url="https://edtriage.test.invalid", timeout=1, demo_role="",
                                  expected_build_id="", check_notifications=False, require_notification_worker=False,
                                  allow_entra_sign_in=True)


@pytest.mark.parametrize("bad", [None, "stale_catalog", "fabricated_accuracy"])
def test_mts_smoke_checks_catalog_and_unevaluated_references(monkeypatch, bad):
    from app.rules.mts_catalog import catalog_payload, catalog_hash
    responses = _responses()
    catalog = catalog_payload()
    report = {"catalog_sha256": catalog_hash(), "reference_cases": 0,
              "flowchart_selection": {"accuracy": None},
              "by_presenting_complaint": dict.fromkeys(("chest_pain", "abdominal_pain", "trauma", "respiratory_symptoms", "all"), {})}
    if bad == "stale_catalog":
        catalog["sha256"] = "stale"
    if bad == "fabricated_accuracy":
        report["flowchart_selection"]["accuracy"] = 1
    responses["/mts/catalog"] = _Response(catalog)
    responses["/research/mts/evaluation"] = _Response(report)
    session = _Session(responses)
    monkeypatch.setattr(azure_smoke_test.requests, "Session", lambda: session)
    kwargs = dict(base_url="https://test.invalid", timeout=1, demo_role="security_admin",
                  expected_build_id="", check_notifications=False, require_notification_worker=False, check_mts=True)
    if bad:
        with pytest.raises(RuntimeError, match="MTS"):
            azure_smoke_test._attempt(**kwargs)
    else:
        assert azure_smoke_test._attempt(**kwargs)["mts_checked"] is True


@pytest.mark.parametrize("field,value", [
    ("serving_data_sha256", "old-release"),
    ("expected_matched_cases", 70),
    ("expected_acuity_counts", {"5": 100}),
    ("serving_data_sha256", None),
])
def test_smoke_check_rejects_stale_or_different_demo_release(monkeypatch, field, value):
    responses = _responses()
    responses["/status/uhl"]._payload[field] = value
    monkeypatch.setattr(azure_smoke_test.requests, "Session", lambda: _Session(responses))
    with pytest.raises(RuntimeError, match="reviewed 60-match release"):
        azure_smoke_test._attempt(
            base_url="https://triage.example", timeout=1,
            demo_role="security_admin", expected_build_id="",
            check_notifications=False, require_notification_worker=False,
        )


def test_smoke_check_is_read_only_and_requires_matching_worker(monkeypatch):
    session = _Session(_responses())
    monkeypatch.setattr(azure_smoke_test.requests, "Session", lambda: session)

    result = azure_smoke_test._attempt(
        base_url="https://triage.example",
        timeout=1,
        demo_role="security_admin",
        expected_build_id="build-1",
        check_notifications=True,
        require_notification_worker=True,
    )

    assert result["status"] == "PASS"
    assert session.headers["X-Demo-Role"] == "security_admin"
    assert {url.rsplit("triage.example", 1)[-1] for url, _ in session.calls} == {
        *azure_smoke_test.PUBLIC_ENDPOINTS,
        *azure_smoke_test.NOTIFICATION_ENDPOINTS,
    }
    assert all("json" not in kwargs and "data" not in kwargs for _, kwargs in session.calls)


def test_smoke_check_rejects_missing_current_worker_heartbeat(monkeypatch):
    monkeypatch.setattr(
        azure_smoke_test.requests,
        "Session",
        lambda: _Session(_responses(heartbeat=False)),
    )

    with pytest.raises(RuntimeError, match="matching worker heartbeat"):
        azure_smoke_test._attempt(
            base_url="https://triage.example",
            timeout=1,
            demo_role="security_admin",
            expected_build_id="build-1",
            check_notifications=True,
            require_notification_worker=True,
        )


def test_smoke_check_rejects_rollout_policy_that_has_not_converged(monkeypatch):
    responses = _responses()
    responses["/notifications/system/health"]._payload["rollout_policy"][
        "active_version"
    ] = "older-policy"
    monkeypatch.setattr(
        azure_smoke_test.requests,
        "Session",
        lambda: _Session(responses),
    )

    with pytest.raises(RuntimeError, match="rollout policy has not converged"):
        azure_smoke_test._attempt(
            base_url="https://triage.example",
            timeout=1,
            demo_role="security_admin",
            expected_build_id="build-1",
            check_notifications=True,
            require_notification_worker=False,
        )


def test_smoke_check_rejects_http_200_with_unusable_assets(monkeypatch):
    responses = _responses()
    responses["/status/uhl"] = _Response({
        "dataset_ready": False, "model_ready": False,
        "data_hash_verified": False, "model_hash_verified": False,
    })
    monkeypatch.setattr(azure_smoke_test.requests, "Session", lambda: _Session(responses))
    with pytest.raises(RuntimeError, match="not ready"):
        azure_smoke_test._attempt(
            base_url="https://triage.example", timeout=1,
            demo_role="security_admin", expected_build_id="",
            check_notifications=False, require_notification_worker=False,
        )


def test_smoke_can_exercise_exact_itd_assistant_question(monkeypatch):
    session = _Session(_responses())
    monkeypatch.setattr(azure_smoke_test.requests, "Session", lambda: session)
    result = azure_smoke_test._attempt(
        base_url="https://triage.example", timeout=1,
        demo_role="security_admin", expected_build_id="",
        check_notifications=False, require_notification_worker=False,
        check_assistant=True,
    )
    assert result["assistant_checked"] is True
    assert any(url.endswith("/system/assistant") for url, _ in session.calls)


@pytest.mark.parametrize("cohort,source_rows,model_rows,passes", [
    ("demo_100", 100, 100, True),
    ("demo_100", 777176, 777174, False),
    ("full", 777176, 777174, True),
])
def test_smoke_checks_expected_cohort_counts(monkeypatch, cohort, source_rows, model_rows, passes):
    responses = _responses()
    responses["/ready"]._payload.update(source_rows=source_rows, model_scope_rows=model_rows)
    responses["/runtime/status"]._payload["uhl"]["case_count"] = source_rows
    monkeypatch.setattr(azure_smoke_test.requests, "Session", lambda: _Session(responses))
    kwargs = dict(base_url="https://triage.example", timeout=1, demo_role="security_admin",
                  expected_build_id="", check_notifications=False,
                  require_notification_worker=False, case_cohort=cohort)
    if passes:
        assert azure_smoke_test._attempt(**kwargs)["status"] == "PASS"
    else:
        with pytest.raises(RuntimeError, match="row counts"):
            azure_smoke_test._attempt(**kwargs)


@pytest.mark.parametrize("correct_digest", [True, False])
def test_smoke_requires_the_reviewed_balanced_cohort(monkeypatch, correct_digest):
    responses = _responses()
    responses["/status/uhl"]._payload.update(
        case_cohort="demo_balanced_100",
        serving_data_sha256=(
            azure_smoke_test.EXPECTED_BALANCED_COHORT_SHA256
            if correct_digest else azure_smoke_test.EXPECTED_DEMO_COHORT_SHA256
        ),
    )
    monkeypatch.setattr(azure_smoke_test.requests, "Session", lambda: _Session(responses))
    kwargs = dict(base_url="https://triage.example", timeout=1, demo_role="security_admin",
                  expected_build_id="", check_notifications=False,
                  require_notification_worker=False, case_cohort="demo_balanced_100")
    if correct_digest:
        assert azure_smoke_test._attempt(**kwargs)["status"] == "PASS"
    else:
        with pytest.raises(RuntimeError, match="balanced cohort"):
            azure_smoke_test._attempt(**kwargs)
