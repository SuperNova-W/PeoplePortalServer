"""T5.8 publish against a real Postgres: atomic publish, re-publish and rollback.

Set TEST_POSTGRES_URL to a server URL the tests may create databases on (for
example postgresql://postgres@127.0.0.1:5432/postgres, the local debug stack).
Without it these tests are skipped, as in the T4.5 database tests.
"""

import os
import uuid
from datetime import datetime, timedelta

import psycopg
import psycopg.conninfo
import pytest
from dagster import build_asset_context

from pipeline.assets.project_health import (
    ProjectRunConfig,
    project_health,
    project_risk_flags,
    publish_project_run,
)
from pipeline.assets.projects import (
    FlowMetricsConfig,
    OwnershipMetricsConfig,
    ReviewMetricsConfig,
    project_flow_metrics,
    project_ownership_metrics,
    project_review_metrics,
)
from pipeline.projects.health_run import build_output, rows_by_project
from pipeline.projects.publish import ProjectRun, PublishError, publish_problems, write_calculations
from pipeline.projects.run_inputs import load_run_inputs
from pipeline.storage import PostgresResource

ADMIN_URL = os.environ.get("TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="TEST_POSTGRES_URL is not set")


@pytest.fixture
def postgres():
    name = f"hz_t58_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")
    url = psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=name)
    try:
        resource = PostgresResource(database_url=url)
        resource.ensure_schema()
        yield resource
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
            admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


def _outputs(run_id, as_of=None):
    inputs = load_run_inputs()
    as_of = as_of or inputs.as_of
    context = build_asset_context
    metrics = (
        project_flow_metrics(context(), FlowMetricsConfig()),
        project_review_metrics(context(), ReviewMetricsConfig()),
        project_ownership_metrics(context(), OwnershipMetricsConfig()),
    )
    config = ProjectRunConfig(as_of=as_of.isoformat())
    flags = project_risk_flags(context(), config, *metrics)
    health = project_health(context(), config, flags, *metrics)
    weekly = rows_by_project(row for rows in metrics for row in rows)
    projects = {p.project_pk: p for p in inputs.projects}
    outputs = [
        build_output(run_id=run_id, run=inputs, as_of=as_of, project=projects[pk],
                     weekly=weekly.get(pk, []), flags=flags[pk], health=health[pk])
        for pk in health
    ]
    run = ProjectRun(run_id, inputs.season_type, inputs.season_year, as_of, {})
    return run, outputs


def _one(postgres, sql, params=()):
    with postgres.connect() as connection:
        return connection.execute(sql, params).fetchone()


def test_publish_writes_everything_and_moves_the_publication(postgres):
    run, outputs = _outputs("run-1")
    assert publish_project_run(postgres, run, outputs) == 2

    assert _one(postgres, "SELECT status, published_at IS NOT NULL FROM horizon_projects.project_runs") == (
        "published", True,
    )
    assert _one(postgres, "SELECT run_id, previous_run_id FROM horizon_api.publications "
                          "WHERE domain = 'projects'") == ("run-1", None)
    assert _one(postgres, "SELECT count(*) FROM horizon_projects.project_risk_flags")[0] == 4
    assert _one(postgres, "SELECT health_score FROM horizon_projects.project_health "
                          "WHERE project_pk = 'demo-project'")[0] == pytest.approx(27.5)
    assert _one(postgres, "SELECT risk_counts, leadership_pks FROM horizon_api.project_summaries "
                          "WHERE project_pk = 'demo-project'") == (
        {"info": 0, "warning": 1, "critical": 1}, ["A", "L"],
    )
    assert _one(postgres, "SELECT document->>'friendlyName' FROM horizon_api.project_detail "
                          "WHERE project_pk = 'new-project'")[0] == "New Project"
    with postgres.connect() as connection:
        assert publish_problems(connection, run, {"demo-project", "new-project"}) == []


def test_republishing_the_same_run_is_idempotent(postgres):
    run, outputs = _outputs("run-1")
    publish_project_run(postgres, run, outputs)
    with postgres.connect() as connection:
        # A published run cannot be recomputed, but its read models are not duplicated.
        with pytest.raises(PublishError, match="already published"):
            write_calculations(connection, run, outputs)
    assert _one(postgres, "SELECT count(*) FROM horizon_api.project_summaries")[0] == 2


def test_second_run_records_the_previous_run(postgres):
    run1, outputs1 = _outputs("run-1")
    publish_project_run(postgres, run1, outputs1)
    later = run1.as_of + timedelta(days=7)
    run2, outputs2 = _outputs("run-2", later)
    publish_project_run(postgres, run2, outputs2)

    assert _one(postgres, "SELECT run_id, previous_run_id FROM horizon_api.publications") == ("run-2", "run-1")
    # Older read models stay for history; the website follows the publication.
    assert _one(postgres, "SELECT count(DISTINCT run_id) FROM horizon_api.project_summaries")[0] == 2


def test_failure_rolls_back_and_keeps_the_previous_publication(postgres):
    run1, outputs1 = _outputs("run-1")
    publish_project_run(postgres, run1, outputs1)

    run2, outputs2 = _outputs("run-2", run1.as_of + timedelta(days=7))
    # Make the summary insert fail half way: the second project's row violates NOT NULL.
    bad_summary = outputs2[1].summary.__class__(
        tuple(None if i == 5 else v for i, v in enumerate(outputs2[1].summary.values))
    )
    bad = [outputs2[0], outputs2[1].__class__(**{**outputs2[1].__dict__, "summary": bad_summary})]
    with pytest.raises(psycopg.errors.NotNullViolation):
        publish_project_run(postgres, run2, bad)

    assert _one(postgres, "SELECT run_id FROM horizon_api.publications")[0] == "run-1"
    assert _one(postgres, "SELECT count(*) FROM horizon_api.project_summaries WHERE run_id = 'run-2'")[0] == 0
    assert _one(postgres, "SELECT count(*) FROM horizon_api.project_detail WHERE run_id = 'run-2'")[0] == 0
    status, reason = _one(postgres, "SELECT status, failure_reason FROM horizon_projects.project_runs "
                                    "WHERE run_id = 'run-2'")
    assert status == "failed"
    assert "NotNullViolation" in reason


def test_an_older_run_cannot_replace_a_newer_publication(postgres):
    run1, outputs1 = _outputs("run-new")
    publish_project_run(postgres, run1, outputs1)
    run0, outputs0 = _outputs("run-old", run1.as_of - timedelta(days=7))
    with pytest.raises(PublishError, match="newer"):
        publish_project_run(postgres, run0, outputs0)
    assert _one(postgres, "SELECT run_id FROM horizon_api.publications")[0] == "run-new"
    assert _one(postgres, "SELECT status FROM horizon_projects.project_runs WHERE run_id = 'run-old'")[0] == "failed"


def test_bad_document_fails_the_publish_checks(postgres):
    run, outputs = _outputs("run-1")
    broken = outputs[0].__class__(**{**outputs[0].__dict__, "timeline": {"runId": "run-1"}})
    with pytest.raises(Exception, match="does not match ProjectSowTimelineDocument"):
        publish_project_run(postgres, run, [broken, outputs[1]])
    assert _one(postgres, "SELECT count(*) FROM horizon_api.publications")[0] == 0


def test_as_of_is_kept_with_its_time_zone(postgres):
    run, outputs = _outputs("run-1")
    publish_project_run(postgres, run, outputs)
    as_of = _one(postgres, "SELECT as_of FROM horizon_api.project_summaries LIMIT 1")[0]
    assert isinstance(as_of, datetime)
    assert as_of == run.as_of
