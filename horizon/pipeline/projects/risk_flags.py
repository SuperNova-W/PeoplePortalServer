"""Pure T5.8 risk flag and task summary calculations. No LLM, no database.

Thresholds come from risk_rules.yaml (rules_version risk-v1). Every message is
one sentence a project lead can act on, and cites the numbers behind it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from .metrics_flow import PROJECT_TIMEZONE

RULES_FILE = Path(__file__).parent / "risk_rules.yaml"
SEVERITIES = ("info", "warning", "critical")


@dataclass(frozen=True)
class RiskRules:
    rules_version: str
    overdue_warning_min: int
    overdue_critical_min: int
    overdue_critical_share: float
    no_sow_grace_days: int
    no_recent_merges_window_days: int
    no_recent_merges_grace_days: int
    review_bottleneck_hours: float
    review_bottleneck_weeks: int
    single_owner_bus_factor: int
    single_owner_min_team: int
    unresolved_max_share: float


def load_risk_rules(path: Path | str = RULES_FILE) -> RiskRules:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return RiskRules(
        rules_version=raw["rules_version"],
        overdue_warning_min=int(raw["overdue_tasks"]["warning_min_overdue"]),
        overdue_critical_min=int(raw["overdue_tasks"]["critical_min_overdue"]),
        overdue_critical_share=float(raw["overdue_tasks"]["critical_overdue_share"]),
        no_sow_grace_days=int(raw["no_sow"]["grace_days"]),
        no_recent_merges_window_days=int(raw["no_recent_merges"]["window_days"]),
        no_recent_merges_grace_days=int(raw["no_recent_merges"]["grace_days"]),
        review_bottleneck_hours=float(raw["review_bottleneck"]["max_median_first_review_hours"]),
        review_bottleneck_weeks=int(raw["review_bottleneck"]["consecutive_weeks"]),
        single_owner_bus_factor=int(raw["single_owner"]["bus_factor"]),
        single_owner_min_team=int(raw["single_owner"]["min_team_size_engineering"]),
        unresolved_max_share=float(raw["unresolved_identities"]["max_unresolved_share"]),
    )


@dataclass(frozen=True)
class TaskState:
    """One SOW task (T5.3) with this run's status (T5.4, overrides already applied)."""

    task_id: str
    task_key: str
    due_date: date | None
    sort_order: int
    completion: str  # done | partial | not_done
    completion_value: float  # 1, 0.5, 0
    timeline_status: str  # done | in_progress | not_started | overdue
    evidence_state: str  # supported | uncertain | none
    override_completion: str | None = None  # the latest override's completion, if any


@dataclass(frozen=True)
class RiskFlag:
    """One horizon_projects.project_risk_flags row, minus run_id and project_pk."""

    flag_key: str
    severity: str
    message: str
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TaskSummary:
    tasks_total: int
    tasks_due: int
    tasks_done: int
    tasks_partial: int
    tasks_overdue: int
    percent_complete: float


def local_today(as_of: datetime) -> date:
    """today = local_date(as_of) in America/New_York."""
    return as_of.astimezone(PROJECT_TIMEZONE).date()


def past_due(tasks: list[TaskState], today: date) -> list[TaskState]:
    """D: tasks with due_date < today."""
    return [t for t in tasks if t.due_date is not None and t.due_date < today]


def overdue(tasks: list[TaskState], today: date) -> list[TaskState]:
    """Over: past-due tasks whose timeline_status is overdue."""
    return [t for t in past_due(tasks, today) if t.timeline_status == "overdue"]


def task_summary(tasks: list[TaskState], today: date) -> TaskSummary:
    total = len(tasks)
    return TaskSummary(
        tasks_total=total,
        tasks_due=sum(1 for t in tasks if t.due_date is not None and t.due_date <= today),
        tasks_done=sum(1 for t in tasks if t.completion_value == 1),
        tasks_partial=sum(1 for t in tasks if t.completion_value == 0.5),
        tasks_overdue=len(overdue(tasks, today)),
        percent_complete=(sum(t.completion_value for t in tasks) / total) if total else 0.0,
    )


def overdue_tasks_flag(tasks: list[TaskState], today: date, rules: RiskRules) -> RiskFlag | None:
    due = past_due(tasks, today)
    over = overdue(tasks, today)
    share = len(over) / len(due) if due else 0.0
    evidence = {
        "overdue": len(over),
        "past_due": len(due),
        "overdue_share": share,
        "task_keys": [t.task_key for t in over],
    }
    keys = ", ".join(t.task_key for t in over)
    if len(over) >= rules.overdue_critical_min or (due and share > rules.overdue_critical_share):
        severity = "critical"
    elif len(over) >= rules.overdue_warning_min:
        severity = "warning"
    else:
        return None
    message = (
        f"{len(over)} of {len(due)} past-due SOW tasks are not marked done ({keys}); "
        "check whether they are finished or need a new date."
    )
    return RiskFlag("overdue_tasks", severity, message, evidence)


