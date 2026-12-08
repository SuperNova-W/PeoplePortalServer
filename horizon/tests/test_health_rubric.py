"""T5.8 health rubric project-health-v1: bands, rules and both worked examples."""

from datetime import date

import pytest

from pipeline.health_rubric import (
    AT_RISK,
    OFF_TRACK,
    ON_TRACK,
    RUBRIC_VERSION,
    DeliveryInputs,
    Dimension,
    HealthInputs,
    Measure,
    band_evidence_gap,
    band_higher,
    band_lower,
    band_open_pr_age,
    combine,
    delivery_dimension,
    flow_dimension,
    health_status,
    ownership_dimension,
    quality_dimension,
    risk_dimension,
    score_project,
)

WEEK = date(2026, 11, 2)


def test_version_and_weights():
    assert RUBRIC_VERSION == "project-health-v1"
    dims = score_project(example_a()).dimensions
    assert [d.weight for d in dims] == [30, 20, 15, 20, 15]
    assert sum(d.weight for d in dims) == 100


# ---------------------------------------------------------------- band boundaries


@pytest.mark.parametrize(
    ("value", "band"), [(0.80, ON_TRACK), (0.7999, AT_RISK), (0.50, AT_RISK), (0.4999, OFF_TRACK)]
)
def test_supported_share_bands(value, band):
    assert band_higher(value, 0.80, 0.50) == band


@pytest.mark.parametrize(
    ("share", "count", "band"),
    [(0.10, 5, ON_TRACK), (0.11, 1, AT_RISK), (0.25, 2, AT_RISK), (0.25, 3, OFF_TRACK), (0.26, 1, OFF_TRACK)],
)
def test_evidence_gap_bands(share, count, band):
    assert band_evidence_gap(share, count) == band


@pytest.mark.parametrize(
    ("days", "band"), [(3.99, ON_TRACK), (4.0, AT_RISK), (7.0, AT_RISK), (7.01, OFF_TRACK)]
)
def test_open_pr_age_bands(days, band):
    assert band_open_pr_age(days) == band


@pytest.mark.parametrize(
    ("hours", "band"), [(48, ON_TRACK), (48.01, AT_RISK), (72, AT_RISK), (72.01, OFF_TRACK)]
)
def test_first_review_bands(hours, band):
    assert band_lower(hours, 48, 72) == band


@pytest.mark.parametrize(("merged", "band"), [(2, ON_TRACK), (1, AT_RISK), (0, OFF_TRACK)])
def test_prs_merged_bands(merged, band):
    assert band_higher(merged, 2, 1) == band


@pytest.mark.parametrize(("ratio", "band"), [(2, ON_TRACK), (2.01, AT_RISK), (4, AT_RISK), (4.01, OFF_TRACK)])
def test_open_prs_per_active_bands(ratio, band):
    assert band_lower(ratio, 2, 4) == band


@pytest.mark.parametrize(("share", "band"), [(0.90, ON_TRACK), (0.89, AT_RISK), (0.70, AT_RISK), (0.69, OFF_TRACK)])
def test_approved_share_bands(share, band):
    assert band_higher(share, 0.90, 0.70) == band


@pytest.mark.parametrize(("share", "band"), [(0.50, ON_TRACK), (0.51, AT_RISK), (0.70, AT_RISK), (0.71, OFF_TRACK)])
def test_top_owner_bands(share, band):
    assert band_lower(share, 0.50, 0.70) == band


@pytest.mark.parametrize(("share", "band"), [(0.20, ON_TRACK), (0.21, AT_RISK), (0.40, AT_RISK), (0.41, OFF_TRACK)])
def test_former_member_bands(share, band):
    assert band_lower(share, 0.20, 0.40) == band


@pytest.mark.parametrize(("share", "band"), [(0.60, ON_TRACK), (0.59, AT_RISK), (0.40, AT_RISK), (0.39, OFF_TRACK)])
def test_active_engineer_bands(share, band):
    assert band_higher(share, 0.60, 0.40) == band


