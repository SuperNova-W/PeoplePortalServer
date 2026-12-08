"""T5.8 assets: risk flags, project health (rubric project-health-v1) and publishing.

Order inside a run: project_risk_flags -> sow_findings (T5.9) -> project_health
-> publish_projects. The weekly metrics come from the T5.5 to T5.7 assets.

FAKE DATA for now: the SOW tasks, task status, roster, merged PR times,
findings and previous run come from a JSON fixture
(pipeline/projects/fixtures/project_run_sample.json, see
pipeline/projects/run_inputs.py) until T1.1, T5.3, T5.4 and T5.9 are on master.
"""

from dataclasses import dataclass
from datetime import datetime, timezone

from dagster import (
    AssetCheckResult,
    AssetExecutionContext,
    Config,
    Failure,
    MetadataValue,
    asset,
    asset_check,
)

from ..health_rubric import MIN_COVERAGE, RUBRIC_VERSION, HealthResult
from ..projects.health_run import (
    active_projects,
    build_output,
    project_flags,
    project_health as score_health,
    rows_by_project,
)
from ..projects.publish import (
    ProjectRun,
    ensure_project_run,
    mark_failed,
    publish,
    publish_problems,
    write_calculations,
)
from ..projects.risk_flags import RULES_FILE, RiskFlag, load_risk_rules
from ..projects.run_inputs import SAMPLE_FIXTURE, RunInputs, load_run_inputs
from ..storage import PostgresResource
from .persistence import _check_schema
from .projects import ProjectMetricRow


class ProjectRunConfig(Config):
    """Where the non-metric inputs come from until T1.1, T5.3, T5.4 and T5.9 land."""

    source_path: str = str(SAMPLE_FIXTURE)
    rules_path: str = str(RULES_FILE)
    as_of: str | None = None  # ISO time; defaults to the fixture's as_of, then now


def _inputs(config: ProjectRunConfig) -> tuple[RunInputs, datetime]:
    run = load_run_inputs(config.source_path)
    if config.as_of:
        return run, datetime.fromisoformat(config.as_of)
    return run, run.as_of or datetime.now(timezone.utc)


def _weekly(*metric_assets: list[ProjectMetricRow]):
    return rows_by_project(row for rows in metric_assets for row in rows)


@asset(
    group_name="09_project_health",
    description=(
        "T5.8 risk flags per project (overdue tasks, no SOW, no recent merges, review "
        "bottleneck, single owner, unresolved identities). Thresholds in "
        "projects/risk_rules.yaml (risk-v1). No LLM."
    ),
)
def project_risk_flags(
    context: AssetExecutionContext,
    config: ProjectRunConfig,
    project_flow_metrics: list[ProjectMetricRow],
    project_review_metrics: list[ProjectMetricRow],
    project_ownership_metrics: list[ProjectMetricRow],
) -> dict[str, list[RiskFlag]]:
    run, as_of = _inputs(config)
    rules = load_risk_rules(config.rules_path)
    weekly = _weekly(project_flow_metrics, project_review_metrics, project_ownership_metrics)
    flags = {
        project.project_pk: project_flags(project, weekly.get(project.project_pk, []), as_of, rules)
        for project in active_projects(run)
    }
    context.add_output_metadata(
        {
            "rules_version": MetadataValue.text(rules.rules_version),
            "projects": MetadataValue.int(len(flags)),
            "flags": MetadataValue.int(sum(len(f) for f in flags.values())),
        }
    )
    return flags


@asset(
    group_name="09_project_health",
    description=(
        "T5.8 project health score with rubric project-health-v1 (pipeline/health_rubric.py): "
        "five dimensions, worst measure decides, missing data never scored as 0, no score "
        "under 60% coverage. No LLM."
    ),
)
def project_health(
    context: AssetExecutionContext,
    config: ProjectRunConfig,
    project_risk_flags: dict[str, list[RiskFlag]],
    project_flow_metrics: list[ProjectMetricRow],
    project_review_metrics: list[ProjectMetricRow],
    project_ownership_metrics: list[ProjectMetricRow],
) -> dict[str, HealthResult]:
    run, as_of = _inputs(config)
    weekly = _weekly(project_flow_metrics, project_review_metrics, project_ownership_metrics)
    results = {
        project.project_pk: score_health(
            project,
            weekly.get(project.project_pk, []),
            project_risk_flags.get(project.project_pk, []),
            as_of,
        )
        for project in active_projects(run)
    }
    context.add_output_metadata(
        {
            "rubric_version": MetadataValue.text(RUBRIC_VERSION),
            "projects": MetadataValue.int(len(results)),
            "scored": MetadataValue.int(sum(1 for r in results.values() if r.health_score is not None)),
        }
    )
    return results


