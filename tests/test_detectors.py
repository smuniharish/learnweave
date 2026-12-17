"""Deterministic pattern detectors over crafted experiences."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

import pytest

from learnweave.config import DetectionConfig
from learnweave.core import Provenance, SourceKind
from learnweave.core.models import CollectionMethod, ConditionOperator, RiskLevel, Volatility
from learnweave.evidence.models import TrendDirection, fit_trend
from learnweave.experiences.models import (
    EvaluationMethod,
    Experience,
    ExperienceType,
    ExperienceView,
    Metric,
    Observation,
    ObservationBasis,
    ObservationCategory,
    Outcome,
    OutcomeStatus,
    VerificationStatus,
)
from learnweave.intelligence import (
    AnomalyDetector,
    CriticalEventDetector,
    DetectionContext,
    OutcomeAssociationDetector,
    PatternType,
    PerformanceDetector,
    PreferenceDetector,
    ProcedureDetector,
    TemporalDetector,
    TrendDetector,
)
from learnweave.knowledge import KnowledgeType
from tests.support import SCOPE, START

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from learnweave.core.models import ContextValue
    from learnweave.intelligence import PatternDetector, PatternDraft

OK = OutcomeStatus.SUCCESS
FAIL = OutcomeStatus.FAILURE


def view(
    i: int,
    status: OutcomeStatus | None = OK,
    *,
    context: Mapping[str, ContextValue] | None = None,
    at: datetime | None = None,
    steps: tuple[str, ...] = (),
    kind: ExperienceType = ExperienceType.EXECUTION,
    categories: Iterable[str] = (),
    metrics: Iterable[Metric] = (),
    method: EvaluationMethod = EvaluationMethod.DIRECT,
    actor: str | None = None,
    source: Provenance | None = None,
    evaluated_by: Provenance | None = None,
    observed: tuple[ObservationBasis, VerificationStatus, Provenance] | None = None,
) -> ExperienceView:
    when = at or START + timedelta(hours=i)
    experience = Experience(
        id=f"exp-{i}",
        scope=SCOPE,
        type=kind,
        categories=frozenset(categories),
        description=f"experience {i}",
        payload={},
        occurred_at=when,
        recorded_at=when,
        context=dict(context or {}),
        provenance=source or Provenance(source_id=f"src-{i % 3}", source_kind=SourceKind.AGENT),
        external_id=None,
        actor_ref=actor,
        execution_ref=None,
        steps=steps,
        metadata={},
        content_digest="digest",
    )
    outcome = (
        None
        if status is None
        else Outcome(
            id=f"out-{i}",
            scope=SCOPE,
            experience_id=experience.id,
            status=status,
            evaluator="judge",
            method=method,
            metrics=tuple(metrics),
            summary=None,
            provenance=evaluated_by or experience.provenance,
            recorded_at=when,
        )
    )
    observations = ()
    if observed is not None:
        basis, verification, by = observed
        observations = (
            Observation(
                id=f"obs-{i}",
                scope=SCOPE,
                experience_id=experience.id,
                category=ObservationCategory.MEASUREMENT,
                basis=basis,
                description="health endpoint returned 200",
                values={},
                verification=verification,
                provenance=by,
                recorded_at=when,
            ),
        )
    return ExperienceView(experience=experience, outcome=outcome, observations=observations)


def detect(
    detector: PatternDetector, views: Sequence[ExperienceView], **config: object
) -> dict[tuple[str, ...], PatternDraft]:
    context = DetectionContext(
        views=views, config=DetectionConfig.model_validate(config), drift_threshold=0.2
    )
    drafts = detector.detect(context)
    for draft in drafts:
        assert draft.causal is False
    return {draft.signature: draft for draft in drafts}


def test_outcome_association_finds_failure_and_success_conditions() -> None:
    views = [view(i, OK if i == 0 else FAIL, context={"tool": "a"}) for i in range(6)]
    views += [view(i, context={"tool": "b"}) for i in range(6, 12)]

    drafts = detect(OutcomeAssociationDetector(), views)

    assert set(drafts) == {("failure", "tool='a'"), ("success", "tool='b'")}
    failure = drafts["failure", "tool='a'"]
    assert failure.type is PatternType.FAILURE
    assert failure.knowledge_type is KnowledgeType.TOOL
    assert failure.risk is RiskLevel.MEDIUM
    assert "association, not a proven cause" in failure.claim
    assert (failure.support.matches, failure.support.sample_size) == (5, 6)
    assert (failure.support.baseline_rate, failure.support.lift) == (0.0, 100.0)
    assert failure.counter_experience_ids == ("exp-0",)
    assert failure.representation["relationship"] == "association"
    assert not failure.stability.stable
    success = drafts["success", "tool='b'"]
    assert success.type is PatternType.SUCCESS
    assert success.risk is RiskLevel.LOW
    assert success.support.baseline_rate == 0.166667
    assert success.support.lift == 6.0
    assert success.support.baseline_size == 6


def test_outcome_association_classifies_attributes_and_ignores_weak_groups() -> None:
    views = [
        view(
            i,
            FAIL if i < 6 else OK,
            context={
                "approach": "x" if i < 6 else "y",
                "zone": "north" if i < 6 else "south",
                "shift": "day" if i % 6 < 3 else "night",
                "host": "h1" if i < 2 else "h2",
            },
        )
        for i in range(12)
    ]
    views += [view(20, OutcomeStatus.UNKNOWN, context={"zone": "north"}), view(21, None)]

    drafts = detect(OutcomeAssociationDetector(), views)

    assert set(drafts) == {
        ("failure", "approach='x'"),
        ("success", "approach='y'"),
        ("failure", "zone='north'"),
        ("success", "zone='south'"),
    }
    assert drafts["failure", "approach='x'"].knowledge_type is KnowledgeType.STRATEGIC
    assert drafts["success", "approach='y'"].knowledge_type is KnowledgeType.STRATEGIC
    assert drafts["failure", "zone='north'"].knowledge_type is KnowledgeType.FAILURE
    assert drafts["success", "zone='south'"].knowledge_type is KnowledgeType.SUCCESS
    assert drafts["failure", "zone='north'"].support.sample_size == 6


def test_outcome_association_needs_enough_decided_cases() -> None:
    views = [view(i, FAIL if i < 3 else OK, context={"tool": "a"}) for i in range(5)]

    assert detect(OutcomeAssociationDetector(), views) == {}


def test_composite_pattern_only_when_combination_beats_each_condition() -> None:
    views = []
    for i in range(16):
        region, tier = ("eu", "us")[i % 2], ("gold", "free")[(i // 2) % 2]
        failing = region == "eu" and tier == "gold"
        views.append(view(i, FAIL if failing else OK, context={"region": region, "tier": tier}))
    views.append(view(16, context={"region": "us"}))

    drafts = detect(OutcomeAssociationDetector(), views)

    composite = drafts["failure", "region='eu'", "tier='gold'"]
    assert composite.type is PatternType.COMPOSITE
    assert [c.describe() for c in composite.conditions] == ["region == eu", "tier == gold"]
    assert composite.support.rate == 1.0
    assert drafts["failure", "region='eu'"].support.rate == 0.5
    assert not [s for s in drafts if s[0] == "success" and len(s) == 3]


def test_numeric_context_is_reported_as_correlation_not_causation() -> None:
    noise = [5, 1, 4, 2, 3, 6, 1, 5, 3, 2, 4, 6]
    views = []
    for i in range(12):
        context: dict[str, ContextValue] = {
            "load": i + 1,
            "queue": 12 - i,
            "flag": bool(i % 2),
            "pair": i % 2,
            "noise": noise[i],
        }
        if i < 4:
            context["sparse"] = i
        views.append(view(i, FAIL if i >= 8 else OK, context=context))

    drafts = detect(OutcomeAssociationDetector(), views)
    correlations = {s: d for s, d in drafts.items() if s[0] == "correlation"}

    assert set(correlations) == {("correlation", "load"), ("correlation", "queue")}
    load = correlations["correlation", "load"]
    assert load.type is PatternType.CORRELATION
    assert load.knowledge_type is KnowledgeType.BEHAVIORAL
    assert "rises" in load.claim
    assert "correlation, not a proven cause" in load.claim
    assert load.representation["relationship"] == "correlation"
    (condition,) = load.conditions
    assert (condition.operator, condition.value) == (ConditionOperator.GT, 7.5)
    assert (load.support.matches, load.support.sample_size, load.support.rate) == (4, 5, 0.8)
    queue = correlations["correlation", "queue"]
    assert "falls" in queue.claim
    assert queue.conditions[0].operator is ConditionOperator.LTE
    assert queue.support.baseline_size == 7


def test_correlation_needs_failures_on_both_sides_and_enough_matches() -> None:
    views = [view(i, FAIL if i >= 10 else OK, context={"load": i + 1}) for i in range(12)]
    views += [view(20 + i, context={"calm": i}) for i in range(10)]

    drafts = detect(OutcomeAssociationDetector(), views)

    assert not [s for s in drafts if s[0] == "correlation"]


def test_procedure_detector_groups_identical_steps_per_goal() -> None:
    good, bad, mixed, rare, deploy = ("a1", "a2"), ("b1",), ("c1",), ("d1",), ("e1", "e2")
    shared = {"error_code": 503, "service": "payments", "task": "recover"}
    views = [
        view(
            i,
            FAIL if i == 0 else OK,
            context={**shared, "region": f"r{i}"},
            steps=good,
            kind=ExperienceType.RECOVERY,
            method=EvaluationMethod.MODEL_ASSISTED if i == 1 else EvaluationMethod.DIRECT,
        )
        for i in range(5)
    ]
    views += [view(10 + i, FAIL, context=shared, steps=bad) for i in range(3)]
    views += [view(20 + i, OK if i < 2 else FAIL, context=shared, steps=mixed) for i in range(4)]
    views += [view(30 + i, context=shared, steps=rare) for i in range(2)]
    views += [view(40 + i, context={"task": "deploy"}, steps=deploy) for i in range(3)]
    views += [
        view(50, context={"region": "eu"}, steps=good),
        view(51, context=shared),
        view(52, OutcomeStatus.CANCELLED, context=shared, steps=bad),
    ]

    drafts = detect(ProcedureDetector(), views)

    assert set(drafts) == {
        ("success", "error_code", "503", *good),
        ("failure", "error_code", "503", *bad),
        ("success", "task", "'deploy'", *deploy),
    }
    recovery = drafts["success", "error_code", "503", *good]
    assert recovery.type is PatternType.RECOVERY
    assert recovery.knowledge_type is KnowledgeType.PROCEDURAL
    assert recovery.subject == "error_code = 503"
    assert [c.describe() for c in recovery.conditions] == [
        "error_code == 503",
        "service == payments",
        "task == recover",
    ]
    assert "succeeded in 4 of 5" in recovery.claim
    assert recovery.support.model_assisted_share == 0.25
    assert recovery.support.baseline_rate == 0.444444
    assert "versus 44%" in recovery.explanation
    assert not recovery.stability.stable
    failure = drafts["failure", "error_code", "503", *bad]
    assert failure.type is PatternType.FAILURE
    assert failure.knowledge_type is KnowledgeType.FAILURE
    assert "avoid relying on it" in failure.claim
    assert failure.support.baseline_rate == 0.272727
    sequence = drafts["success", "task", "'deploy'", *deploy]
    assert sequence.type is PatternType.SEQUENCE
    assert sequence.support.baseline_rate is None
    assert sequence.support.lift is None
    assert sequence.explanation.endswith("success rate 100%.")


AGENT = Provenance(source_id="agent-1", source_kind=SourceKind.AGENT)
HUMAN = Provenance(source_id="alice", source_kind=SourceKind.HUMAN)
MONITOR = Provenance(source_id="http-monitor", source_kind=SourceKind.TOOL)
MODEL = Provenance(source_id="llm", source_kind=SourceKind.MODEL)
EXTRACTED = Provenance(
    source_id="parser", source_kind=SourceKind.APPLICATION, method=CollectionMethod.MODEL_EXTRACTION
)
DIRECT = EvaluationMethod.DIRECT
VERIFIED = VerificationStatus.VERIFIED


@pytest.mark.parametrize(
    ("settings", "model_derived", "verified"),
    [
        pytest.param(
            {"source": MODEL, "evaluated_by": MONITOR}, 1.0, 0.0, id="model-origin-direct"
        ),
        pytest.param(
            {"source": EXTRACTED, "evaluated_by": MONITOR}, 1.0, 0.0, id="model-extracted"
        ),
        pytest.param(
            {"source": HUMAN, "evaluated_by": HUMAN, "method": EvaluationMethod.MODEL_ASSISTED},
            0.0,
            0.0,
            id="human-origin-model-assisted",
        ),
        pytest.param({"source": AGENT, "evaluated_by": MODEL}, 1.0, 0.0, id="model-evaluated"),
        pytest.param({"source": AGENT}, 0.0, 0.0, id="self-reported-direct"),
        pytest.param({"source": MONITOR}, 0.0, 0.0, id="system-self-reported"),
        pytest.param(
            {"source": AGENT, "evaluated_by": MONITOR}, 0.0, 1.0, id="independent-monitor"
        ),
        pytest.param(
            {"source": AGENT, "evaluated_by": HUMAN, "method": EvaluationMethod.HUMAN},
            0.0,
            1.0,
            id="human-evaluated",
        ),
        pytest.param(
            {"source": AGENT, "observed": (ObservationBasis.DIRECT, VERIFIED, MONITOR)},
            0.0,
            1.0,
            id="verified-direct-observation",
        ),
        pytest.param(
            {
                "source": AGENT,
                "observed": (ObservationBasis.DIRECT, VerificationStatus.UNVERIFIED, MONITOR),
            },
            0.0,
            0.0,
            id="unverified-direct-observation",
        ),
        pytest.param(
            {"source": AGENT, "observed": (ObservationBasis.DERIVED, VERIFIED, MONITOR)},
            0.0,
            0.0,
            id="verified-derived-observation",
        ),
        pytest.param(
            {"source": MODEL, "observed": (ObservationBasis.DIRECT, VERIFIED, MONITOR)},
            1.0,
            0.0,
            id="model-origin-verified-observation",
        ),
    ],
)
def test_pattern_support_separates_provenance_from_evaluation_method(
    settings: dict[str, Any], model_derived: float, verified: float
) -> None:
    views = [view(i, context={"task": "deploy"}, steps=("ship",), **settings) for i in range(4)]

    (draft,) = detect(ProcedureDetector(), views).values()

    assert draft.support.model_derived_share == model_derived
    assert draft.support.verified_share == verified


@pytest.mark.parametrize(
    ("observed", "verified"),
    [
        pytest.param((ObservationBasis.DIRECT, VERIFIED, HUMAN), 1.0, id="verified-statement"),
        pytest.param(
            (ObservationBasis.DIRECT, VerificationStatus.UNVERIFIED, HUMAN), 0.0, id="unverified"
        ),
        pytest.param(None, 0.0, id="no-observation"),
    ],
)
def test_experiences_without_an_outcome_are_verified_only_by_direct_observation(
    observed: tuple[ObservationBasis, VerificationStatus, Provenance] | None, verified: float
) -> None:
    views = [
        view(
            i,
            None,
            kind=ExperienceType.FEEDBACK,
            categories={"preference"},
            context={"preference": "email"},
            actor="alice",
            source=HUMAN,
            observed=observed,
        )
        for i in range(4)
    ]

    (draft,) = detect(PreferenceDetector(), views).values()

    assert draft.support.verified_share == verified


def test_mixed_origin_support_is_only_partly_verified() -> None:
    views = [
        view(
            i,
            context={"task": "deploy"},
            steps=("ship",),
            source=MODEL if i % 2 else AGENT,
            evaluated_by=MONITOR,
        )
        for i in range(4)
    ]

    (draft,) = detect(ProcedureDetector(), views).values()

    assert draft.support.model_assisted_share == 0.0
    assert draft.support.model_derived_share == 0.5
    assert draft.support.verified_share == 0.5


def test_small_support_settings_still_need_two_occurrences() -> None:
    views = [view(i, context={"task": "deploy"}, steps=("ship",)) for i in range(2)]

    assert len(detect(ProcedureDetector(), views, min_support=1)) == 1
    assert detect(ProcedureDetector(), views[:1], min_support=1) == {}


def test_performance_detector_finds_bottlenecks() -> None:
    slow, fast = [30, 32, 35], [10, 11, 9, 10, 12, 10]
    views = [
        view(
            i,
            context={"supplier": "slow", "line": "l1" if i < 2 else "l2"},
            metrics=[Metric(name="duration", value=v, unit="s"), Metric(name="cost", value=5)],
        )
        for i, v in enumerate(slow)
    ]
    views += [
        view(
            10 + i,
            context={"supplier": "fast", "line": "l2"},
            metrics=[Metric(name="duration", value=v, unit="s"), Metric(name="cost", value=0)],
        )
        for i, v in enumerate(fast)
    ]
    views += [view(20 + i, metrics=[Metric(name="rare", value=i)]) for i in range(4)]
    views.append(view(30, None, context={"supplier": "slow"}))

    drafts = detect(PerformanceDetector(), views)

    assert set(drafts) == {("performance", "duration", "supplier='slow'")}
    draft = drafts["performance", "duration", "supplier='slow'"]
    assert draft.type is PatternType.PERFORMANCE
    assert "3.2 times higher when supplier == slow (median 32 s versus 10 s)" in draft.claim
    assert draft.support.matches == 3
    assert draft.support.lift == 2.0
    assert draft.stability.stable


def test_trend_detector_finds_steady_changes_overall_and_per_segment() -> None:
    noisy = [10, 30, 12, 28, 11, 31, 13, 27, 10, 29, 12, 30]
    views = []
    for i in range(12):
        metrics = [
            Metric(name="latency", value=100 + 10 * i, unit="ms"),
            Metric(name="throughput", value=500 - 20 * i),
            Metric(name="flat", value=7),
            Metric(name="zero", value=(-1) ** i),
            Metric(name="gentle", value=1000 + i),
            Metric(name="noisy", value=noisy[i]),
        ]
        if i < 3:
            metrics.append(Metric(name="sparse", value=i))
        views.append(
            view(
                i,
                context={"region": ("eu", "us")[i % 2], "env": "prod"},
                at=START + timedelta(days=i),
                metrics=metrics,
            )
        )
    views += [
        view(100 + i, at=START + timedelta(days=i % 2), metrics=[Metric(name="burst", value=i)])
        for i in range(6)
    ]

    drafts = detect(TrendDetector(), views)

    assert set(drafts) == {
        ("trend", "latency"),
        ("trend", "latency", "region='eu'"),
        ("trend", "latency", "region='us'"),
        ("trend", "throughput"),
        ("trend", "throughput", "region='eu'"),
        ("trend", "throughput", "region='us'"),
    }
    latency = drafts["trend", "latency"]
    assert latency.type is PatternType.TREND
    assert latency.volatility is Volatility.VOLATILE
    assert latency.claim.startswith("latency has been increasing")
    assert "+10 ms per day" in latency.claim
    assert latency.support.rate == 1.0
    assert latency.support.trend is not None
    assert latency.support.trend.direction is TrendDirection.INCREASING
    assert latency.support.trend.slope == pytest.approx(10.0)
    assert "coefficient of determination 1.00" in latency.explanation
    assert drafts["trend", "latency", "region='eu'"].subject == "latency when region == eu"
    assert "decreasing" in drafts["trend", "throughput"].claim


def test_trend_detector_ignores_a_trend_made_by_one_outlier() -> None:
    values = [10, 10.2, 9.9, 10.1, 10, 9.8, 10.1, 30]
    views = [
        view(i, at=START + timedelta(days=i), metrics=[Metric(name="latency", value=v)])
        for i, v in enumerate(values)
    ]
    rising = [
        view(i, at=START + timedelta(days=i), metrics=[Metric(name="latency", value=10 + i)])
        for i in range(8)
    ]

    assert detect(TrendDetector(), views) == {}
    assert set(detect(TrendDetector(), rising)) == {("trend", "latency")}


def test_fit_trend_of_a_perfect_line_is_certain() -> None:
    fit = fit_trend([0, 1, 2, 3], [5, 3, 1, -1])

    assert fit is not None
    assert (fit.slope, fit.slope_standard_error, fit.r_squared) == (-2.0, 0.0, 1.0)
    assert (fit.slope_low, fit.slope_high, fit.residual_std) == (-2.0, -2.0, 0.0)
    assert fit.direction is TrendDirection.DECREASING
    assert fit.confidence == 1.0
    assert fit.robust


def test_fit_trend_of_a_noisy_rise_reports_its_uncertainty() -> None:
    fit = fit_trend([0, 1, 2, 3, 4, 5], [1.0, 2.6, 2.4, 4.4, 4.6, 6.4])

    assert fit is not None
    assert fit.direction is TrendDirection.INCREASING
    assert fit.slope_low > 0 < fit.slope_standard_error
    assert fit.slope_low < fit.slope < fit.slope_high
    assert 0.9 < fit.r_squared < 1.0
    assert 0.99 < fit.confidence < 1.0
    assert fit.robust


def test_fit_trend_of_a_flat_series_has_no_direction() -> None:
    fit = fit_trend([0, 1, 2, 3, 4, 5], [5.0, 5.2, 4.9, 5.1, 4.8, 5.1])

    assert fit is not None
    assert fit.direction is TrendDirection.FLAT
    assert fit.slope_low < 0 < fit.slope_high
    assert fit.confidence < 0.9


def test_fit_trend_flags_an_outlier_driven_slope_as_not_robust() -> None:
    fit = fit_trend([0, 1, 2, 3, 4, 5], [1.0, 1.0, 1.0, 1.0, 1.0, 9.0])

    assert fit is not None
    assert fit.slope > 0
    assert not fit.robust


def test_fit_trend_of_a_small_sample_has_a_wide_interval() -> None:
    small = fit_trend([0, 1, 2], [1.0, 2.2, 2.9])
    large = fit_trend(
        [i / 3 for i in range(9)], [1.0 + 0.95 * i / 3 + (-0.1) ** i for i in range(9)]
    )

    assert small is not None
    assert large is not None
    assert small.points == 3
    assert small.slope_high - small.slope_low > 3 * (large.slope_high - large.slope_low)


@pytest.mark.parametrize(
    ("xs", "ys"),
    [
        pytest.param([0, 1], [1.0, 2.0], id="insufficient-points"),
        pytest.param([0, 1, 2, 3], [4.0, 4.0, 4.0, 4.0], id="zero-variance"),
        pytest.param([2, 2, 2], [1.0, 2.0, 3.0], id="one-instant"),
    ],
)
def test_fit_trend_needs_a_fittable_series(xs: list[float], ys: list[float]) -> None:
    assert fit_trend(xs, ys) is None


def test_anomaly_detector_flags_outliers_and_critical_ones() -> None:
    latency = [100, 101, 99, 100, 102, 98, 100, 101, 99, 5000]
    score = [50, 51, 49, 50, 52, 48, 50, 51, 1, 49]
    views = [
        view(
            i,
            categories={"safety"} if i == 9 else (),
            metrics=[
                Metric(name="latency", value=latency[i], unit="ms"),
                Metric(name="score", value=score[i]),
                Metric(name="constant", value=1),
                *([Metric(name="few", value=i)] if i < 5 else []),
            ],
        )
        for i in range(10)
    ]

    drafts = detect(AnomalyDetector(), views)

    assert set(drafts) == {("anomaly", "latency", "high"), ("anomaly", "score", "low")}
    high = drafts["anomaly", "latency", "high"]
    assert high.critical
    assert high.knowledge_type is KnowledgeType.FAILURE
    assert high.risk is RiskLevel.CRITICAL
    assert high.experience_ids == ("exp-9",)
    assert "1 anomalously high latency values" in high.claim
    low = drafts["anomaly", "score", "low"]
    assert not low.critical
    assert low.knowledge_type is None
    assert low.risk is RiskLevel.MEDIUM


def test_critical_failures_become_constraints_from_one_occurrence() -> None:
    lab = {"zone": "lab", "machine": "m1"}
    views = [
        view(0, FAIL, context=lab, categories={"safety", "failure"}),
        view(1, FAIL, categories={"safety"}),
        view(2, OK, context=lab, categories={"safety"}),
        view(3, FAIL, context=lab, categories={"failure"}),
        view(4, OutcomeStatus.PARTIAL, context=lab, categories={"safety"}),
    ]

    drafts = detect(CriticalEventDetector(), views)

    assert set(drafts) == {
        ("critical", "safety", "machine='m1'", "zone='lab'"),
        ("critical", "safety"),
    }
    repeated = drafts["critical", "safety", "machine='m1'", "zone='lab'"]
    assert repeated.type is PatternType.CONSTRAINT
    assert repeated.knowledge_type is KnowledgeType.CONSTRAINT
    assert repeated.critical
    assert repeated.volatility is Volatility.STABLE
    assert "occurred when machine == m1 and zone == lab" in repeated.claim
    assert repeated.explanation == "2 safety failure(s); latest: experience 4"
    assert "the recorded conditions" in drafts["critical", "safety"].claim


def test_temporal_detector_compares_utc_windows() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    views = [
        view(i, FAIL if i else OK, at=START.replace(hour=2) + timedelta(days=i)) for i in range(3)
    ]
    views.append(view(3, FAIL, at=datetime(2026, 1, 9, 7, 30, tzinfo=ist)))
    views += [view(10 + i, at=START.replace(hour=14) + timedelta(days=i)) for i in range(8)]

    drafts = detect(TemporalDetector(), views)

    assert set(drafts) == {("temporal", "night")}
    night = drafts["temporal", "night"]
    assert night.type is PatternType.TEMPORAL
    assert night.conditions[0].operator is ConditionOperator.IN
    assert night.conditions[0].value == (0, 1, 2, 3, 4, 5)
    assert "75% versus 0%" in night.claim
    assert night.subject == "failures in the night (UTC 00-05)"


def test_preference_detector_counts_stated_preferences() -> None:
    feedback = ExperienceType.FEEDBACK
    views = [
        view(i, None, kind=feedback, actor="alice", context={"preference": "dark mode"})
        for i in range(3)
    ]
    views.append(view(3, None, kind=feedback, actor="alice", context={"preference": "light"}))
    views += [
        view(10 + i, None, categories={"preference"}, context={"preference": "email"})
        for i in range(3)
    ]
    views += [
        view(20, None, context={"preference": "email"}),
        view(21, None, kind=feedback, actor="bob"),
    ]

    drafts = detect(PreferenceDetector(), views)

    assert set(drafts) == {("preference", "alice", "'dark mode'"), ("preference", "*", "'email'")}
    alice = drafts["preference", "alice", "'dark mode'"]
    assert alice.claim == 'Actor alice prefers "dark mode" (3 of 4 preference statements).'
    assert [c.describe() for c in alice.conditions] == ["actor == alice"]
    assert alice.knowledge_type is KnowledgeType.PREFERENCE
    assert alice.counter_experience_ids == ("exp-3",)
    anyone = drafts["preference", "*", "'email'"]
    assert anyone.claim.startswith('Users in this scope prefer "email"')
    assert anyone.conditions == ()


def test_preference_claims_quote_a_sentence_without_its_closing_punctuation() -> None:
    stated = "  Cite the refund policy section in every answer.  "
    views = [
        view(i, None, kind=ExperienceType.FEEDBACK, actor="agent", context={"preference": stated})
        for i in range(3)
    ]

    (draft,) = detect(PreferenceDetector(), views).values()

    assert draft.claim == (
        'Actor agent prefers "Cite the refund policy section in every answer" '
        "(3 of 3 preference statements)."
    )
    assert draft.representation["preference"] == stated


def test_detectors_find_nothing_without_experiences() -> None:
    for detector in (
        OutcomeAssociationDetector(),
        ProcedureDetector(),
        PerformanceDetector(),
        TrendDetector(),
        AnomalyDetector(),
        CriticalEventDetector(),
        TemporalDetector(),
        PreferenceDetector(),
    ):
        assert detect(detector, []) == {}
