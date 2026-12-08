"""T5.8 read models: the documents and summary row the website shows for a project.

``ProjectDetailDocument`` and ``ProjectSowTimelineDocument`` are the exact shapes
stored in horizon_api.project_detail.document and
horizon_api.project_sow_timeline.document; the API returns them unchanged and
T6.3 uses the same field names. The builders are pure, so the publisher and the
tests share one definition of what the project page shows.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..health_rubric import HealthResult
from .metrics_flow import FLOW_METRIC_KEYS, FlowMetric
from .metrics_review import REVIEW_METRIC_KEYS
from .risk_flags import RiskFlag, TaskSummary, risk_counts
from .run_inputs import Finding, Member, ProjectInputs, Task

Severity = Literal["info", "warning", "critical"]
HealthStatus = Literal["on_track", "at_risk", "off_track", "insufficient_data"]

# Labels and units for the weekly series on the project page (T5.5 and T5.6 metrics).
METRIC_LABELS: dict[str, tuple[str, str]] = {
    "prs_opened": ("PRs opened", "PRs"),
    "prs_merged": ("PRs merged", "PRs"),
    "prs_touched": ("PRs opened or merged", "PRs"),
    "open_prs_end_of_week": ("Open PRs at end of week", "PRs"),
    "median_open_pr_age_days": ("Median open PR age", "days"),
    "median_time_to_first_review_hours": ("Median time to first review", "hours"),
    "median_time_to_merge_hours": ("Median time to merge", "hours"),
    "merged_prs_without_review_share": ("Merged PRs without review", "share"),
    "changes_requested_share": ("Reviewed PRs with changes requested", "share"),
    "reviews_per_merged_pr": ("Reviews per merged PR", "reviews"),
    "distinct_reviewers": ("Distinct reviewers", "people"),
    "merged_prs_approved_share": ("Merged PRs approved before merge", "share"),
}
SERIES_KEYS = tuple(key for key in (*FLOW_METRIC_KEYS, *REVIEW_METRIC_KEYS) if key in METRIC_LABELS)


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, allow_inf_nan=False)


# ---------------------------------------------------------------- project_detail


class MetricSeries(_Contract):
    weeks: list[str]
    series: dict[str, list[float | None]]
    labels: dict[str, str]
    units: dict[str, str]


class Ownership(_Contract):
    bus_factor_50: float | None = Field(alias="busFactor50")
    top_owner_share: float | None = Field(alias="topOwnerShare", ge=0, le=1)
    active_contributors: float | None = Field(alias="activeContributors", ge=0)
    team_size_engineering: float | None = Field(alias="teamSizeEngineering", ge=0)
    unresolved_identity_share: float | None = Field(alias="unresolvedIdentityShare", ge=0, le=1)


class HealthMeasure(_Contract):
    key: str
    direction: Literal["higher", "lower", "context", "unavailable"]
    value: float | None
    band: Literal["on_track", "at_risk", "off_track"] | None
    score: float | None = Field(ge=0, le=100)
    skipped_reason: str | None = Field(alias="skippedReason")


class HealthDimension(_Contract):
    key: Literal["delivery", "flow", "quality", "ownership", "risk"]
    weight: int
    score: float | None = Field(ge=0, le=100)
    missing_reason: str | None = Field(alias="missingReason")
    measures: list[HealthMeasure]


class Health(_Contract):
    rubric_version: str = Field(alias="rubricVersion")
    reporting_week: str = Field(alias="reportingWeek")
    score: float | None = Field(ge=0, le=100)
    status: HealthStatus
    coverage: float = Field(ge=0, le=1)
    dimensions: list[HealthDimension]


class DetailRiskFlag(_Contract):
    key: str
    severity: Severity
    message: str
    evidence: dict[str, Any]


class PrRef(_Contract):
    repository: str
    number: int


class DetailFinding(_Contract):
    finding_id: str = Field(alias="findingId")
    type: Literal["milestone_risk", "uncovered_scope", "unplanned_work", "evidence_gap", "other"]
    severity: Severity
    summary: str
    task_keys: list[str] = Field(alias="taskKeys")
    pr_refs: list[PrRef] = Field(alias="prRefs")
    review_status: Literal["open", "accepted", "dismissed"] = Field(alias="reviewStatus")


class ProjectDetailDocument(_Contract):
    run_id: str = Field(alias="runId")
    as_of: str = Field(alias="asOf")
    project_pk: str = Field(alias="projectPk")
    friendly_name: str = Field(alias="friendlyName")
    metrics: MetricSeries
    ownership: Ownership
    health: Health
    risk_flags: list[DetailRiskFlag] = Field(alias="riskFlags")
    findings: list[DetailFinding]


# ---------------------------------------------------------------- project_sow_timeline


class TimelineSow(_Contract):
    sow_id: str = Field(alias="sowId")
    file_name: str = Field(alias="fileName")
    uploaded_at: str = Field(alias="uploadedAt")


class TimelineProgress(_Contract):
    total: int = Field(ge=0)
    done: int = Field(ge=0)
    partial: int = Field(ge=0)
    not_started: int = Field(alias="notStarted", ge=0)
    overdue: int = Field(ge=0)
    percent_complete: float = Field(alias="percentComplete", ge=0, le=1)


class TimelineOwner(_Contract):
    user_pk: str = Field(alias="userPk")
    name: str


class TimelineMatchedPr(_Contract):
    repository: str
    number: int
    title: str
    url: str
    merged: bool
    merged_at: str | None = Field(alias="mergedAt")
    confidence: Literal["high", "medium", "low"]
    reason: str


class TimelineOverride(_Contract):
    completion: Literal["done", "partial", "not_done"] | None
    reason: str
    set_by: str = Field(alias="setBy")
    set_at: str = Field(alias="setAt")


class TimelineTask(_Contract):
    task_id: str = Field(alias="taskId")
    task_key: str = Field(alias="taskKey")
    title: str
    description: str
    acceptance_criteria: str = Field(alias="acceptanceCriteria")
    milestone: str | None
    due_date: str | None = Field(alias="dueDate")
    due_date_source: Literal["stated", "inferred", "none"] = Field(alias="dueDateSource")
    source_ref: str = Field(alias="sourceRef")
    timeline_status: Literal["done", "in_progress", "not_started", "overdue"] = Field(
        alias="timelineStatus"
    )
    completion: Literal["done", "partial", "not_done"]
    evidence_state: Literal["supported", "uncertain", "none"] = Field(alias="evidenceState")
    completed_at: str | None = Field(alias="completedAt")
    owners: list[TimelineOwner]
    matched_prs: list[TimelineMatchedPr] = Field(alias="matchedPrs")
    override: TimelineOverride | None


class ProjectSowTimelineDocument(_Contract):
    run_id: str = Field(alias="runId")
    as_of: str = Field(alias="asOf")
    project_pk: str = Field(alias="projectPk")
    sow: TimelineSow | None
    progress: TimelineProgress
    tasks: list[TimelineTask]


# ---------------------------------------------------------------- builders


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment else None


def metric_series(rows: Iterable[FlowMetric]) -> dict[str, Any]:
    """Weekly series for the T5.5/T5.6 metrics, weeks oldest first, null where missing."""
    wanted = [row for row in rows if row.metric_key in METRIC_LABELS]
    weeks = sorted({row.week_start for row in wanted})
    values = {(row.week_start, row.metric_key): row.value for row in wanted}
    keys = [key for key in SERIES_KEYS if any(row.metric_key == key for row in wanted)]
    return {
        "weeks": [week.isoformat() for week in weeks],
        "series": {key: [values.get((week, key)) for week in weeks] for key in keys},
        "labels": {key: METRIC_LABELS[key][0] for key in keys},
        "units": {key: METRIC_LABELS[key][1] for key in keys},
    }


def health_json(result: HealthResult) -> dict[str, Any]:
    return {
        "rubricVersion": result.rubric_version,
        "reportingWeek": result.reporting_week.isoformat(),
        "score": result.health_score,
        "status": result.health_status,
        "coverage": result.coverage,
        "dimensions": result.dimensions_json(),
    }


def finding_json(finding: Finding) -> dict[str, Any]:
    return {
        "findingId": finding.finding_id,
        "type": finding.finding_type,
        "severity": finding.severity,
        "summary": finding.summary,
        "taskKeys": list(finding.task_keys),
        "prRefs": [{"repository": ref["repository"], "number": int(ref["number"])} for ref in finding.pr_refs],
        "reviewStatus": finding.review_status,
    }


def build_detail_document(
    *,
    run_id: str,
    as_of: datetime,
    project: ProjectInputs,
    weekly_metrics: list[FlowMetric],
    ownership: dict[str, float | None],
    health: HealthResult,
    flags: list[RiskFlag],
) -> dict[str, Any]:
    document = {
        "runId": run_id,
        "asOf": as_of.isoformat(),
        "projectPk": project.project_pk,
        "friendlyName": project.friendly_name,
        "metrics": metric_series(weekly_metrics),
        "ownership": {
            "busFactor50": ownership.get("bus_factor_50"),
            "topOwnerShare": ownership.get("top_owner_share"),
            "activeContributors": ownership.get("active_contributors"),
            "teamSizeEngineering": ownership.get("team_size_engineering"),
            "unresolvedIdentityShare": ownership.get("unresolved_identity_share"),
        },
        "health": health_json(health),
        "riskFlags": [
            {"key": f.flag_key, "severity": f.severity, "message": f.message, "evidence": f.evidence}
            for f in flags
        ],
        "findings": [finding_json(f) for f in (project.findings or [])],
    }
    ProjectDetailDocument.model_validate(document)
    return document


def ordered_tasks(tasks: list[Task]) -> list[Task]:
    """Due date ascending with no-date tasks last, then sort_order."""
    return sorted(tasks, key=lambda t: (t.due_date is None, t.due_date or date.max, t.sort_order))


def _owners(task: Task, names: dict[str, str]) -> list[dict[str, str]]:
    # Owners from an override replace the computed owners (T5.4 already applied them).
    return [{"userPk": pk, "name": names.get(pk, pk)} for pk in task.owner_pks]


def task_json(task: Task, names: dict[str, str]) -> dict[str, Any]:
    override = task.override
    return {
        "taskId": task.task_id,
        "taskKey": task.task_key,
        "title": task.title,
        "description": task.description,
        "acceptanceCriteria": task.acceptance_criteria,
        "milestone": task.milestone,
        "dueDate": task.due_date.isoformat() if task.due_date else None,
        "dueDateSource": task.due_date_source,
        "sourceRef": task.source_ref,
        "timelineStatus": task.timeline_status,
        "completion": task.completion,
        "evidenceState": task.evidence_state,
        "completedAt": _iso(task.completed_at),
        "owners": _owners(task, names),
        "matchedPrs": [
            {
                "repository": pr.repository,
                "number": pr.number,
                "title": pr.title,
                "url": pr.url,
                "merged": pr.merged,
                "mergedAt": _iso(pr.merged_at),
                "confidence": pr.confidence,
                "reason": pr.reason,
            }
            for pr in task.matched_prs
        ],
        "override": (
            {
                "completion": override.completion,
                "reason": override.reason,
                "setBy": override.set_by,
                "setAt": override.set_at.isoformat(),
            }
            if override
            else None
        ),
    }


def build_timeline_document(
    *, run_id: str, as_of: datetime, project: ProjectInputs, summary: TaskSummary
) -> dict[str, Any]:
    names = {member.user_pk: member.display_name for member in project.members}
    not_started = sum(1 for t in project.tasks if t.timeline_status == "not_started")
    document = {
        "runId": run_id,
        "asOf": as_of.isoformat(),
        "projectPk": project.project_pk,
        "sow": (
            {
                "sowId": project.sow.sow_id,
                "fileName": project.sow.file_name,
                "uploadedAt": project.sow.uploaded_at.isoformat(),
            }
            if project.sow
            else None
        ),
        "progress": {
            "total": summary.tasks_total,
            "done": summary.tasks_done,
            "partial": summary.tasks_partial,
            "notStarted": not_started,
            "overdue": summary.tasks_overdue,
            "percentComplete": summary.percent_complete,
        },
        "tasks": [task_json(task, names) for task in ordered_tasks(project.tasks)],
    }
    ProjectSowTimelineDocument.model_validate(document)
    return document


SUMMARY_COLUMNS = (
    "run_id",
    "season_type",
    "season_year",
    "as_of",
    "project_pk",
    "friendly_name",
    "window_start",
    "window_end",
    "has_sow",
    "tasks_total",
    "tasks_due",
    "tasks_done",
    "tasks_partial",
    "tasks_overdue",
    "percent_complete",
    "risk_counts",
    "member_pks",
    "leadership_pks",
    "health_score",
    "health_status",
    "health_coverage",
    "rubric_version",
)


@dataclass(frozen=True)
class SummaryRow:
    """One horizon_api.project_summaries row, in SUMMARY_COLUMNS order."""

    values: tuple[Any, ...]

    def as_dict(self) -> dict[str, Any]:
        return dict(zip(SUMMARY_COLUMNS, self.values, strict=True))


def _member_pks(members: list[Member]) -> list[str]:
    return sorted({m.user_pk for m in members})


def build_summary_row(
    *,
    run_id: str,
    season_type: str,
    season_year: int,
    as_of: datetime,
    project: ProjectInputs,
    summary: TaskSummary,
    flags: list[RiskFlag],
    health: HealthResult,
) -> SummaryRow:
    return SummaryRow(
        (
            run_id,
            season_type,
            season_year,
            as_of,
            project.project_pk,
            project.friendly_name,
            project.window_start,
            project.window_end,
            project.has_sow,
            summary.tasks_total,
            summary.tasks_due,
            summary.tasks_done,
            summary.tasks_partial,
            summary.tasks_overdue,
            summary.percent_complete,
            risk_counts(flags),
            _member_pks(project.members),
            _member_pks([m for m in project.members if m.is_leadership]),
            health.health_score,
            health.health_status,
            health.coverage,
            health.rubric_version,
        )
    )