def no_sow_flag(has_sow: bool, window_start: date, today: date, rules: RiskRules) -> RiskFlag | None:
    deadline = window_start + timedelta(days=rules.no_sow_grace_days)
    if has_sow or today < deadline:
        return None
    days = (today - window_start).days
    message = (
        f"No SOW has been uploaded {days} days into the semester (expected within "
        f"{rules.no_sow_grace_days} days); upload it in People Portal so progress can be tracked."
    )
    return RiskFlag("no_sow", "warning", message, {"days_since_window_start": days})


def no_recent_merges_flag(
    merged_at: list[datetime], window_start: date, as_of: datetime, rules: RiskRules
) -> RiskFlag | None:
    today = local_today(as_of)
    if today < window_start + timedelta(days=rules.no_recent_merges_grace_days):
        return None
    since = as_of - timedelta(days=rules.no_recent_merges_window_days)
    recent = [m for m in merged_at if since < m <= as_of]
    if recent:
        return None
    last = max((m for m in merged_at if m <= as_of), default=None)
    message = (
        f"No pull request has been merged in the last {rules.no_recent_merges_window_days} days; "
        "check whether finished work is waiting for review or merge."
    )
    evidence = {
        "window_days": rules.no_recent_merges_window_days,
        "last_merged_at": last.isoformat() if last else None,
    }
    return RiskFlag("no_recent_merges", "warning", message, evidence)


def review_bottleneck_flag(
    weekly_first_review_hours: list[tuple[date, float | None]], rules: RiskRules
) -> RiskFlag | None:
    """``weekly_first_review_hours``: (week_start, value) for complete weeks only, any order."""
    recent = sorted(weekly_first_review_hours)[-rules.review_bottleneck_weeks :]
    if len(recent) < rules.review_bottleneck_weeks:
        return None
    if any(value is None or value <= rules.review_bottleneck_hours for _, value in recent):
        return None
    hours = " and ".join(f"{value:.0f}" for _, value in recent)
    message = (
        f"Median time to first review was {hours} hours in the last {len(recent)} complete weeks "
        f"(over {rules.review_bottleneck_hours:.0f}); agree on who reviews new PRs and how fast."
    )
    evidence = {"weeks": [{"week_start": w.isoformat(), "hours": v} for w, v in recent]}
    return RiskFlag("review_bottleneck", "warning", message, evidence)


def single_owner_flag(
    bus_factor_50: float | None, team_size_engineering: float | None, rules: RiskRules
) -> RiskFlag | None:
    if bus_factor_50 is None or team_size_engineering is None:
        return None
    if bus_factor_50 != rules.single_owner_bus_factor:
        return None
    if team_size_engineering < rules.single_owner_min_team:
        return None
    message = (
        f"One person wrote over half of the surviving code on a team of "
        f"{int(team_size_engineering)} engineers; spread knowledge through reviews and pairing."
    )
    evidence = {"bus_factor_50": bus_factor_50, "team_size_engineering": team_size_engineering}
    return RiskFlag("single_owner", "warning", message, evidence)


def unresolved_identities_flag(share: float | None, rules: RiskRules) -> RiskFlag | None:
    if share is None or share <= rules.unresolved_max_share:
        return None
    message = (
        f"{share:.0%} of the code's lines come from Git identities that do not match a member, "
        "so the ownership numbers may be unreliable; ask members to commit with their club email."
    )
    return RiskFlag("unresolved_identities", "info", message, {"unresolved_identity_share": share})


@dataclass(frozen=True)
class RiskInputs:
    """Everything the flags need for one project in one run."""

    as_of: datetime
    window_start: date
    has_sow: bool
    tasks: list[TaskState]
    merged_at: list[datetime]  # merged_at of every merged PR in R(P)
    weekly_first_review_hours: list[tuple[date, float | None]]  # complete weeks only
    bus_factor_50: float | None
    team_size_engineering: float | None
    unresolved_identity_share: float | None


def risk_flags(inputs: RiskInputs, rules: RiskRules) -> list[RiskFlag]:
    today = local_today(inputs.as_of)
    candidates = [
        overdue_tasks_flag(inputs.tasks, today, rules),
        no_sow_flag(inputs.has_sow, inputs.window_start, today, rules),
        no_recent_merges_flag(inputs.merged_at, inputs.window_start, inputs.as_of, rules),
        review_bottleneck_flag(inputs.weekly_first_review_hours, rules),
        single_owner_flag(inputs.bus_factor_50, inputs.team_size_engineering, rules),
        unresolved_identities_flag(inputs.unresolved_identity_share, rules),
    ]
    flags = [flag for flag in candidates if flag is not None]
    for flag in flags:
        flag.evidence["rules_version"] = rules.rules_version
    return flags


def risk_counts(flags: list[RiskFlag]) -> dict[str, int]:
    counts = dict.fromkeys(SEVERITIES, 0)
    for flag in flags:
        counts[flag.severity] += 1
    return counts
