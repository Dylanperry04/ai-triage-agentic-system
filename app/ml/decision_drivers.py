"""Verify which saved inputs shifted this model's score between two acuities."""

import logging

from app.config import settings
from app.constants import DATASET_SOURCE, MODEL_INPUT_COLUMNS
from app.notifications.tool_receipt import runtime_versions
from app.security.tool_audit import observe_tool

logger = logging.getLogger(__name__)
METHOD = "catboost_pairwise_tree_shap_v1"

_CALENDAR_GROUPS = {"month": "season", "month_sin": "season", "month_cos": "season",
                    "hour": "time_bin", "hour_sin": "time_bin", "hour_cos": "time_bin"}


def _input_group(encoded_name):
    transformer, _, field = encoded_name.partition("__")
    if transformer == "numeric" and (field in MODEL_INPUT_COLUMNS or field in _CALENDAR_GROUPS):
        return _CALENDAR_GROUPS.get(field, field)
    if transformer == "categorical":
        for group in ("time_bin", "season", "presenting_complaint"):
            if field.startswith(f"{group}_"):
                return group
    raise ValueError("An encoded model feature has no verified source field")


def saved_model_drivers(run):
    """Explain the original model selection using only the logged model input."""
    model = (run.get("explanation_evidence") or {}).get("ml_research_estimate") or {}
    snapshot = run.get("input_snapshot")
    selected = model.get("predicted_mimic_acuity")
    if (run.get("source_dataset") != DATASET_SOURCE or run.get("model_sha256") != settings.expected_model_sha256
            or model.get("available") is not True or type(selected) is not int or selected not in range(1, 6)
            or run.get("input_schema") != list(MODEL_INPUT_COLUMNS)
            or not isinstance(snapshot, dict) or set(snapshot) != set(MODEL_INPUT_COLUMNS)):
        return None

    try:
        versions = {**runtime_versions("catboost", "scikit-learn", "numpy", "pandas"),
                    "model_sha256": run["model_sha256"], "method": METHOD}
        with observe_tool("catboost.decision_drivers", versions=versions) as receipt:
            drivers = _catboost_drivers(snapshot, selected, model["mimic_acuity_probabilities"])
            if not drivers:
                receipt["reason_code"] = "no_attributable_drivers"
            return drivers
    except Exception as exc:
        # A failed derivation cannot invalidate or change the saved advisory.
        logger.warning("Saved model drivers could not be verified (%s)", type(exc).__name__)
        return None


def _catboost_drivers(snapshot, selected, saved_probabilities):
    import numpy as np
    import pandas as pd
    from catboost import CatBoostClassifier, Pool
    from app.ml.trusted_artifact import load_verified_model
    from ml_training.uhl_synthetic.serving import resolve_uhl_presenting_complaint

    bundle = load_verified_model(settings.uhl_model_path, settings.expected_model_sha256)
    pipeline = bundle["model"]
    if list(pipeline.named_steps) != ["preprocess", "estimator"]:
        raise ValueError("Unsupported model pipeline")
    estimator = pipeline.named_steps["estimator"]
    preprocess = pipeline.named_steps["preprocess"]
    if not isinstance(estimator, CatBoostClassifier):
        raise ValueError("Unsupported model estimator")
    complaint = resolve_uhl_presenting_complaint(snapshot["presenting_complaint"],
                                                allowed_complaints=bundle.get("seen_presenting_complaints"))
    if complaint != snapshot["presenting_complaint"]:
        raise ValueError("Saved complaint is outside the verified model input contract")

    encoded = preprocess.transform(pd.DataFrame([snapshot], columns=MODEL_INPUT_COLUMNS))
    names = preprocess.get_feature_names_out()
    pool = Pool(encoded)
    classes = [int(value) for value in estimator.classes_]
    if set(classes) != {1, 2, 3, 4, 5} or len(classes) != 5:
        raise ValueError("Unsupported model classes")
    probabilities = estimator.predict_proba(pool, thread_count=1)[0]
    if not np.allclose(probabilities, [saved_probabilities[str(value)] for value in classes], rtol=0, atol=1e-10):
        raise ValueError("Saved model probabilities could not be reproduced")
    selected_index = classes.index(selected)
    alternative_index = max((i for i in range(len(classes)) if i != selected_index), key=lambda i: probabilities[i])
    shap = estimator.get_feature_importance(pool, type="ShapValues", thread_count=1)
    raw = estimator.predict(pool, prediction_type="RawFormulaVal", thread_count=1)
    if (shap.shape != (1, len(classes), len(names) + 1) or not np.isfinite(shap).all()
            or not np.allclose(shap.sum(axis=-1), raw, rtol=0, atol=1e-7)):
        raise ValueError("Attribution does not reconcile with the model scores")

    totals = {}
    for name, shift in zip(names, shap[0, selected_index, :-1] - shap[0, alternative_index, :-1]):
        field = _input_group(name)
        totals[field] = totals.get(field, 0.0) + float(shift)
    drivers = [
        {"field": field, "value": snapshot[field], "score_contribution": shift}
        for field, shift in sorted(totals.items(), key=lambda item: -abs(item[1]))[:3]
        if abs(shift) > 1e-8
    ]
    return {"method": METHOD, "selected_acuity": selected, "comparison_acuity": classes[alternative_index],
            "drivers": drivers} if drivers else None
