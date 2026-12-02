from __future__ import annotations

import hashlib

APP_VERSION = "22.4.0-uhl"
DATASET_SOURCE = "UHL_SYNTHETIC_TRIAGE_VITALS_ACUITY_FINAL_20260402"
DATASET_REVISION = "corrected_acuity_vitals_20260810"
DATASET_SHA256 = "f3a6b4b8c7ee081fc02c924978ee1c5ecb5d7ebffbd32a2058d10cbd1bf1cd5c"
SOURCE_CSV_SHA256 = "d77c3d8c443bb802d6f39b4857d0fef05d179166095378796f424652e28716ec"
MODEL_SHA256 = "7dddf3cc673f5598d73d7e6d56546cad49639edcae77b44b17b677f0b0d1395b"
FEATURE_SCHEMA_HASH = "fd3d1365fe744d5eb75a83b8cfb1ebf9b84695a405c802b633bd2bb78f89debd"
TRIAGE_TIMEZONE = "Europe/Dublin"
CACHE_SCHEMA_VERSION = 3
DEMO_COHORT_SHA256 = "1fb5aad5fec098da3335065f7932da6e832104988b579d4c991209e5e561f691"
DEMO_COHORT_ROWS = 100
DEMO_COHORT_CATEGORY_COUNTS = {1: 1, 2: 59, 3: 27, 4: 8, 5: 5}
DEMO_COHORT_MATCHED_ROWS = 60
DEMO_COHORT_NOTICE = "Preloaded cohort from the unchanged source file, with generated vital signs and 60 cases that matched a safety check. Selected for workflow review only."
BALANCED_DEMO_COHORT_ID = "uhl_balanced_demo_100_train_v1"
BALANCED_DEMO_COHORT_SHA256 = "d98aba58c658662e0c6c5975c99ecd3c8340e5f630adf882eb31af37b144a2c0"
BALANCED_DEMO_CORRECTED_CSV_SHA256 = "5b380ea03a7154aefa30f1af706da85618d9856c2ea52264a10128d0521fc66b"
BALANCED_DEMO_COHORT_NOTICE = "Preloaded UHL research cohort with generated vital signs. Includes model-supported and unsupported complaints. Independent clinical references are pending."

SOURCE_COLUMNS = (
    "AttendanceID",
    "DATE",
    "year",
    "month",
    "hour",
    "time_bin",
    "season",
    "EdLocationName_base",
    "EdLocationName_token",
    "PresentingComplaint_base",
    "PresentingComplaint_token",
    "Age",
    "HoursinEd",
    "Admitted",
    "Over6Hours",
    "Over9Hours",
    "Over24",
    "Over75",
    "TTT_minutes",
    "TTC_minutes",
    "master_estimated_acuity",
    "temperature",
    "heartrate",
    "resprate",
    "o2sat",
    "sbp",
    "dbp",
    "pain",
)

MODEL_INPUT_COLUMNS = (
    "age",
    "month",
    "hour",
    "time_bin",
    "season",
    "presenting_complaint",
    "temperature",
    "heartrate",
    "resprate",
    "o2sat",
    "sbp",
    "dbp",
    "pain",
)

MODEL_FEATURE_RANGES = {
    "age": (0.0, 110.0),
    "temperature": (80.0, 110.0),
    "heartrate": (1.0, 300.0),
    "resprate": (1.0, 90.0),
    "o2sat": (1.0, 100.0),
    "sbp": (1.0, 300.0),
    "dbp": (1.0, 220.0),
    "pain": (0.0, 10.0),
}

MEASUREMENT_UNITS = {
    "temperature": "F",
    "heartrate": "bpm",
    "resprate": "breaths/min",
    "o2sat": "%",
    "sbp": "mmHg",
    "dbp": "mmHg",
    "pain": "0-10",
}

EXPECTED_SOURCE_ROWS = 777_176
EXPECTED_MODEL_ROWS = 777_174
EXPECTED_TARGET_COUNTS = {"1": 3136, "2": 184773, "3": 527974, "4": 57369, "5": 3924}
OUT_OF_MODEL_SCOPE_COMPLAINTS = frozenset({"DOA"})


def model_feature_schema_hash() -> str:
    return hashlib.sha256("\n".join(MODEL_INPUT_COLUMNS).encode("utf-8")).hexdigest()
