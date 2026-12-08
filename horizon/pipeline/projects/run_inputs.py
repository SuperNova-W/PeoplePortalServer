"""T5.8 inputs for one project run, and a loader for the FAKE DATA fixture.

T5.8 reads tables that other features own and that are not on master yet:
horizon_gt_features.projects / project_members / gitea_pull_requests (T1.1),
sow_documents / sow_tasks (T5.3), sow_task_status / sow_task_matches /
sow_task_overrides (T5.4) and sow_findings (T5.9), plus the previous published
run. Until they exist, the assets read a JSON file whose rows use those tables'
column names, so swapping in database queries later does not change the scoring
or document code.

The weekly metrics (T5.5 to T5.7) are not in this file: the assets take them
straight from the upstream metric assets.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .risk_flags import TaskState

SAMPLE_FIXTURE = Path(__file__).parent / "fixtures" / "project_run_sample.json"

LEADERSHIP_ROLES = frozenset({"project_lead", "tech_lead"})


@dataclass(frozen=True)
class Member:
    """One project_members row (T1.1), trimmed to what T5.8 shows."""

    user_pk: str
    display_name: str
    roles: tuple[str, ...]

    @property
    def is_leadership(self) -> bool:
        return any(role in LEADERSHIP_ROLES for role in self.roles)


@dataclass(frozen=True)
class SowDocument:
    sow_id: str
    file_name: str
    uploaded_at: datetime


@dataclass(frozen=True)
class MatchedPr:
    """A sow_task_matches row joined to its gitea_pull_requests row."""

    repository: str
    number: int
    title: str
    url: str
    merged: bool
    merged_at: datetime | None
    confidence: str
    reason: str


@dataclass(frozen=True)
class Override:
    """The latest sow_task_overrides row for a task."""

    completion: str | None
    reason: str
    set_by: str
    set_at: datetime


@dataclass(frozen=True)
class Task:
    """One sow_tasks row with this run's sow_task_status row (overrides already applied)."""

    task_id: str
    task_key: str
    title: str
    description: str
    acceptance_criteria: str
    milestone: str | None
    due_date: date | None
    due_date_source: str
    source_ref: str
    sort_order: int
    completion: str
    completion_value: float
    timeline_status: str
    evidence_state: str
    completed_at: datetime | None
    owner_pks: tuple[str, ...]
    matched_prs: tuple[MatchedPr, ...] = ()
    override: Override | None = None

    def state(self) -> TaskState:
        return TaskState(
            task_id=self.task_id,
            task_key=self.task_key,
            due_date=self.due_date,
            sort_order=self.sort_order,
            completion=self.completion,
            completion_value=self.completion_value,
            timeline_status=self.timeline_status,
            evidence_state=self.evidence_state,
            override_completion=self.override.completion if self.override else None,
        )


@dataclass(frozen=True)
class Finding:
    """One sow_findings row (T5.9) for this run."""

    finding_id: str
    finding_type: str
    severity: str
    summary: str
    task_keys: tuple[str, ...]
    pr_refs: tuple[dict[str, Any], ...]
    review_status: str


@dataclass(frozen=True)
class ProjectInputs:
    project_pk: str
    friendly_name: str
    window_start: date
    window_end: date
    archived: bool
    members: list[Member]
    sow: SowDocument | None
    tasks: list[Task]
    merged_at: list[datetime]  # merged_at of every merged PR in the project's repositories
    has_ownership_run: bool  # project_runs.source_runs has one of the project's repositories
    findings: list[Finding] | None  # None: T5.9 wrote no sow_findings rows for this run
    previous_risk_count: int | None  # N(previous published run); None when there is none

    @property
    def has_sow(self) -> bool:
        return self.sow is not None


@dataclass(frozen=True)
class RunInputs:
    season_type: str
    season_year: int
    as_of: datetime | None
    projects: list[ProjectInputs] = field(default_factory=list)


def _aware(text: str | None) -> datetime | None:
    if text is None:
        return None
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise ValueError(f"timestamp {text!r} has no time zone offset")
    return moment


def _day(text: str | None) -> date | None:
    return date.fromisoformat(text) if text else None


def _task(row: dict[str, Any]) -> Task:
    override = row.get("override")
    return Task(
        task_id=row["task_id"],
        task_key=row["task_key"],
        title=row["title"],
        description=row.get("description", ""),
        acceptance_criteria=row.get("acceptance_criteria", ""),
        milestone=row.get("milestone"),
        due_date=_day(row.get("due_date")),
        due_date_source=row.get("due_date_source", "none"),
        source_ref=row.get("source_ref", ""),
        sort_order=int(row["sort_order"]),
        completion=row["completion"],
        completion_value=float(row["completion_value"]),
        timeline_status=row["timeline_status"],
        evidence_state=row["evidence_state"],
        completed_at=_aware(row.get("completed_at")),
        owner_pks=tuple(row.get("owner_pks", [])),
        matched_prs=tuple(
            MatchedPr(
                repository=pr["repository"],
                number=int(pr["pr_number"]),
                title=pr["title"],
                url=pr["html_url"],
                merged=bool(pr["merged"]),
                merged_at=_aware(pr.get("merged_at")),
                confidence=pr["confidence"],
                reason=pr["reason"],
            )
            for pr in row.get("matches", [])
        ),
        override=(
            Override(
                completion=override.get("completion"),
                reason=override["reason"],
                set_by=override["set_by_pk"],
                set_at=_aware(override["set_at"]),
            )
            if override
            else None
        ),
    )


def _project(row: dict[str, Any]) -> ProjectInputs:
    sow = row.get("sow")
    findings = row.get("sow_findings")
    return ProjectInputs(
        project_pk=row["project_pk"],
        friendly_name=row["friendly_name"],
        window_start=date.fromisoformat(row["window_start"]),
        window_end=date.fromisoformat(row["window_end"]),
        archived=bool(row.get("archived", False)),
        members=[
            Member(m["authentik_user_pk"], m["display_name"], tuple(m.get("roles", [])))
            for m in row.get("members", [])
        ],
        sow=(
            SowDocument(sow["sow_id"], sow["file_name"], _aware(sow["uploaded_at"]))
            if sow
            else None
        ),
        tasks=[_task(task) for task in row.get("tasks", [])],
        merged_at=[_aware(text) for text in row.get("merged_pr_times", [])],
        has_ownership_run=bool(row.get("has_ownership_run", True)),
        findings=(
            None
            if findings is None
            else [
                Finding(
                    finding_id=f["finding_id"],
                    finding_type=f["finding_type"],
                    severity=f["severity"],
                    summary=f["summary"],
                    task_keys=tuple(f.get("task_keys", [])),
                    pr_refs=tuple(f.get("pr_refs", [])),
                    review_status=f.get("review_status", "open"),
                )
                for f in findings
            ]
        ),
        previous_risk_count=row.get("previous_risk_count"),
    )


def parse_run_inputs(payload: dict[str, Any]) -> RunInputs:
    return RunInputs(
        season_type=payload["season_type"],
        season_year=int(payload["season_year"]),
        as_of=_aware(payload.get("as_of")),
        projects=[_project(row) for row in payload["projects"]],
    )


def load_run_inputs(path: Path | str = SAMPLE_FIXTURE) -> RunInputs:
    return parse_run_inputs(json.loads(Path(path).read_text(encoding="utf-8")))
