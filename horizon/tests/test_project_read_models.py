"""T5.8 read models and the three assets on the sample fixture."""

from datetime import date

import pytest
from dagster import build_asset_context

from pipeline.assets.project_health import ProjectRunConfig, project_health, project_risk_flags
from pipeline.assets.projects import (
    FlowMetricsConfig,
    OwnershipMetricsConfig,
    ReviewMetricsConfig,
    project_flow_metrics,
    project_ownership_metrics,
    project_review_metrics,
)
from pipeline.projects.health_run import build_output, reporting_week, rows_by_project
from pipeline.projects.read_models import (
    ProjectDetailDocument,
    ProjectSowTimelineDocument,
    ordered_tasks,
)
from pipeline.projects.run_inputs import load_run_inputs

RUN = load_run_inputs()
PROJECTS = {p.project_pk: p for p in RUN.projects}


@pytest.fixture(scope="module")
def metrics():
    flow = project_flow_metrics(build_asset_context(), FlowMetricsConfig())
    review = project_review_metrics(build_asset_context(), ReviewMetricsConfig())
    ownership = project_ownership_metrics(build_asset_context(), OwnershipMetricsConfig())
    return flow, review, ownership


@pytest.fixture(scope="module")
def flags(metrics):
    return project_risk_flags(build_asset_context(), ProjectRunConfig(), *metrics)


@pytest.fixture(scope="module")
def health(metrics, flags):
    return project_health(build_asset_context(), ProjectRunConfig(), flags, *metrics)


@pytest.fixture(scope="module")
def outputs(metrics, flags, health):
    weekly = rows_by_project(row for rows in metrics for row in rows)
    return {
        pk: build_output(
            run_id="run-1",
            run=RUN,
            as_of=RUN.as_of,
            project=PROJECTS[pk],
            weekly=weekly.get(pk, []),
            flags=flags[pk],
            health=health[pk],
        )
        for pk in health
    }


def test_reporting_week_is_the_week_that_just_ended():
    assert reporting_week(date(2026, 11, 8)) == date(2026, 11, 2)  # Sunday run
    assert reporting_week(date(2026, 11, 9)) == date(2026, 11, 2)  # Monday
    assert reporting_week(date(2026, 11, 14)) == date(2026, 11, 2)  # Saturday


def test_archived_projects_are_skipped(flags, health):
    assert set(flags) == set(health) == {"demo-project", "new-project"}


def test_fixture_flags(flags):
    assert {f.flag_key: f.severity for f in flags["demo-project"]} == {
        "overdue_tasks": "critical",
        "single_owner": "warning",
    }
    assert {f.flag_key for f in flags["new-project"]} == {"no_sow", "no_recent_merges"}


def test_fixture_health(health):
    demo = health["demo-project"]
    assert demo.reporting_week == date(2026, 11, 2)
    assert {d.key: d.score for d in demo.dimensions} == {
        "delivery": 0,  # 2 of 4 due tasks supported (at risk); 2 of 4 evidence gaps (off track)
        "flow": 50,
        "quality": 0,  # 1 of 2 merged PRs approved
        "ownership": 50,  # top owner 0.60
        "risk": 50,  # N = 2 flags + 1 open evidence_gap = 3 against 2
    }
    assert demo.coverage == 1.0
    assert demo.health_score == pytest.approx(27.5)
    assert demo.health_status == "off_track"

    new = health["new-project"]
    assert new.health_score is None
    assert new.health_status == "insufficient_data"
    assert new.coverage == 0


def test_timeline_orders_tasks_and_names_owners(outputs):
    timeline = outputs["demo-project"].timeline
    ProjectSowTimelineDocument.model_validate(timeline)
    keys = [t["taskKey"] for t in timeline["tasks"]]
    assert keys == ["M1-T1", "M1-T2", "M2-T1", "M2-T2", "M3-T1", "M3-T2"]  # no due date last
    by_key = {t["taskKey"]: t for t in timeline["tasks"]}
    assert by_key["M1-T2"]["owners"] == [
        {"userPk": "A", "name": "Ana Alvarez"},
        {"userPk": "B", "name": "Ben Brooks"},
    ]
    assert by_key["M1-T1"]["matchedPrs"][0]["number"] == 12


def test_override_is_placed_on_its_task_only(outputs):
    tasks = {t["taskKey"]: t for t in outputs["demo-project"].timeline["tasks"]}
    assert tasks["M3-T1"]["override"] == {
        "completion": "done",
        "reason": "Shipped in the design repo, which Horizon does not scan.",
        "setBy": "L",
        "setAt": "2026-11-02T10:00:00-05:00",
    }
    assert all(t["override"] is None for key, t in tasks.items() if key != "M3-T1")


def test_progress_block(outputs):
    progress = outputs["demo-project"].timeline["progress"]
    assert progress == {
        "total": 6,
        "done": 3,
        "partial": 1,
        "notStarted": 1,
        "overdue": 2,
        "percentComplete": pytest.approx(3.5 / 6),
    }


def test_empty_sow_project_documents(outputs):
    out = outputs["new-project"]
    assert out.timeline["sow"] is None
    assert out.timeline["tasks"] == []
    assert out.timeline["progress"]["percentComplete"] == 0
    detail = ProjectDetailDocument.model_validate(out.detail)
    assert detail.findings == []
    assert detail.health.status == "insufficient_data"
    summary = out.summary.as_dict()
    assert summary["has_sow"] is False
    assert summary["tasks_total"] == 0
    assert summary["percent_complete"] == 0


def test_summary_row(outputs):
    summary = outputs["demo-project"].summary.as_dict()
    assert summary["member_pks"] == ["A", "B", "D", "L", "P"]
    assert summary["leadership_pks"] == ["A", "L"]
    assert summary["risk_counts"] == {"info": 0, "warning": 1, "critical": 1}
    assert summary["tasks_due"] == 4
    assert summary["health_status"] == "off_track"
    assert summary["rubric_version"] == "project-health-v1"


def test_detail_document_series_and_findings(outputs):
    detail = outputs["demo-project"].detail
    ProjectDetailDocument.model_validate(detail)
    metrics = detail["metrics"]
    assert metrics["weeks"] == ["2026-10-19", "2026-10-26", "2026-11-02"]
    assert metrics["series"]["prs_merged"] == [1.0, 0.0, 2.0]
    assert metrics["labels"]["prs_touched"] == "PRs opened or merged"
    assert "bus_factor_50" not in metrics["series"]
    assert detail["ownership"]["busFactor50"] == 1
    assert detail["findings"][0]["taskKeys"] == ["M2-T2"]
    assert [f["key"] for f in detail["riskFlags"]] == ["overdue_tasks", "single_owner"]


def test_documents_reject_unknown_fields(outputs):
    bad = {**outputs["demo-project"].detail, "surprise": 1}
    with pytest.raises(ValueError):
        ProjectDetailDocument.model_validate(bad)


def test_ordered_tasks_breaks_due_date_ties_by_sort_order():
    tasks = PROJECTS["demo-project"].tasks
    same_day = [t.__class__(**{**t.__dict__, "due_date": date(2026, 11, 1)}) for t in reversed(tasks[:3])]
    assert [t.sort_order for t in ordered_tasks(same_day)] == [1, 2, 3]
