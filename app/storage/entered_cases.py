"""Immutable intake records for the non-patient-data workspace."""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
import sqlite3
from uuid import uuid4

from app.config import settings
from app.constants import DATASET_SOURCE
from app.security.local_paths import local_credentialed_research_mode, patient_data_mode
from app.security.redaction import pseudonymous_case_uid


class IntakeConflict(ValueError):
    """A submission identifier was already used for different content."""


def entered_case_storage_available() -> bool:
    return not (patient_data_mode() or local_credentialed_research_mode()
                or os.environ.get("REAL_PATIENT_DATA", "").lower() == "true")


def entered_case_path():
    return settings.processed_dir / "entered_cases.sqlite3"


@contextmanager
def _connection(*, create: bool = False):
    if not entered_case_storage_available():
        yield None
        return
    path = entered_case_path()
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
    elif not path.is_file():
        yield None
        return
    with closing(sqlite3.connect(path, timeout=5)) as connection, connection:
        if create:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS cases (
                    sequence INTEGER PRIMARY KEY,
                    submission_id TEXT UNIQUE NOT NULL,
                    submission_sha256 TEXT NOT NULL,
                    case_uid TEXT UNIQUE NOT NULL,
                    payload TEXT NOT NULL
                )
            """)
        elif not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'cases'",
        ).fetchone():
            # The first concurrent writer may have created the file but not
            # completed schema setup. There are no committed cases to read.
            yield None
            return
        yield connection


def register_case(submission_id: str, inputs: dict, actor: dict) -> dict:
    """Save the original values and return the same case on a matching retry."""
    digest = hashlib.sha256(json.dumps(
        [inputs, actor["actor_user_id"]], sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    with _connection(create=True) as connection:
        if connection is None:
            raise RuntimeError("Case entry storage is unavailable.")
        connection.execute("BEGIN IMMEDIATE")
        previous = connection.execute(
            "SELECT submission_sha256, payload FROM cases WHERE submission_id = ?", (submission_id,),
        ).fetchone()
        if previous:
            if previous[0] != digest:
                raise IntakeConflict("This submission was already used. Reopen the form to create a different case.")
            return json.loads(previous[1])

        # Source-cohort internal IDs are nonnegative. This namespace keeps the
        # generated IDs independent of both source rows and request identifiers.
        internal_id = -(uuid4().int % (2**63 - 1) + 1)
        case_uid = pseudonymous_case_uid(DATASET_SOURCE, internal_id)
        display_ref = f"ENT-{case_uid.rsplit('~', 1)[-1][:12].upper()}"
        submitted_at = datetime.now(timezone.utc).isoformat()
        arrival_time = inputs.get("arrival_time") or submitted_at
        encounter = {"stay_id": internal_id, "subject_id": internal_id, "intime": arrival_time}
        if inputs.get("gender") is not None:
            encounter["gender"] = inputs["gender"]
        clinical = {key: value for key, value in inputs.items() if key not in {"arrival_time", "gender"}}
        if clinical.get("pain") is not None:
            clinical["pain"] = str(clinical["pain"])
        payload = {
            "case_uid": case_uid,
            "source_dataset": DATASET_SOURCE,
            "record_origin": "staff_entered",
            "display_name": "Entered case",
            "patient_number": display_ref,
            "stay_number": display_ref,
            "stay_id": internal_id,
            "subject_id": internal_id,
            "edstay": encounter,
            "triage": {"stay_id": internal_id, "subject_id": internal_id, **clinical},
            "audit_metadata": {"submitted_at_utc": submitted_at, **actor,
                               "observation_provenance": {
                                   field: {"origin": "clinician_entered", "recorded_at": submitted_at,
                                           "recorded_by": actor["actor_user_id"],
                                           "recorded_by_role": actor["actor_role"]}
                                   for field in ("heartrate", "resprate", "o2sat", "sbp", "dbp", "temperature", "pain")
                                   if field in clinical
                               }},
        }
        connection.execute(
            "INSERT INTO cases (submission_id, submission_sha256, case_uid, payload) VALUES (?, ?, ?, ?)",
            (submission_id, digest, case_uid, json.dumps(payload, allow_nan=False)),
        )
        return payload


def entered_observation_provenance(case: dict, state: dict) -> dict:
    original = (case.get("audit_metadata") or {}).get("observation_provenance") or {}
    return {**original, **(state.get("observation_provenance") or {})}


def list_entered_cases(*, limit: int, offset: int = 0) -> list[dict]:
    with _connection() as connection:
        if connection is None:
            return []
        rows = connection.execute("SELECT payload FROM cases ORDER BY sequence DESC LIMIT ? OFFSET ?",
                                  (max(0, limit), max(0, offset)))
        return [json.loads(row[0]) for row in rows]


def count_entered_cases() -> int:
    with _connection() as connection:
        return int(connection.execute("SELECT COUNT(*) FROM cases").fetchone()[0]) if connection else 0


def get_entered_case(case_uid: str) -> dict | None:
    with _connection() as connection:
        if connection is None:
            return None
        row = connection.execute("SELECT payload FROM cases WHERE case_uid = ?", (case_uid,)).fetchone()
        return json.loads(row[0]) if row else None