@pytest.mark.parametrize(("delta", "band"), [(-2, ON_TRACK), (0, ON_TRACK), (1, AT_RISK), (2, OFF_TRACK)])
def test_risk_delta_bands(delta, band):
    assert risk_dimension(2 + delta, 2).measures[0].band == band


@pytest.mark.parametrize(
    ("score", "status"),
    [(75, "on_track"), (74.99, "at_risk"), (50, "at_risk"), (49.99, "off_track"), (None, "insufficient_data")],
)
def test_status_cut_offs(score, status):
    assert health_status(score) == status


# ---------------------------------------------------------------- rules


def test_worst_measure_decides_and_skipped_measures_are_not_zero():
    dim = Dimension(
        "flow",
        20,
        [Measure("a", "lower", 1, ON_TRACK), Measure("b", "lower", 9, AT_RISK), Measure("c", "lower", skipped_reason="x")],
    )
    assert dim.score == 50


def test_dimension_with_no_scored_measures_is_missing():
    dim = Dimension("flow", 20, [Measure("a", "lower", skipped_reason="no_open_prs")])
    assert dim.score is None
    assert dim.effective_missing_reason() == "no_scored_measures"


def test_delivery_missing_without_sow_or_due_tasks():
    assert delivery_dimension(DeliveryInputs(False, 5, 5, 0)).missing_reason == "no_sow"
    assert delivery_dimension(DeliveryInputs(True, 0, 0, 0)).missing_reason == "no_tasks_due"


def test_flow_missing_when_fewer_than_three_prs_touched():
    flow = {"prs_touched": 2, "prs_merged": 2, "median_time_to_first_review_hours": 1}
    assert flow_dimension(flow, {}).missing_reason == "too_few_prs"
    assert flow_dimension({**flow, "prs_touched": 3}, {}).present


def test_open_prs_per_active_skipped_with_no_active_contributors():
    flow = {"prs_touched": 3, "open_prs_end_of_week": 4, "prs_merged": 2}
    measure = flow_dimension(flow, {"active_contributors": 0}).measures[3]
    assert measure.skipped_reason == "no_active_contributors"


def test_quality_missing_with_no_merges_and_context_measures_never_scored():
    assert quality_dimension({"prs_merged": 0}).missing_reason == "no_merged_prs"
    dim = quality_dimension({"prs_merged": 2, "merged_prs_approved_share": 1.0, "changes_requested_share": 0.9})
    by_key = {m.key: m for m in dim.measures}
    assert by_key["changes_requested_share"].score is None
    assert by_key["build_success_rate"].direction == "unavailable"
    assert by_key["incident_count"].direction == "unavailable"
    assert dim.score == 100


def test_ownership_missing_rules_and_small_team():
    good = {"top_owner_share": 0.9, "former_member_line_share": 0.0, "active_engineers": 2, "team_size_engineering": 2}
    assert ownership_dimension(good, False, True).missing_reason == "no_ownership_run"
    assert ownership_dimension(good, True, False).missing_reason == "no_project_members"
    dim = ownership_dimension(good, True, True)
    assert dim.measures[0].skipped_reason == "small_team"  # 0.9 would be off track
    assert dim.score == 100


def test_active_engineer_share_skipped_with_no_engineers():
    dim = ownership_dimension({"team_size_engineering": 0, "active_engineers": 0}, True, True)
    assert dim.measures[2].skipped_reason == "no_engineers"


def test_risk_missing_without_findings_or_previous_run():
    assert risk_dimension(None, 2).missing_reason == "no_sow_findings"
    assert risk_dimension(3, None).missing_reason == "no_previous_run"


