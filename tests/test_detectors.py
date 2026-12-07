"""Deterministic pattern detectors over crafted experiences."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from learnweave.config import DetectionConfig
from learnweave.core import Provenance, SourceKind
from learnweave.core.models import ConditionOperator, RiskLevel, Volatility
from learnweave.experiences.models import (
    EvaluationMethod,
    Experience,
    ExperienceType,
    ExperienceView,
    Metric,
    Outcome,
    OutcomeStatus,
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
        provenance=Provenance(source_id=f"src-{i % 3}", source_kind=SourceKind.AGENT),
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
            provenance=experience.provenance,
            recorded_at=when,
        )
    )
    return ExperienceView(experience=experience, outcome=outcome)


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
    assert drafts["trend", "latency", "region='eu'"].subject == "latency when region == eu"
    assert "decreasing" in drafts["trend", "throughput"].claim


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
    assert alice.claim == "Actor alice prefers dark mode (3 of 4 preference statements)."
    assert [c.describe() for c in alice.conditions] == ["actor == alice"]
    assert alice.knowledge_type is KnowledgeType.PREFERENCE
    assert alice.counter_experience_ids == ("exp-3",)
    anyone = drafts["preference", "*", "'email'"]
    assert anyone.claim.startswith("Users in this scope prefer email")
    assert anyone.conditions == ()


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
