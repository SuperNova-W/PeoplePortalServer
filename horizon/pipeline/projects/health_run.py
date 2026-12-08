"""Glue for T5.8: turn one project's inputs and metric rows into flags, health and documents.

Pure functions only. The Dagster assets in pipeline/assets/project_health.py
call these and the publisher stores the results.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from typing import Protocol

from ..health_rubric import DeliveryInputs, HealthInputs, HealthResult, score_project
from .read_models import build_detail_document, build_summary_row, build_timeline_document
from .risk_flags import (
    RiskFlag,
    RiskInputs,
    RiskRules,
    TaskState,
    local_today,
    risk_flags,
    task_summary,
)
from .metrics_flow import FlowMetric
from .metrics_ownership import OWNERSHIP_METRIC_KEYS
from .publish import ProjectOutput
from .run_inputs import ProjectInputs, RunInputs

BLOCKING_SEVERITIES = frozenset({"warning", "critical"})


class MetricRow(Protocol):
    project_pk: str
    week_start: date
    metric_key: str
    value: float | None


def rows_by_project(rows: Iterable[MetricRow]) -> dict[str, list[FlowMetric]]:
    grouped: dict[str, list[FlowMetric]] = defaultdict(list)
    for row in rows:
        grouped[row.project_pk].append(
            FlowMetric(row.week_start, row.metric_key, row.value, getattr(row, "missing_reason", None))
        )
    return grouped


def reporting_week(today: date) -> date:
    """w*: the latest week (Monday start) whose Sunday is on or before today."""
    last_sunday = today - timedelta(days=(today.weekday() + 1) % 7)
    return last_sunday - timedelta(days=6)


def values_at(rows: list[FlowMetric], week: date) -> dict[str, float | None]:
    return {row.metric_key: row.value for row in rows if row.week_start == week}


def ownership_values(rows: list[FlowMetric]) -> dict[str, float | None]:
    """This run's T5.7 metrics (one week per run; the newest wins if there are more)."""
    latest: dict[str, tuple[date, float | None]] = {}
    for row in rows:
        if row.metric_key in OWNERSHIP_METRIC_KEYS:
            if row.metric_key not in latest or row.week_start > latest[row.metric_key][0]:
                latest[row.metric_key] = (row.week_start, row.value)
    return {key: value for key, (_, value) in latest.items()}


def complete_week_values(rows: list[FlowMetric], key: str, today: date) -> list[tuple[date, float | None]]:
    """(week_start, value) of ``key`` for weeks whose Sunday is on or before today."""
    return [
        (row.week_start, row.value)
        for row in rows
        if row.metric_key == key and row.week_start + timedelta(days=6) <= today
    ]


def delivery_inputs(project: ProjectInputs, today: date) -> DeliveryInputs:
    states = [task.state() for task in project.tasks]
    due = [t for t in states if t.due_date is not None and t.due_date <= today]
    supported = [t for t in due if t.evidence_state == "supported" or t.override_completion == "done"]
    gap = [
        t
        for t in states
        if t.due_date is not None
        and t.due_date < today
        and t.completion != "done"
        and t.evidence_state in ("uncertain", "none")
    ]
    return DeliveryInputs(
        has_sow=project.has_sow,
        tasks_due=len(due),
        supported_due=len(supported),
        evidence_gap_past_due=len(gap),
    )


def risk_count(project: ProjectInputs, flags: list[RiskFlag]) -> int | None:
    """N(run): warning/critical flags plus open evidence_gap findings; None without findings."""
    if project.findings is None:
        return None
    blocking = sum(1 for f in flags if f.severity in BLOCKING_SEVERITIES)
    gaps = sum(
        1 for f in project.findings if f.finding_type == "evidence_gap" and f.review_status == "open"
    )
    return blocking + gaps


def project_flags(
    project: ProjectInputs, weekly: list[FlowMetric], as_of: datetime, rules: RiskRules
) -> list[RiskFlag]:
    today = local_today(as_of)
    ownership = ownership_values(weekly)
    inputs = RiskInputs(
        as_of=as_of,
        window_start=project.window_start,
        has_sow=project.has_sow,
        tasks=[task.state() for task in project.tasks],
        merged_at=project.merged_at,
        weekly_first_review_hours=complete_week_values(weekly, "median_time_to_first_review_hours", today),
        bus_factor_50=ownership.get("bus_factor_50"),
        team_size_engineering=ownership.get("team_size_engineering"),
        unresolved_identity_share=ownership.get("unresolved_identity_share"),
    )
    return risk_flags(inputs, rules)


def project_health(
    project: ProjectInputs, weekly: list[FlowMetric], flags: list[RiskFlag], as_of: datetime
) -> HealthResult:
    today = local_today(as_of)
    week = reporting_week(today)
    return score_project(
        HealthInputs(
            reporting_week=week,
            delivery=delivery_inputs(project, today),
            flow=values_at(weekly, week),
            ownership=ownership_values(weekly),
            has_ownership_run=project.has_ownership_run,
            has_members=bool(project.members),
            risk_count_now=risk_count(project, flags),
            risk_count_previous=project.previous_risk_count,
        )
    )


def build_output(
    *,
    run_id: str,
    run: RunInputs,
    as_of: datetime,
    project: ProjectInputs,
    weekly: list[FlowMetric],
    flags: list[RiskFlag],
    health: HealthResult,
) -> ProjectOutput:
    summary = task_summary([task.state() for task in project.tasks], local_today(as_of))
    return ProjectOutput(
        project_pk=project.project_pk,
        flags=flags,
        health=health,
        summary=build_summary_row(
            run_id=run_id,
            season_type=run.season_type,
            season_year=run.season_year,
            as_of=as_of,
            project=project,
            summary=summary,
            flags=flags,
            health=health,
        ),
        detail=build_detail_document(
            run_id=run_id,
            as_of=as_of,
            project=project,
            weekly_metrics=[row for row in weekly if row.metric_key not in OWNERSHIP_METRIC_KEYS],
            ownership=ownership_values(weekly),
            health=health,
            flags=flags,
        ),
        timeline=build_timeline_document(run_id=run_id, as_of=as_of, project=project, summary=summary),
    )


def active_projects(run: RunInputs) -> list[ProjectInputs]:
    return [project for project in run.projects if not project.archived]


__all__ = [
    "TaskState",
    "active_projects",
    "build_output",
    "project_flags",
    "project_health",
    "reporting_week",
    "rows_by_project",
]