def test_weights_are_rescaled_over_present_dimensions():
    dims = [
        Dimension("delivery", 30, [Measure("x", "higher", 1, ON_TRACK)]),
        Dimension("flow", 20, [Measure("x", "lower", 1, OFF_TRACK)]),
        Dimension("quality", 15, [Measure("x", "higher", 1, AT_RISK)]),
        Dimension("ownership", 20, [], "no_project_members"),
        Dimension("risk", 15, [], "no_previous_run"),
    ]
    result = combine(dims, WEEK)
    assert result.coverage == pytest.approx(0.65)
    assert result.health_score == pytest.approx((30 * 100 + 20 * 0 + 15 * 50) / 65)


def _dims(present):
    weights = (("delivery", 30), ("flow", 20), ("quality", 15), ("ownership", 20), ("risk", 15))
    return [
        Dimension(key, weight, [Measure("x", "higher", 1, ON_TRACK)])
        if key in present
        else Dimension(key, weight, [], "missing")
        for key, weight in weights
    ]


def test_no_score_under_sixty_percent_coverage():
    under = combine(_dims({"flow", "ownership", "risk"}), WEEK)  # Example B: 55%
    assert under.coverage == pytest.approx(0.55)
    assert under.health_score is None
    assert under.health_status == "insufficient_data"

    over = combine(_dims({"delivery", "flow", "quality"}), WEEK)  # 65%
    assert over.health_score == 100
    assert over.health_status == "on_track"


def test_coverage_of_exactly_sixty_percent_is_scored():
    dims = [
        Dimension("delivery", 30, [Measure("x", "higher", 1, ON_TRACK)]),
        Dimension("quality", 15, [Measure("x", "higher", 1, AT_RISK)]),
        Dimension("risk", 15, [Measure("x", "lower", 0, ON_TRACK)]),
        Dimension("flow", 20, [], "too_few_prs"),
        Dimension("ownership", 20, [], "no_ownership_run"),
    ]
    result = combine(dims, WEEK)
    assert result.coverage == pytest.approx(0.60)
    assert result.health_score == pytest.approx((30 * 100 + 15 * 50 + 15 * 100) / 60)


# ---------------------------------------------------------------- worked examples


def example_a(**changes) -> HealthInputs:
    values = {
        "reporting_week": WEEK,
        "delivery": DeliveryInputs(has_sow=True, tasks_due=8, supported_due=5, evidence_gap_past_due=2),
        "flow": {
            "prs_touched": 6,
            "median_open_pr_age_days": 4.6,
            "median_time_to_first_review_hours": 30,
            "prs_merged": 3,
            "open_prs_end_of_week": 6,
            "merged_prs_approved_share": 1.0,
        },
        "ownership": {
            "top_owner_share": 0.45,
            "former_member_line_share": 0.10,
            "active_engineers": 4,
            "team_size_engineering": 5,
            "active_contributors": 4,
        },
        "has_ownership_run": True,
        "has_members": True,
        "risk_count_now": 3,
        "risk_count_previous": 2,
    }
    values.update(changes)
    return HealthInputs(**values)


def test_worked_example_a():
    result = score_project(example_a())
    scores = {d.key: d.score for d in result.dimensions}
    assert scores == {"delivery": 50, "flow": 50, "quality": 100, "ownership": 100, "risk": 50}
    assert result.coverage == 1.0
    assert result.health_score == pytest.approx(67.5)
    assert result.health_status == "at_risk"


def test_worked_example_b_no_sow():
    result = score_project(
        example_a(delivery=DeliveryInputs(False, 0, 0, 0), risk_count_now=None)
    )
    scores = {d.key: d.score for d in result.dimensions}
    assert scores == {"delivery": None, "flow": 50, "quality": 100, "ownership": 100, "risk": None}
    assert result.coverage == pytest.approx(0.55)
    assert result.health_score is None
    assert result.health_status == "insufficient_data"
    # The dimension scores are still stored for the page.
    stored = {d["key"]: d["score"] for d in result.dimensions_json()}
    assert stored["flow"] == 50
