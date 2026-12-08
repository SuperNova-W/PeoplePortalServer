"""Project health rubric project-health-v1 (T5.1, built in T5.8). No LLM.

horizon/docs/project-health-rubric.md explains this rubric. If the page and this
code disagree, the code wins. Any change to a weight, measure or threshold is a
new version (project-health-v2): never edit a published one.

Scoring rules:
- Each measure gets a band score: on track 100, at risk 50, off track 0.
- A measure with no value is skipped, never scored as 0.
- A dimension's score is its worst measure's band score.
- A dimension is missing when its "missing when" rule holds or no measure has a value.
- coverage = sum of present weights / 100. health_score = weighted mean over present
  dimensions, only when coverage >= 0.60.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

RUBRIC_VERSION = "project-health-v1"

# Band scores
ON_TRACK, AT_RISK, OFF_TRACK = "on_track", "at_risk", "off_track"
BAND_SCORE = {ON_TRACK: 100.0, AT_RISK: 50.0, OFF_TRACK: 0.0}

# Dimension weights (sum to 100)
WEIGHT_DELIVERY = 30
WEIGHT_FLOW = 20
WEIGHT_QUALITY = 15
WEIGHT_OWNERSHIP = 20
WEIGHT_RISK = 15

# Coverage gate and status cut-offs
MIN_COVERAGE = 0.60
STATUS_ON_TRACK_MIN = 75.0
STATUS_AT_RISK_MIN = 50.0

# Delivery and scope
SUPPORTED_SHARE_ON_TRACK = 0.80
SUPPORTED_SHARE_AT_RISK = 0.50
EVIDENCE_GAP_ON_TRACK_MAX = 0.10
EVIDENCE_GAP_AT_RISK_MAX = 0.25
EVIDENCE_GAP_AT_RISK_MAX_COUNT = 3  # |G| must be below this for at risk

# Engineering flow
OPEN_PR_AGE_ON_TRACK_BELOW = 4.0  # days; under 4 on track
OPEN_PR_AGE_AT_RISK_MAX = 7.0  # 4 to 7 inclusive at risk
FIRST_REVIEW_ON_TRACK_MAX = 48.0  # hours
FIRST_REVIEW_AT_RISK_MAX = 72.0
PRS_MERGED_ON_TRACK_MIN = 2
PRS_MERGED_AT_RISK_MIN = 1
OPEN_PRS_PER_ACTIVE_ON_TRACK_MAX = 2.0
OPEN_PRS_PER_ACTIVE_AT_RISK_MAX = 4.0
FLOW_MIN_PRS_TOUCHED = 3

# Quality and reliability
APPROVED_SHARE_ON_TRACK = 0.90
APPROVED_SHARE_AT_RISK = 0.70

# Ownership and capacity
TOP_OWNER_ON_TRACK_MAX = 0.50
TOP_OWNER_AT_RISK_MAX = 0.70
TOP_OWNER_MIN_TEAM = 3
FORMER_MEMBER_ON_TRACK_MAX = 0.20
FORMER_MEMBER_AT_RISK_MAX = 0.40
ACTIVE_ENGINEER_ON_TRACK = 0.60
ACTIVE_ENGINEER_AT_RISK = 0.40

# Blocker and risk trends
RISK_DELTA_ON_TRACK_MAX = 0
RISK_DELTA_AT_RISK_MAX = 1


# ---------------------------------------------------------------- bands


def band_higher(value: float, on_track_min: float, at_risk_min: float) -> str:
    if value >= on_track_min:
        return ON_TRACK
    if value >= at_risk_min:
        return AT_RISK
    return OFF_TRACK


def band_lower(value: float, on_track_max: float, at_risk_max: float) -> str:
    if value <= on_track_max:
        return ON_TRACK
    if value <= at_risk_max:
        return AT_RISK
    return OFF_TRACK


def band_open_pr_age(days: float) -> str:
    if days < OPEN_PR_AGE_ON_TRACK_BELOW:
        return ON_TRACK
    if days <= OPEN_PR_AGE_AT_RISK_MAX:
        return AT_RISK
    return OFF_TRACK


def band_evidence_gap(share: float, gap_count: int) -> str:
    if share <= EVIDENCE_GAP_ON_TRACK_MAX:
        return ON_TRACK
    if share <= EVIDENCE_GAP_AT_RISK_MAX and gap_count < EVIDENCE_GAP_AT_RISK_MAX_COUNT:
        return AT_RISK
    return OFF_TRACK


# ---------------------------------------------------------------- results


@dataclass(frozen=True)
class Measure:
    key: str
    direction: str  # higher | lower | context | unavailable
    value: float | None = None
    band: str | None = None
    skipped_reason: str | None = None

    @property
    def score(self) -> float | None:
        return BAND_SCORE[self.band] if self.band else None

    def as_json(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "direction": self.direction,
            "value": self.value,
            "band": self.band,
            "score": self.score,
            "skippedReason": self.skipped_reason,
        }


def scored(key: str, direction: str, value: float | None, band_of, missing_reason: str) -> Measure:
    if value is None:
        return Measure(key, direction, None, None, missing_reason)
    return Measure(key, direction, value, band_of(value))


@dataclass(frozen=True)
class Dimension:
    key: str
    weight: int
    measures: list[Measure]
    missing_reason: str | None = None

    @property
    def score(self) -> float | None:
        if self.missing_reason:
            return None
        scores = [m.score for m in self.measures if m.score is not None]
        return min(scores) if scores else None

    @property
    def present(self) -> bool:
        return self.score is not None

    def effective_missing_reason(self) -> str | None:
        if self.missing_reason:
            return self.missing_reason
        return None if self.present else "no_scored_measures"

    def as_json(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "weight": self.weight,
            "score": self.score,
            "missingReason": self.effective_missing_reason(),
            "measures": [m.as_json() for m in self.measures],
        }


@dataclass(frozen=True)
class HealthResult:
    rubric_version: str
    reporting_week: date
    health_score: float | None
    health_status: str
    coverage: float
    dimensions: list[Dimension]

    def dimensions_json(self) -> list[dict[str, Any]]:
        return [d.as_json() for d in self.dimensions]


# ---------------------------------------------------------------- inputs


@dataclass(frozen=True)
class DeliveryInputs:
    has_sow: bool
    tasks_due: int  # |D_due|
    supported_due: int  # tasks in D_due that are supported or overridden to done
    evidence_gap_past_due: int  # |G|


@dataclass(frozen=True)
class HealthInputs:
    reporting_week: date
    delivery: DeliveryInputs
    flow: dict[str, float | None]  # project_metrics at w* (T5.5, T5.6)
    ownership: dict[str, float | None]  # this run's T5.7 metrics
    has_ownership_run: bool  # project_runs.source_runs has one of the project's repositories
    has_members: bool
    risk_count_now: int | None  # N(this run); None when the run has no sow_findings rows
    risk_count_previous: int | None  # N(previous published run); None when there is none


# ---------------------------------------------------------------- dimensions


def delivery_dimension(d: DeliveryInputs) -> Dimension:
    measures: list[Measure] = []
    missing = None
    if not d.has_sow:
        missing = "no_sow"
    elif d.tasks_due == 0:
        missing = "no_tasks_due"
    if missing:
        measures = [
            Measure("supported_share", "higher", skipped_reason=missing),
            Measure("evidence_gap_past_due", "lower", skipped_reason=missing),
        ]
        return Dimension("delivery", WEIGHT_DELIVERY, measures, missing)
    supported = d.supported_due / d.tasks_due
    gap = d.evidence_gap_past_due / d.tasks_due
    measures = [
        Measure(
            "supported_share",
            "higher",
            supported,
            band_higher(supported, SUPPORTED_SHARE_ON_TRACK, SUPPORTED_SHARE_AT_RISK),
        ),
        Measure("evidence_gap_past_due", "lower", gap, band_evidence_gap(gap, d.evidence_gap_past_due)),
    ]
    return Dimension("delivery", WEIGHT_DELIVERY, measures)


def flow_dimension(flow: dict[str, float | None], ownership: dict[str, float | None]) -> Dimension:
    open_prs = flow.get("open_prs_end_of_week")
    active = ownership.get("active_contributors")
    if open_prs is None or active is None:
        per_active = Measure("open_prs_per_active_contributor", "lower", skipped_reason="no_value")
    elif active == 0:
        per_active = Measure(
            "open_prs_per_active_contributor", "lower", skipped_reason="no_active_contributors"
        )
    else:
        ratio = open_prs / active
        per_active = Measure(
            "open_prs_per_active_contributor",
            "lower",
            ratio,
            band_lower(ratio, OPEN_PRS_PER_ACTIVE_ON_TRACK_MAX, OPEN_PRS_PER_ACTIVE_AT_RISK_MAX),
        )
    measures = [
        scored(
            "median_open_pr_age_days",
            "lower",
            flow.get("median_open_pr_age_days"),
            band_open_pr_age,
            "no_open_prs",
        ),
        scored(
            "median_time_to_first_review_hours",
            "lower",
            flow.get("median_time_to_first_review_hours"),
            lambda v: band_lower(v, FIRST_REVIEW_ON_TRACK_MAX, FIRST_REVIEW_AT_RISK_MAX),
            "no_reviews",
        ),
        scored(
            "prs_merged",
            "higher",
            flow.get("prs_merged"),
            lambda v: band_higher(v, PRS_MERGED_ON_TRACK_MIN, PRS_MERGED_AT_RISK_MIN),
            "no_value",
        ),
        per_active,
    ]
    touched = flow.get("prs_touched")
    missing = None
    if touched is None:
        missing = "no_flow_metrics"
    elif touched < FLOW_MIN_PRS_TOUCHED:
        missing = "too_few_prs"
    return Dimension("flow", WEIGHT_FLOW, measures, missing)


def quality_dimension(flow: dict[str, float | None]) -> Dimension:
    merged = flow.get("prs_merged")
    measures = [
        scored(
            "merged_prs_approved_share",
            "higher",
            flow.get("merged_prs_approved_share"),
            lambda v: band_higher(v, APPROVED_SHARE_ON_TRACK, APPROVED_SHARE_AT_RISK),
            "no_merged_prs",
        ),
        Measure("changes_requested_share", "context", flow.get("changes_requested_share")),
        Measure("build_success_rate", "unavailable", skipped_reason="no_source"),
        Measure("incident_count", "unavailable", skipped_reason="no_source"),
    ]
    missing = "no_merged_prs" if not merged else None
    return Dimension("quality", WEIGHT_QUALITY, measures, missing)


def ownership_dimension(
    ownership: dict[str, float | None], has_ownership_run: bool, has_members: bool
) -> Dimension:
    team = ownership.get("team_size_engineering")
    if team is not None and team < TOP_OWNER_MIN_TEAM:
        top = Measure("top_owner_share", "lower", ownership.get("top_owner_share"), None, "small_team")
    else:
        top = scored(
            "top_owner_share",
            "lower",
            ownership.get("top_owner_share"),
            lambda v: band_lower(v, TOP_OWNER_ON_TRACK_MAX, TOP_OWNER_AT_RISK_MAX),
            "no_value",
        )
    active = ownership.get("active_engineers")
    if not team or active is None:
        active_share = Measure("active_engineer_share", "higher", skipped_reason="no_engineers")
    else:
        share = active / team
        active_share = Measure(
            "active_engineer_share",
            "higher",
            share,
            band_higher(share, ACTIVE_ENGINEER_ON_TRACK, ACTIVE_ENGINEER_AT_RISK),
        )
    measures = [
        top,
        scored(
            "former_member_line_share",
            "lower",
            ownership.get("former_member_line_share"),
            lambda v: band_lower(v, FORMER_MEMBER_ON_TRACK_MAX, FORMER_MEMBER_AT_RISK_MAX),
            "no_value",
        ),
        active_share,
    ]
    missing = None
    if not has_ownership_run:
        missing = "no_ownership_run"
    elif not has_members:
        missing = "no_project_members"
    return Dimension("ownership", WEIGHT_OWNERSHIP, measures, missing)


def risk_dimension(now: int | None, previous: int | None) -> Dimension:
    missing = None
    if now is None:
        missing = "no_sow_findings"
    elif previous is None:
        missing = "no_previous_run"
    if missing:
        return Dimension("risk", WEIGHT_RISK, [Measure("delta", "lower", skipped_reason=missing)], missing)
    delta = now - previous
    measure = Measure(
        "delta", "lower", float(delta), band_lower(delta, RISK_DELTA_ON_TRACK_MAX, RISK_DELTA_AT_RISK_MAX)
    )
    return Dimension("risk", WEIGHT_RISK, [measure])


# ---------------------------------------------------------------- total


def health_status(score: float | None) -> str:
    if score is None:
        return "insufficient_data"
    if score >= STATUS_ON_TRACK_MIN:
        return ON_TRACK
    if score >= STATUS_AT_RISK_MIN:
        return AT_RISK
    return OFF_TRACK


def combine(dimensions: list[Dimension], reporting_week: date) -> HealthResult:
    present = [d for d in dimensions if d.present]
    weight = sum(d.weight for d in present)
    coverage = weight / 100
    score = None
    if coverage >= MIN_COVERAGE and weight > 0:
        score = sum(d.weight * d.score for d in present) / weight
    return HealthResult(RUBRIC_VERSION, reporting_week, score, health_status(score), coverage, dimensions)


def score_project(inputs: HealthInputs) -> HealthResult:
    dimensions = [
        delivery_dimension(inputs.delivery),
        flow_dimension(inputs.flow, inputs.ownership),
        quality_dimension(inputs.flow),
        ownership_dimension(inputs.ownership, inputs.has_ownership_run, inputs.has_members),
        risk_dimension(inputs.risk_count_now, inputs.risk_count_previous),
    ]
    return combine(dimensions, inputs.reporting_week)

