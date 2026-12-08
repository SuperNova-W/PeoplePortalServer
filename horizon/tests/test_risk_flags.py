"""T5.8 risk flags and task summary, including every rule's boundary."""

from datetime import date, datetime, timedelta, timezone

import pytest

from pipeline.projects.risk_flags import (
    RiskInputs,
    TaskState,
    load_risk_rules,
    local_today,
    no_recent_merges_flag,
    no_sow_flag,
    overdue_tasks_flag,
    review_bottleneck_flag,
    risk_counts,
    risk_flags,
    single_owner_flag,
    task_summary,
    unresolved_identities_flag,
)

RULES = load_risk_rules()
TODAY = date(2026, 11, 8)
AS_OF = datetime(2026, 11, 9, 4, 59, tzinfo=timezone.utc)  # Sun Nov 8, 23:59 New York
WINDOW_START = date(2026, 8, 31)


def task(key, due, completion, timeline, evidence="none", order=0):
    value = {"done": 1.0, "partial": 0.5, "not_done": 0.0}[completion]
    return TaskState(key, key, due, order, completion, value, timeline, evidence)


# The T4.4 / T5.8 worked example.
EXAMPLE = [
    task("T1", date(2026, 10, 1), "done", "done", "supported", 1),
    task("T2", date(2026, 10, 15), "done", "done", "supported", 2),
    task("T3", date(2026, 11, 1), "partial", "overdue", "uncertain", 3),
    task("T4", date(2026, 11, 5), "not_done", "overdue", "none", 4),
    task("T5", date(2026, 12, 1), "done", "done", "supported", 5),
]


def test_rules_file_is_risk_v1():
    assert RULES.rules_version == "risk-v1"
    assert RULES.overdue_critical_share == 0.25


def test_local_today_uses_new_york_time():
    assert local_today(AS_OF) == TODAY


def test_worked_example_summary_and_critical_overdue():
    summary = task_summary(EXAMPLE, TODAY)
    assert summary.tasks_total == 5
    assert summary.tasks_due == 4
    assert summary.tasks_done == 3
    assert summary.tasks_partial == 1
    assert summary.tasks_overdue == 2
    assert summary.percent_complete == pytest.approx(0.70)

    flag = overdue_tasks_flag(EXAMPLE, TODAY, RULES)
    assert flag.severity == "critical"  # 2 / 4 = 0.5 > 0.25
    assert flag.evidence["task_keys"] == ["T3", "T4"]
    assert "2 of 4" in flag.message


def test_no_tasks_summary_is_zero_not_an_error():
    summary = task_summary([], TODAY)
    assert summary.percent_complete == 0.0
    assert summary.tasks_total == 0


def test_task_due_today_is_due_but_not_past_due():
    tasks = [task("T", TODAY, "not_done", "not_started")]
    assert task_summary(tasks, TODAY).tasks_due == 1
    assert overdue_tasks_flag(tasks, TODAY, RULES) is None


@pytest.mark.parametrize(
    ("overdue_count", "on_time_count", "expected"),
    [
        (0, 5, None),
        (1, 4, "warning"),  # 1/5 = 0.20, not > 0.25
        (1, 3, "warning"),  # 1/4 = 0.25 is not more than 0.25
        (2, 6, "warning"),  # 2/8 = 0.25 exactly: not critical
        (2, 5, "critical"),  # 2/7 = 0.29 > 0.25
        (3, 20, "critical"),  # 3 or more is always critical
    ],
)
def test_overdue_boundaries(overdue_count, on_time_count, expected):
    tasks = [task(f"O{i}", date(2026, 11, 1), "not_done", "overdue") for i in range(overdue_count)]
    tasks += [task(f"D{i}", date(2026, 10, 1), "done", "done") for i in range(on_time_count)]
    flag = overdue_tasks_flag(tasks, TODAY, RULES)
    assert (flag.severity if flag else None) == expected


def test_no_sow_boundary_is_21_days():
    assert no_sow_flag(False, WINDOW_START, WINDOW_START + timedelta(days=20), RULES) is None
    flag = no_sow_flag(False, WINDOW_START, WINDOW_START + timedelta(days=21), RULES)
    assert flag.severity == "warning"
    assert no_sow_flag(True, WINDOW_START, TODAY, RULES) is None


def test_no_recent_merges_window_is_open_at_the_start_and_closed_at_as_of():
    assert no_recent_merges_flag([AS_OF - timedelta(days=14)], WINDOW_START, AS_OF, RULES) is not None
    assert no_recent_merges_flag([AS_OF - timedelta(days=13, hours=23)], WINDOW_START, AS_OF, RULES) is None
    assert no_recent_merges_flag([AS_OF], WINDOW_START, AS_OF, RULES) is None
    assert no_recent_merges_flag([AS_OF + timedelta(minutes=1)], WINDOW_START, AS_OF, RULES) is not None


def test_no_recent_merges_waits_14_days_after_window_start():
    window_start = date(2026, 10, 26)  # today is day 13
    assert no_recent_merges_flag([], window_start, AS_OF, RULES) is None
    assert no_recent_merges_flag([], date(2026, 10, 25), AS_OF, RULES) is not None


def test_review_bottleneck_needs_two_consecutive_complete_weeks_over_72():
    w1, w2, w3 = date(2026, 10, 19), date(2026, 10, 26), date(2026, 11, 2)
    assert review_bottleneck_flag([(w2, 80.0), (w3, 73.0)], RULES).severity == "warning"
    assert review_bottleneck_flag([(w2, 80.0), (w3, 72.0)], RULES) is None  # 72 is not > 72
    assert review_bottleneck_flag([(w2, 80.0), (w3, None)], RULES) is None
    assert review_bottleneck_flag([(w3, 90.0)], RULES) is None
    # Only the last two weeks count, whatever the order they come in.
    assert review_bottleneck_flag([(w3, 90.0), (w1, 10.0), (w2, 90.0)], RULES) is not None
    assert review_bottleneck_flag([(w3, 90.0), (w1, 90.0), (w2, 10.0)], RULES) is None


def test_single_owner_needs_bus_factor_one_and_three_engineers():
    assert single_owner_flag(1.0, 3.0, RULES).severity == "warning"
    assert single_owner_flag(1.0, 2.0, RULES) is None
    assert single_owner_flag(2.0, 5.0, RULES) is None
    assert single_owner_flag(None, 5.0, RULES) is None


def test_unresolved_identities_is_info_above_twenty_percent():
    assert unresolved_identities_flag(0.20, RULES) is None
    assert unresolved_identities_flag(0.21, RULES).severity == "info"
    assert unresolved_identities_flag(None, RULES) is None


def test_all_flags_carry_the_rules_version_and_counts_add_up():
    inputs = RiskInputs(
        as_of=AS_OF,
        window_start=WINDOW_START,
        has_sow=False,
        tasks=EXAMPLE,
        merged_at=[],
        weekly_first_review_hours=[(date(2026, 10, 26), 100.0), (date(2026, 11, 2), 100.0)],
        bus_factor_50=1.0,
        team_size_engineering=4.0,
        unresolved_identity_share=0.5,
    )
    flags = risk_flags(inputs, RULES)
    assert {f.flag_key for f in flags} == {
        "overdue_tasks",
        "no_sow",
        "no_recent_merges",
        "review_bottleneck",
        "single_owner",
        "unresolved_identities",
    }
    assert all(f.evidence["rules_version"] == "risk-v1" for f in flags)
    assert risk_counts(flags) == {"info": 1, "warning": 4, "critical": 1}