@dataclass(frozen=True)
class PublishedRun:
    run: ProjectRun
    project_pks: frozenset[str]


@asset(
    group_name="07_database",
    kinds={"postgres"},
    description=(
        "T5.8 publish step: stores risk flags and health, then writes the horizon_api "
        "project read models and moves the projects publication in one transaction."
    ),
    metadata={"tables": "horizon_api.project_summaries, project_detail, project_sow_timeline"},
)
def publish_projects(
    context: AssetExecutionContext,
    config: ProjectRunConfig,
    feature_store_schema: str,
    project_risk_flags: dict[str, list[RiskFlag]],
    project_health: dict[str, HealthResult],
    project_flow_metrics: list[ProjectMetricRow],
    project_review_metrics: list[ProjectMetricRow],
    project_ownership_metrics: list[ProjectMetricRow],
    postgres: PostgresResource,
) -> PublishedRun:
    _check_schema(feature_store_schema)
    inputs, as_of = _inputs(config)
    run = ProjectRun(context.run.run_id, inputs.season_type, inputs.season_year, as_of, {})
    weekly = _weekly(project_flow_metrics, project_review_metrics, project_ownership_metrics)
    projects = active_projects(inputs)
    outputs = [
        build_output(
            run_id=run.run_id,
            run=inputs,
            as_of=as_of,
            project=project,
            weekly=weekly.get(project.project_pk, []),
            flags=project_risk_flags.get(project.project_pk, []),
            health=project_health[project.project_pk],
        )
        for project in projects
    ]
    published = publish_project_run(postgres, run, outputs)
    context.add_output_metadata({"projects": MetadataValue.int(published)})
    return PublishedRun(run, frozenset(p.project_pk for p in projects))


def publish_project_run(postgres: PostgresResource, run: ProjectRun, outputs) -> int:
    """Calculation rows, then read models + publication in one transaction; failed on error."""
    try:
        with postgres.connect() as connection:
            ensure_project_run(connection, run)
        with postgres.connect() as connection:
            write_calculations(connection, run, outputs)
        with postgres.connect() as connection:
            count = publish(connection, run, outputs)
            problems = publish_problems(connection, run, {o.project_pk for o in outputs})
            if problems:
                raise Failure(description="Publish checks failed: " + "; ".join(problems))
        return count
    except Exception as error:
        with postgres.connect() as connection:
            mark_failed(connection, run.run_id, f"{type(error).__name__}: {error}")
        raise


@asset_check(asset=project_health, description="One health row per project; score NULL exactly under 60% coverage.")
def project_health_is_sound(project_health: dict[str, HealthResult]) -> AssetCheckResult:
    problems = []
    for pk, result in project_health.items():
        if not 0 <= result.coverage <= 1:
            problems.append(f"{pk}: coverage {result.coverage} outside 0..1")
        if (result.health_score is None) != (result.coverage < MIN_COVERAGE):
            problems.append(f"{pk}: score must be NULL exactly when coverage < {MIN_COVERAGE}")
        if result.rubric_version != RUBRIC_VERSION:
            problems.append(f"{pk}: rubric {result.rubric_version}")
    return AssetCheckResult(
        passed=not problems,
        metadata={"projects": len(project_health), "problems": MetadataValue.json(problems)},
    )


@asset_check(
    asset=publish_projects,
    description=(
        "After publish: one summary, detail and timeline row per non-archived project, sane task "
        "counts, health rows, and documents that match the pydantic read models."
    ),
)
def projects_publication_is_sound(
    publish_projects: PublishedRun, postgres: PostgresResource
) -> AssetCheckResult:
    with postgres.connect() as connection:
        problems = publish_problems(connection, publish_projects.run, set(publish_projects.project_pks))
    return AssetCheckResult(passed=not problems, metadata={"problems": MetadataValue.json(problems)})
