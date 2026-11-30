"""Age-band rates use the same definitions as the frozen serving-policy replay."""
import pytest

from scripts.evaluate_serving_policy import adult_age_breakdown


def test_adult_age_bands_use_the_safeguard_and_weight_the_overall_rate_by_case():
    ages = [15, 16, 39, 40, 64, 65, 74, 75, 110, 110]
    safe_categories = [1, 4, 3, 2, 1, 5, 2, 3, 4, 3]
    pairs = [
        {"reference_category": 3, "ml_category": 3, "ml_safety_category": safe}
        for safe in safe_categories
    ]
    report = adult_age_breakdown(ages, pairs)

    assert report["output"] == "ml_safety_category"
    assert report["under_16_excluded"] == 1
    assert [
        (row["age_band"], row["evaluated_cases"], row["undertriaged"], row["overtriaged"])
        for row in report["bands"]
    ] == [("16\u201339", 2, 1, 0), ("40\u201364", 2, 0, 2), ("65\u201374", 2, 1, 1), ("75+", 3, 1, 0)]
    assert report["overall"] == {
        "evaluated_cases": 9,
        "undertriaged": 3,
        "overtriaged": 3,
        "undertriage_rate": 3 / 9,
        "overtriage_rate": 3 / 9,
    }


def test_no_adult_cases_have_undefined_rates():
    report = adult_age_breakdown([15], [{"reference_category": 3, "ml_safety_category": 3}])
    for row in [report["overall"], *report["bands"]]:
        assert row["evaluated_cases"] == 0
        assert row["undertriage_rate"] is None
        assert row["overtriage_rate"] is None


@pytest.mark.parametrize("ages", [[], [float("nan")], [float("inf")], [[16]]])
def test_unusable_or_misaligned_ages_are_rejected(ages):
    with pytest.raises(ValueError, match="one finite age"):
        adult_age_breakdown(ages, [{"reference_category": 3, "ml_safety_category": 3}])
