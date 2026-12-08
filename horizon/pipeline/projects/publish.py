"""T5.8 publishing: store a project run's calculation rows and read models.

The website sees either the previous published run or the complete new one,
never a mix: the read models and the publication move in one transaction.
On any error that transaction rolls back, the run is marked failed with the
reason, and the previous publication stays in place.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from ..health_rubric import RUBRIC_VERSION, HealthResult
from .read_models import (
    SUMMARY_COLUMNS,
    ProjectDetailDocument,
    ProjectSowTimelineDocument,
    SummaryRow,
)
from .risk_flags import RiskFlag

BATCH = 500


class PublishError(RuntimeError):
    """The run cannot be published; the previous publication stays in place."""


@dataclass(frozen=True)
class ProjectRun:
    run_id: str
    season_type: str
    season_year: int
    as_of: datetime
    source_runs: dict[str, str]


@dataclass(frozen=True)
class ProjectOutput:
    """Everything published for one project in one run."""

    project_pk: str
    flags: list[RiskFlag]
    health: HealthResult
    summary: SummaryRow
    detail: dict[str, Any]
    timeline: dict[str, Any]


def ensure_project_run(connection: psycopg.Connection, run: ProjectRun) -> None:
    """Make sure the project_runs row exists (T5.3's project_run asset normally creates it)."""
    connection.execute(
        """
        INSERT INTO horizon_projects.project_runs
            (run_id, season_type, season_year, as_of, source_runs, status)
        VALUES (%s, %s, %s, %s, %s, 'running')
        ON CONFLICT (run_id) DO NOTHING
        """,
        (run.run_id, run.season_type, run.season_year, run.as_of, Jsonb(run.source_runs)),
    )


def run_status(connection: psycopg.Connection, run_id: str) -> str | None:
    row = connection.execute(
        "SELECT status FROM horizon_projects.project_runs WHERE run_id = %s FOR UPDATE", (run_id,)
    ).fetchone()
    return row[0] if row else None


def write_calculations(
    connection: psycopg.Connection, run: ProjectRun, outputs: Sequence[ProjectOutput]
) -> None:
    """Replace this run's risk flags and health rows, then mark the run computed."""
    status = run_status(connection, run.run_id)
    if status is None:
        raise PublishError(f"Project run {run.run_id} does not exist.")
    if status == "published":
        raise PublishError(f"Project run {run.run_id} is already published; start a new run.")
    for table in ("project_risk_flags", "project_health"):
        connection.execute(f"DELETE FROM horizon_projects.{table} WHERE run_id = %s", (run.run_id,))
    flags = [
        (run.run_id, out.project_pk, f.flag_key, f.severity, f.message, Jsonb(f.evidence))
        for out in outputs
        for f in out.flags
    ]
    health = [
        (
            run.run_id,
            out.project_pk,
            out.health.rubric_version,
            out.health.reporting_week,
            out.health.health_score,
            out.health.health_status,
            out.health.coverage,
            Jsonb(out.health.dimensions_json()),
        )
        for out in outputs
    ]
    with connection.cursor() as cursor:
        if flags:
            cursor.executemany(
                """INSERT INTO horizon_projects.project_risk_flags
                   (run_id, project_pk, flag_key, severity, message, evidence)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                flags,
            )
        if health:
            cursor.executemany(
                """INSERT INTO horizon_projects.project_health
                   (run_id, project_pk, rubric_version, reporting_week, health_score,
                    health_status, coverage, dimensions)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                health,
            )
    connection.execute(
        "UPDATE horizon_projects.project_runs SET status = 'computed', failure_reason = NULL "
        "WHERE run_id = %s",
        (run.run_id,),
    )


def current_publication(connection: psycopg.Connection, run: ProjectRun):
    return connection.execute(
        """
        SELECT run_id, as_of FROM horizon_api.publications
        WHERE domain = 'projects' AND season_type = %s AND season_year = %s
        FOR UPDATE
        """,
        (run.season_type, run.season_year),
    ).fetchone()


def _summary_values(row: SummaryRow) -> tuple[Any, ...]:
    values = row.as_dict()
    values["risk_counts"] = Jsonb(values["risk_counts"])
    return tuple(values[column] for column in SUMMARY_COLUMNS)


def publish(connection: psycopg.Connection, run: ProjectRun, outputs: Sequence[ProjectOutput]) -> int:
    """Write the read models for a computed run and point the website at it."""
    status = run_status(connection, run.run_id)
    if status not in ("computed", "published"):
        raise PublishError(f"Project run {run.run_id} is {status}; only a computed run is published.")
    current = current_publication(connection, run)
    if current is not None and current[0] != run.run_id and current[1] > run.as_of:
        raise PublishError(f"A newer project run ({current[0]}) is already published.")

    for table in ("project_summaries", "project_detail", "project_sow_timeline"):
        connection.execute(f"DELETE FROM horizon_api.{table} WHERE run_id = %s", (run.run_id,))
    summaries = [_summary_values(out.summary) for out in outputs]
    details = [(run.run_id, out.project_pk, Jsonb(out.detail)) for out in outputs]
    timelines = [(run.run_id, out.project_pk, Jsonb(out.timeline)) for out in outputs]
    placeholders = ", ".join(["%s"] * len(SUMMARY_COLUMNS))
    with connection.cursor() as cursor:
        for start in range(0, len(outputs), BATCH):
            cursor.executemany(
                f"INSERT INTO horizon_api.project_summaries ({', '.join(SUMMARY_COLUMNS)}) "
                f"VALUES ({placeholders})",
                summaries[start : start + BATCH],
            )
            cursor.executemany(
                "INSERT INTO horizon_api.project_detail (run_id, project_pk, document) "
                "VALUES (%s, %s, %s)",
                details[start : start + BATCH],
            )
            cursor.executemany(
                "INSERT INTO horizon_api.project_sow_timeline (run_id, project_pk, document) "
                "VALUES (%s, %s, %s)",
                timelines[start : start + BATCH],
            )
    connection.execute(
        """
        INSERT INTO horizon_api.publications
            (domain, season_type, season_year, run_id, as_of, previous_run_id)
        VALUES ('projects', %s, %s, %s, %s, NULL)
        ON CONFLICT (domain, season_type, season_year) DO UPDATE SET
            run_id = EXCLUDED.run_id, as_of = EXCLUDED.as_of, published_at = now(),
            previous_run_id = CASE WHEN horizon_api.publications.run_id = EXCLUDED.run_id
                                   THEN horizon_api.publications.previous_run_id
                                   ELSE horizon_api.publications.run_id END
        """,
        (run.season_type, run.season_year, run.run_id, run.as_of),
    )
    connection.execute(
        "UPDATE horizon_projects.project_runs SET status = 'published', published_at = now() "
        "WHERE run_id = %s",
        (run.run_id,),
    )
    return len(outputs)


def mark_failed(connection: psycopg.Connection, run_id: str, reason: str) -> None:
    connection.execute(
        "UPDATE horizon_projects.project_runs SET status = 'failed', failure_reason = %s "
        "WHERE run_id = %s AND status <> 'published'",
        (reason[:2000], run_id),
    )


def publish_problems(
    connection: psycopg.Connection, run: ProjectRun, expected_projects: set[str]
) -> list[str]:
    """What is wrong with a published run's rows; empty when it is sound."""
    problems: list[str] = []
    current = connection.execute(
        "SELECT run_id FROM horizon_api.publications "
        "WHERE domain = 'projects' AND season_type = %s AND season_year = %s",
        (run.season_type, run.season_year),
    ).fetchone()
    if current is None or current[0] != run.run_id:
        problems.append("the projects publication does not point at this run")

    for table in ("project_summaries", "project_detail", "project_sow_timeline"):
        rows = connection.execute(
            f"SELECT project_pk FROM horizon_api.{table} WHERE run_id = %s", (run.run_id,)
        ).fetchall()
        pks = [row[0] for row in rows]
        if sorted(pks) != sorted(expected_projects):
            problems.append(f"{table} does not have exactly one row per non-archived project")

    bad = connection.execute(
        """
        SELECT project_pk FROM horizon_api.project_summaries
        WHERE run_id = %s AND (percent_complete < 0 OR percent_complete > 1
                               OR tasks_done + tasks_partial > tasks_total)
        """,
        (run.run_id,),
    ).fetchall()
    for (pk,) in bad:
        problems.append(f"summary for {pk} has impossible task counts or percent_complete")

    health = connection.execute(
        "SELECT project_pk, coverage, health_score, rubric_version FROM horizon_projects.project_health "
        "WHERE run_id = %s",
        (run.run_id,),
    ).fetchall()
    if sorted(row[0] for row in health) != sorted(expected_projects):
        problems.append("project_health does not have exactly one row per non-archived project")
    for pk, coverage, score, version in health:
        if not 0 <= coverage <= 1:
            problems.append(f"health coverage for {pk} is outside 0..1")
        if (score is None) != (coverage < 0.60):
            problems.append(f"health score for {pk} must be NULL exactly when coverage < 0.60")
        if version != RUBRIC_VERSION:
            problems.append(f"health row for {pk} uses rubric {version}")

    for table, model in (
        ("project_detail", ProjectDetailDocument),
        ("project_sow_timeline", ProjectSowTimelineDocument),
    ):
        rows = connection.execute(
            f"SELECT project_pk, document FROM horizon_api.{table} WHERE run_id = %s", (run.run_id,)
        ).fetchall()
        for pk, document in rows:
            try:
                model.model_validate(document)
            except ValueError:
                problems.append(f"{table} document for {pk} does not match {model.__name__}")
    return problems
