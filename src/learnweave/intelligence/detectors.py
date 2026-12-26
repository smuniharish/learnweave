"""Deterministic, explainable pattern detectors.

Every detector reports associations. None of them claims causation: the
``causal`` flag of their drafts is always ``False`` and claims are phrased
as associations.
"""

from __future__ import annotations

import math
import statistics
from abc import ABC, abstractmethod
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC as _UTC
from itertools import combinations
from typing import TYPE_CHECKING, ClassVar, TypedDict, override

from learnweave.core.models import (
    Condition,
    ConditionOperator,
    ProvenanceOrigin,
    RiskLevel,
    Volatility,
)
from learnweave.evidence.models import OutcomePolarity, TrendDirection, TrendStatistic, fit_trend
from learnweave.experiences.models import (
    EvaluationMethod,
    ExperienceType,
    ObservationBasis,
    OutcomeStatus,
    VerificationStatus,
)
from learnweave.intelligence.models import (
    MAX_REFERENCES,
    Detection,
    PatternDraft,
    PatternType,
    StabilityAssessment,
    SupportStatistics,
)
from learnweave.knowledge.types import KnowledgeType

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence
    from datetime import datetime

    from learnweave.config import DetectionConfig
    from learnweave.core.models import ContextValue
    from learnweave.experiences.models import ExperienceView

GOAL_ATTRIBUTES = ("error", "error_code", "trigger", "incident", "task", "goal")
"""Context attributes naming what a procedure handles, in priority order."""


@dataclass(frozen=True, slots=True)
class DetectionContext:
    """Input of one detection pass.

    Attributes:
        views: Current experiences, oldest first.
        config: Detection thresholds.
        drift_threshold: Rate change treated as drift.
    """

    views: Sequence[ExperienceView]
    config: DetectionConfig
    drift_threshold: float

    @property
    def discovery_support(self) -> int:
        """Return the smallest group size worth reporting as detected."""
        return max(2, math.ceil(self.config.min_support / 2))


class PatternDetector(ABC):
    """Extension point for pattern discovery.

    Implementations must be deterministic for the same input, reference
    experiences instead of copying them, and never claim causation.
    """

    name: ClassVar[str]
    """Detector name, used in pattern identity."""

    @abstractmethod
    def detect(self, context: DetectionContext) -> list[PatternDraft]:
        """Return the patterns found in ``context``."""


def _is_success(view: ExperienceView) -> bool:
    return view.outcome is not None and view.outcome.status is OutcomeStatus.SUCCESS


def _is_failure(view: ExperienceView) -> bool:
    return view.outcome is not None and view.outcome.status in {
        OutcomeStatus.FAILURE,
        OutcomeStatus.PARTIAL,
    }


def _decided(views: Iterable[ExperienceView]) -> list[ExperienceView]:
    decided = {OutcomeStatus.SUCCESS, OutcomeStatus.FAILURE, OutcomeStatus.PARTIAL}
    return [view for view in views if view.outcome is not None and view.outcome.status in decided]


def _stated(value: object) -> str:
    """Quote a stated preference verbatim, without its closing punctuation."""
    text = str(value).strip().rstrip(".!;,").strip()
    return f'"{text}"'


def _refs(views: Iterable[ExperienceView]) -> tuple[str, ...]:
    return tuple(view.experience.id for view in views)


def _support(
    matches: Sequence[ExperienceView],
    sample_size: int,
    baseline_rate: float | None = None,
    rate: float | None = None,
    baseline_size: int = 0,
    trend: TrendStatistic | None = None,
    polarity: OutcomePolarity = OutcomePolarity.NEUTRAL,
) -> SupportStatistics:
    observed = len(matches) / sample_size if rate is None else rate
    model_assisted = sum(
        view.outcome is not None and view.outcome.method is EvaluationMethod.MODEL_ASSISTED
        for view in matches
    )
    model_derived = sum(_model_derived(view) for view in matches)
    verified = sum(_verified(view) for view in matches)
    sources = {view.experience.provenance.source_id for view in matches}
    lift = None
    if baseline_rate is not None:
        lift = round(min(observed / baseline_rate, 100.0), 6) if baseline_rate > 0 else 100.0
    return SupportStatistics(
        sample_size=sample_size,
        matches=len(matches),
        rate=round(observed, 6),
        baseline_rate=None if baseline_rate is None else round(baseline_rate, 6),
        baseline_size=baseline_size if baseline_rate is not None else 0,
        lift=lift,
        independent_sources=len(sources),
        sources=tuple(sorted(sources))[:MAX_REFERENCES],
        model_assisted_share=round(model_assisted / len(matches), 6) if matches else 0.0,
        model_derived_share=round(model_derived / len(matches), 6) if matches else 0.0,
        verified_share=round(verified / len(matches), 6) if matches else 0.0,
        trend=trend,
        polarity=polarity,
    )


def _model_derived(view: ExperienceView) -> bool:
    return view.experience.provenance.model_derived or (
        view.outcome is not None and view.outcome.provenance.model_derived
    )


def _verified(view: ExperienceView) -> bool:
    """Return whether an independent, non-model process established this experience.

    An outcome reported by the experience's own producer is a claim, not a
    verification. One of these must establish it, without model involvement:
    a human evaluation; a direct or metric-based evaluation captured by a
    system other than the producer; or a verified direct observation.
    """
    outcome = view.outcome
    if _model_derived(view):
        return False
    if outcome is not None:
        if outcome.method is EvaluationMethod.MODEL_ASSISTED:
            return False
        origin = outcome.provenance.origin
        if outcome.method is EvaluationMethod.HUMAN and origin is ProvenanceOrigin.HUMAN_AUTHORED:
            return True
        if (
            outcome.method in {EvaluationMethod.DIRECT, EvaluationMethod.METRIC_BASED}
            and origin is ProvenanceOrigin.SYSTEM_OBSERVED
            and outcome.provenance.source_id != view.experience.provenance.source_id
        ):
            return True
    return any(
        observation.verification is VerificationStatus.VERIFIED
        and observation.basis is ObservationBasis.DIRECT
        and not observation.provenance.model_derived
        for observation in view.observations
    )


def _stability(
    views: Sequence[ExperienceView], flag: Callable[[ExperienceView], bool], threshold: float
) -> StabilityAssessment:
    ordered = sorted(views, key=lambda view: view.experience.occurred_at)
    if len(ordered) < 4:
        return StabilityAssessment(early_rate=None, late_rate=None, drift=0.0, stable=True)
    half = len(ordered) // 2
    early = sum(map(flag, ordered[:half])) / half
    late = sum(map(flag, ordered[half:])) / (len(ordered) - half)
    drift = abs(late - early)
    return StabilityAssessment(
        early_rate=round(early, 6),
        late_rate=round(late, 6),
        drift=round(drift, 6),
        stable=drift < threshold,
    )


class _Span(TypedDict):
    first_observed: datetime
    last_observed: datetime


def _span(views: Sequence[ExperienceView]) -> _Span:
    times = [view.experience.occurred_at for view in views]
    return {"first_observed": min(times), "last_observed": max(times)}


def _attribute_values(
    views: Iterable[ExperienceView], limit: int
) -> dict[str, Counter[ContextValue]]:
    counts: dict[str, Counter[ContextValue]] = defaultdict(Counter)
    for view in views:
        for attribute, value in view.experience.context.items():
            counts[attribute][value] += 1
    return {
        attribute: values for attribute, values in sorted(counts.items()) if len(values) <= limit
    }


def _knowledge_type(attribute: str, polarity: KnowledgeType) -> KnowledgeType:
    lowered = attribute.lower()
    if "tool" in lowered:
        return KnowledgeType.TOOL
    if any(word in lowered for word in ("strategy", "approach", "method", "plan")):
        return KnowledgeType.STRATEGIC
    return polarity


def _percent(value: float) -> str:
    return f"{value:.0%}"


_POLARITY = {"success": OutcomePolarity.BENEFICIAL, "failure": OutcomePolarity.HARMFUL}
"""Outcome polarity of the rate an outcome-association draft reports."""


class OutcomeAssociationDetector(PatternDetector):
    """Finds context conditions associated with unusual failure or success rates.

    Covers single-condition success and failure patterns, two-condition
    composite patterns and numeric correlations.
    """

    name = "outcome-association"

    @override
    def detect(self, context: DetectionContext) -> list[PatternDraft]:
        cases = _decided(context.views)
        if len(cases) < context.discovery_support * 2:
            return []
        drafts: list[PatternDraft] = []
        values = _attribute_values(cases, context.config.max_condition_values)
        for attribute, counter in values.items():
            for value, count in counter.items():
                if count < context.discovery_support:
                    continue
                conditions = (Condition(attribute=attribute, value=value),)
                drafts.extend(self._compare(context, cases, conditions))
        drafts.extend(self._composites(context, cases, values, drafts))
        drafts.extend(self._correlations(context, cases))
        return drafts

    def _compare(
        self,
        context: DetectionContext,
        cases: Sequence[ExperienceView],
        conditions: tuple[Condition, ...],
    ) -> list[PatternDraft]:
        def selected(view: ExperienceView) -> bool:
            return all(view.experience.context.get(c.attribute) == c.value for c in conditions)

        group = [view for view in cases if selected(view)]
        rest = [view for view in cases if not selected(view)]
        if len(group) < context.discovery_support or len(rest) < context.discovery_support:
            return []
        failure_rate = sum(map(_is_failure, group)) / len(group)
        base_failure = sum(map(_is_failure, rest)) / len(rest)
        lift = context.config.min_lift
        described = " and ".join(c.describe() for c in conditions)
        attribute = conditions[0].attribute
        pattern_type = PatternType.COMPOSITE if len(conditions) > 1 else None
        if failure_rate >= 0.3 and failure_rate >= base_failure * lift:
            matches = [view for view in group if _is_failure(view)]
            return [
                self._draft(
                    context,
                    "failure",
                    conditions,
                    group,
                    matches,
                    failure_rate,
                    base_failure,
                    rest,
                    pattern_type or PatternType.FAILURE,
                    _knowledge_type(attribute, KnowledgeType.FAILURE),
                    f"Experiences where {described} fail {_percent(failure_rate)} of the time, "
                    f"compared with {_percent(base_failure)} otherwise. This is an association, "
                    "not a proven cause.",
                    _is_failure,
                )
            ]
        success_rate = sum(map(_is_success, group)) / len(group)
        if success_rate >= 0.8 and failure_rate * lift <= base_failure:
            matches = [view for view in group if _is_success(view)]
            base_success = sum(map(_is_success, rest)) / len(rest)
            return [
                self._draft(
                    context,
                    "success",
                    conditions,
                    group,
                    matches,
                    success_rate,
                    base_success,
                    rest,
                    pattern_type or PatternType.SUCCESS,
                    _knowledge_type(attribute, KnowledgeType.SUCCESS),
                    f"Experiences where {described} succeed {_percent(success_rate)} of the time, "
                    f"compared with {_percent(base_success)} otherwise. This is an association, "
                    "not a proven cause.",
                    _is_success,
                )
            ]
        return []

    def _draft(
        self,
        context: DetectionContext,
        polarity: str,
        conditions: tuple[Condition, ...],
        group: Sequence[ExperienceView],
        matches: Sequence[ExperienceView],
        rate: float,
        baseline: float,
        rest: Sequence[ExperienceView],
        pattern_type: PatternType,
        knowledge_type: KnowledgeType,
        claim: str,
        flag: Callable[[ExperienceView], bool],
    ) -> PatternDraft:
        counter = [view for view in group if not flag(view)]
        subject = " and ".join(c.describe() for c in conditions)
        return PatternDraft(
            signature=(polarity, *(f"{c.attribute}={c.value!r}" for c in conditions)),
            type=pattern_type,
            subject=subject,
            claim=claim,
            explanation=(
                f"{len(matches)} of {len(group)} experiences where {subject} had outcome {polarity}; "
                f"the rate in other experiences was {_percent(baseline)}."
            ),
            representation={
                "relationship": "association",
                "polarity": polarity,
                "conditions": [c.model_dump(mode="json") for c in conditions],
                "rate": round(rate, 6),
                "baseline_rate": round(baseline, 6),
            },
            conditions=conditions,
            experience_ids=_refs(matches),
            counter_experience_ids=_refs(counter),
            comparison_experience_ids=_refs(rest),
            support=_support(
                matches,
                len(group),
                baseline,
                rate,
                len(rest),
                polarity=_POLARITY[polarity],
            ),
            stability=_stability(group, flag, context.drift_threshold),
            detection=Detection(
                detector=self.name,
                method="conditional_rate_comparison",
                parameters={"min_lift": context.config.min_lift, "polarity": polarity},
            ),
            knowledge_type=knowledge_type,
            risk=RiskLevel.MEDIUM if polarity == "failure" else RiskLevel.LOW,
            **_span(matches),
        )

    def _composites(
        self,
        context: DetectionContext,
        cases: Sequence[ExperienceView],
        values: dict[str, Counter[ContextValue]],
        singles: Sequence[PatternDraft],
    ) -> list[PatternDraft]:
        single_rates = {(d.signature[0], d.signature[1]): d.support.rate for d in singles}
        attributes = [a for a, counter in values.items() if len(counter) > 1][:12]
        drafts = []
        for first, second in combinations(attributes, 2):
            for first_value, second_value in {
                (view.experience.context[first], view.experience.context[second])
                for view in cases
                if first in view.experience.context and second in view.experience.context
            }:
                conditions = (
                    Condition(attribute=first, value=first_value),
                    Condition(attribute=second, value=second_value),
                )
                for draft in self._compare(context, cases, conditions):
                    polarity = draft.signature[0]
                    best_single = max(
                        single_rates.get((polarity, part), 0.0) for part in draft.signature[1:]
                    )
                    if draft.support.rate >= best_single + 0.2:
                        drafts.append(draft)
        return drafts

    def _correlations(
        self, context: DetectionContext, cases: Sequence[ExperienceView]
    ) -> list[PatternDraft]:
        numeric: dict[str, list[tuple[float, ExperienceView]]] = defaultdict(list)
        for view in cases:
            for attribute, value in view.experience.context.items():
                if isinstance(value, int | float) and not isinstance(value, bool):
                    numeric[attribute].append((float(value), view))
        drafts = []
        for attribute, points in sorted(numeric.items()):
            if len(points) < context.config.min_support * 2:
                continue
            xs = [x for x, _ in points]
            ys = [1.0 if _is_failure(view) else 0.0 for _, view in points]
            if len(set(xs)) < 3 or len(set(ys)) < 2:
                continue
            r = statistics.correlation(xs, ys)
            if abs(r) < 0.3:
                continue
            failing = [x for x, y in zip(xs, ys, strict=True) if y]
            passing = [x for x, y in zip(xs, ys, strict=True) if not y]
            threshold = round((statistics.fmean(failing) + statistics.fmean(passing)) / 2, 6)
            operator = ConditionOperator.GT if r > 0 else ConditionOperator.LTE
            condition = Condition(attribute=attribute, operator=operator, value=threshold)
            group = [view for x, view in points if (x > threshold) == (r > 0)]
            matches = [view for view in group if _is_failure(view)]
            if len(matches) < context.discovery_support:
                continue
            rest = [view for x, view in points if (x > threshold) != (r > 0)]
            baseline = sum(map(_is_failure, rest)) / len(rest) if rest else 0.0
            rate = len(matches) / len(group)
            direction = "rises" if r > 0 else "falls"
            drafts.append(
                PatternDraft(
                    signature=("correlation", attribute),
                    type=PatternType.CORRELATION,
                    subject=f"{attribute} and failure",
                    claim=(
                        f"The failure rate {direction} with {attribute} (correlation {r:.2f}); "
                        f"when {condition.describe()} it is {_percent(rate)}. This is a correlation, "
                        "not a proven cause."
                    ),
                    explanation=(
                        f"Point-biserial correlation of {r:.2f} between {attribute} and failure "
                        f"across {len(points)} experiences."
                    ),
                    representation={
                        "relationship": "correlation",
                        "attribute": attribute,
                        "coefficient": round(r, 6),
                        "threshold": threshold,
                    },
                    conditions=(condition,),
                    experience_ids=_refs(matches),
                    counter_experience_ids=_refs(view for view in group if not _is_failure(view)),
                    comparison_experience_ids=_refs(rest),
                    support=_support(
                        matches,
                        len(group),
                        baseline,
                        baseline_size=len(rest),
                        polarity=OutcomePolarity.HARMFUL,
                    ),
                    stability=_stability(group, _is_failure, context.drift_threshold),
                    detection=Detection(
                        detector=self.name,
                        method="point_biserial_correlation",
                        parameters={"min_abs_r": 0.3},
                    ),
                    knowledge_type=KnowledgeType.BEHAVIORAL,
                    risk=RiskLevel.MEDIUM,
                    **_span(matches),
                )
            )
        return drafts


class ProcedureDetector(PatternDetector):
    """Finds step sequences that reliably handle, or reliably fail to handle, a goal.

    A goal is the first of `GOAL_ATTRIBUTES` present in an experience's
    context, for example ``error_code`` for recoveries or ``task`` for
    deployments.
    """

    name = "procedure"

    @override
    def detect(self, context: DetectionContext) -> list[PatternDraft]:
        groups: dict[tuple[str, ContextValue], list[ExperienceView]] = defaultdict(list)
        for view in _decided(context.views):
            goal = next((a for a in GOAL_ATTRIBUTES if a in view.experience.context), None)
            if goal is not None and view.experience.steps:
                groups[(goal, view.experience.context[goal])].append(view)
        drafts = []
        for (goal, value), views in sorted(
            groups.items(), key=lambda item: (item[0][0], str(item[0][1]))
        ):
            by_steps: dict[tuple[str, ...], list[ExperienceView]] = defaultdict(list)
            for view in views:
                by_steps[view.experience.steps].append(view)
            for steps, attempts in sorted(by_steps.items()):
                if len(attempts) < context.discovery_support:
                    continue
                others = [view for view in views if view.experience.steps != steps]
                baseline = sum(map(_is_success, others)) / len(others) if others else None
                rate = sum(map(_is_success, attempts)) / len(attempts)
                if rate >= 0.6:
                    drafts.append(
                        self._draft(
                            context,
                            goal,
                            value,
                            steps,
                            attempts,
                            rate,
                            baseline,
                            others,
                            success=True,
                        )
                    )
                elif rate <= 0.3:
                    drafts.append(
                        self._draft(
                            context,
                            goal,
                            value,
                            steps,
                            attempts,
                            rate,
                            baseline,
                            others,
                            success=False,
                        )
                    )
        return drafts

    def _draft(
        self,
        context: DetectionContext,
        goal: str,
        value: ContextValue,
        steps: tuple[str, ...],
        attempts: Sequence[ExperienceView],
        rate: float,
        baseline: float | None,
        others: Sequence[ExperienceView],
        *,
        success: bool,
    ) -> PatternDraft:
        flag = _is_success if success else _is_failure
        matches = [view for view in attempts if flag(view)]
        recovery = sum(
            view.experience.type is ExperienceType.RECOVERY for view in attempts
        ) * 2 >= len(attempts)
        listed = "; ".join(f"{index}) {step}" for index, step in enumerate(steps, 1))
        goal_condition = Condition(attribute=goal, value=value)
        shared = [
            Condition(attribute=attribute, value=attempts[0].experience.context[attribute])
            for attribute in sorted(attempts[0].experience.context)
            if attribute != goal
            and all(
                view.experience.context.get(attribute) == attempts[0].experience.context[attribute]
                for view in attempts
            )
        ][:5]
        if success:
            claim = (
                f"To handle {goal} = {value}, perform: {listed}. This procedure succeeded in "
                f"{len(matches)} of {len(attempts)} recorded attempts ({_percent(rate)})."
            )
        else:
            claim = (
                f"The procedure {listed} for {goal} = {value} failed in {len(matches)} of "
                f"{len(attempts)} recorded attempts; avoid relying on it."
            )
        return PatternDraft(
            signature=("success" if success else "failure", goal, repr(value), *steps),
            type=(PatternType.RECOVERY if recovery else PatternType.SEQUENCE)
            if success
            else PatternType.FAILURE,
            subject=f"{goal} = {value}",
            claim=claim,
            explanation=(
                f"Grouped {len(attempts)} experiences handling {goal} = {value} with identical steps; "
                f"success rate {_percent(rate)}"
                + (
                    "."
                    if baseline is None
                    else f" versus {_percent(baseline)} for other step sequences."
                )
            ),
            representation={
                "goal_attribute": goal,
                "goal_value": value,
                "steps": list(steps),
                "success_rate": round(rate, 6),
                "outcome": "success" if success else "failure",
            },
            conditions=(goal_condition, *shared),
            experience_ids=_refs(matches),
            counter_experience_ids=_refs(view for view in attempts if not flag(view)),
            comparison_experience_ids=_refs(others),
            support=_support(
                matches,
                len(attempts),
                None if baseline is None else (baseline if success else 1 - baseline),
                baseline_size=len(others),
                polarity=OutcomePolarity.BENEFICIAL if success else OutcomePolarity.HARMFUL,
            ),
            stability=_stability(attempts, flag, context.drift_threshold),
            detection=Detection(
                detector=self.name,
                method="step_sequence_grouping",
                parameters={"goal_attribute": goal},
            ),
            knowledge_type=KnowledgeType.PROCEDURAL if success else KnowledgeType.FAILURE,
            risk=RiskLevel.MEDIUM,
            **_span(matches or attempts),
        )


def _metric_points(
    views: Iterable[ExperienceView],
) -> dict[str, list[tuple[float, ExperienceView]]]:
    points: dict[str, list[tuple[float, ExperienceView]]] = defaultdict(list)
    for view in views:
        if view.outcome is None:
            continue
        for metric in view.outcome.metrics:
            points[metric.name].append((metric.value, view))
    return dict(sorted(points.items()))


def _unit(view: ExperienceView, metric: str) -> str:
    assert view.outcome is not None
    unit = next(m.unit for m in view.outcome.metrics if m.name == metric)
    return f" {unit}" if unit else ""


class PerformanceDetector(PatternDetector):
    """Finds conditions under which a metric is consistently higher than elsewhere.

    Typical results are bottlenecks: a process step, supplier or tool whose
    duration or cost is a multiple of the rest.
    """

    name = "performance"

    @override
    def detect(self, context: DetectionContext) -> list[PatternDraft]:
        drafts = []
        for metric, points in _metric_points(context.views).items():
            if len(points) < context.discovery_support * 2:
                continue
            views = [view for _, view in points]
            for attribute, counter in _attribute_values(
                views, context.config.max_condition_values
            ).items():
                for value in sorted(counter, key=str):
                    group = [
                        (x, v) for x, v in points if v.experience.context.get(attribute) == value
                    ]
                    rest = [
                        (x, v) for x, v in points if v.experience.context.get(attribute) != value
                    ]
                    if (
                        len(group) < context.discovery_support
                        or len(rest) < context.discovery_support
                    ):
                        continue
                    rest_median = statistics.median(x for x, _ in rest)
                    group_median = statistics.median(x for x, _ in group)
                    if rest_median <= 0 or group_median < rest_median * context.config.min_lift:
                        continue
                    matches = [v for x, v in group if x > rest_median]
                    ratio = group_median / rest_median
                    unit = _unit(group[0][1], metric)
                    condition = Condition(attribute=attribute, value=value)
                    drafts.append(
                        PatternDraft(
                            signature=("performance", metric, f"{attribute}={value!r}"),
                            type=PatternType.PERFORMANCE,
                            subject=f"{metric} when {condition.describe()}",
                            claim=(
                                f"{metric} is typically {ratio:.1f} times higher when {condition.describe()} "
                                f"(median {group_median:g}{unit} versus {rest_median:g}{unit})."
                            ),
                            explanation=(
                                f"Compared medians of {metric} across {len(group)} experiences where "
                                f"{condition.describe()} and {len(rest)} other experiences."
                            ),
                            representation={
                                "metric": metric,
                                "group_median": group_median,
                                "baseline_median": rest_median,
                                "ratio": round(ratio, 6),
                            },
                            conditions=(condition,),
                            experience_ids=_refs(matches),
                            counter_experience_ids=_refs(v for x, v in group if x <= rest_median),
                            comparison_experience_ids=_refs(v for _, v in rest),
                            support=_support(matches, len(group), 0.5),
                            stability=_stability(
                                [v for _, v in group],
                                lambda view, metric=metric, median=rest_median: (
                                    any(
                                        m.name == metric and m.value > median
                                        for m in view.outcome.metrics
                                    )
                                    if view.outcome
                                    else False
                                ),
                                context.drift_threshold,
                            ),
                            detection=Detection(
                                detector=self.name,
                                method="median_ratio",
                                parameters={"metric": metric, "min_lift": context.config.min_lift},
                            ),
                            knowledge_type=KnowledgeType.BEHAVIORAL,
                            risk=RiskLevel.LOW,
                            **_span(matches or [v for _, v in group]),
                        )
                    )
        return drafts


class TrendDetector(PatternDetector):
    """Finds metrics that change steadily over time (least-squares slope)."""

    name = "trend"

    @override
    def detect(self, context: DetectionContext) -> list[PatternDraft]:
        drafts = []
        for metric, points in _metric_points(context.views).items():
            segments: list[tuple[tuple[Condition, ...], list[tuple[float, ExperienceView]]]] = [
                ((), points)
            ]
            views = [view for _, view in points]
            for attribute, counter in _attribute_values(
                views, context.config.max_condition_values
            ).items():
                segments.extend(
                    (
                        (Condition(attribute=attribute, value=value),),
                        [(x, v) for x, v in points if v.experience.context.get(attribute) == value],
                    )
                    for value in sorted(counter, key=str)
                    if len(counter) > 1
                )
            for conditions, segment in segments:
                draft = self._trend(context, metric, conditions, segment)
                if draft is not None:
                    drafts.append(draft)
        return drafts

    def _trend(
        self,
        context: DetectionContext,
        metric: str,
        conditions: tuple[Condition, ...],
        points: list[tuple[float, ExperienceView]],
    ) -> PatternDraft | None:
        if len(points) < context.config.trend_min_points:
            return None
        ordered = sorted(points, key=lambda point: point[1].experience.occurred_at)
        start = ordered[0][1].experience.occurred_at
        days = [
            (view.experience.occurred_at - start).total_seconds() / 86_400 for _, view in ordered
        ]
        values = [value for value, _ in ordered]
        mean = statistics.fmean(values)
        if len(set(days)) < 3 or mean == 0:
            return None
        fit = fit_trend(days, values)
        if fit is None or fit.direction is TrendDirection.FLAT or not fit.robust:
            return None
        slope, r_squared = fit.slope, fit.r_squared
        relative = slope / abs(mean)
        if abs(relative) < context.config.trend_min_relative_slope or r_squared < 0.5:
            return None
        direction = fit.direction.value
        where = "" if not conditions else f" when {conditions[0].describe()}"
        views = [view for _, view in ordered]
        unit = _unit(views[0], metric)
        return PatternDraft(
            signature=("trend", metric, *(f"{c.attribute}={c.value!r}" for c in conditions)),
            type=PatternType.TREND,
            subject=f"{metric}{where}",
            claim=(
                f"{metric}{where} has been {direction} by about {abs(relative):.1%} of its mean per day "
                f"({slope:+.4g}{unit} per day)."
            ),
            explanation=(
                f"Least-squares fit over {len(points)} measurements: slope {slope:+.4g}{unit} per day "
                f"(95% interval {fit.slope_low:+.4g} to {fit.slope_high:+.4g}), coefficient of "
                f"determination {r_squared:.2f}; the sign holds when any one measurement is left out."
            ),
            representation={
                "metric": metric,
                "slope_per_day": round(slope, 9),
                "relative_slope_per_day": round(relative, 9),
                "r_squared": round(r_squared, 6),
                "slope_standard_error": round(fit.slope_standard_error, 9),
                "direction": direction,
            },
            conditions=conditions,
            experience_ids=_refs(views),
            support=_support(views, len(views), trend=fit),
            stability=StabilityAssessment(early_rate=None, late_rate=None, drift=0.0, stable=True),
            detection=Detection(
                detector=self.name, method="least_squares_trend", parameters={"metric": metric}
            ),
            knowledge_type=KnowledgeType.BEHAVIORAL,
            risk=RiskLevel.LOW,
            volatility=Volatility.VOLATILE,
            **_span(views),
        )


class AnomalyDetector(PatternDetector):
    """Finds metric values far from the median (robust z-score over the MAD).

    Anomalies are informative but become synthesizable knowledge only when
    they involve a critical category, in which case one occurrence suffices.
    """

    name = "anomaly"

    @override
    def detect(self, context: DetectionContext) -> list[PatternDraft]:
        drafts = []
        critical = context.config.critical_categories
        for metric, points in _metric_points(context.views).items():
            if len(points) < 8:
                continue
            values = [value for value, _ in points]
            median = statistics.median(values)
            mad = statistics.median(abs(value - median) for value in values)
            if mad == 0:
                continue
            for direction, sign in (("high", 1), ("low", -1)):
                outliers = [
                    (value, view)
                    for value, view in points
                    if sign * 0.6745 * (value - median) / mad > context.config.anomaly_threshold
                ]
                if not outliers:
                    continue
                views = [view for _, view in outliers]
                outlier_ids = {view.experience.id for view in views}
                is_critical = any(view.experience.categories & critical for view in views)
                unit = _unit(views[0], metric)
                drafts.append(
                    PatternDraft(
                        signature=("anomaly", metric, direction),
                        type=PatternType.ANOMALY,
                        subject=f"{direction} {metric}",
                        claim=(
                            f"{len(outliers)} anomalously {direction} {metric} values were recorded "
                            f"(median {median:g}{unit}); investigate before relying on {metric}."
                        ),
                        explanation=(
                            f"Values with a robust z-score above {context.config.anomaly_threshold} "
                            f"relative to the median absolute deviation ({mad:g}{unit})."
                        ),
                        representation={
                            "metric": metric,
                            "median": median,
                            "mad": mad,
                            "direction": direction,
                            "values": [value for value, _ in outliers][:50],
                        },
                        experience_ids=_refs(views),
                        comparison_experience_ids=_refs(
                            view for _, view in points if view.experience.id not in outlier_ids
                        ),
                        support=_support(views, len(points)),
                        stability=StabilityAssessment(
                            early_rate=None, late_rate=None, drift=0.0, stable=True
                        ),
                        detection=Detection(
                            detector=self.name,
                            method="median_absolute_deviation",
                            parameters={"threshold": context.config.anomaly_threshold},
                        ),
                        knowledge_type=KnowledgeType.FAILURE if is_critical else None,
                        risk=RiskLevel.CRITICAL if is_critical else RiskLevel.MEDIUM,
                        critical=is_critical,
                        **_span(views),
                    )
                )
        return drafts


class CriticalEventDetector(PatternDetector):
    """Turns failures in critical categories into constraint patterns from a single occurrence."""

    name = "critical-event"

    @override
    def detect(self, context: DetectionContext) -> list[PatternDraft]:
        groups: dict[tuple[str, tuple[tuple[str, ContextValue], ...]], list[ExperienceView]] = (
            defaultdict(list)
        )
        for view in context.views:
            if not _is_failure(view):
                continue
            for category in sorted(view.experience.categories & context.config.critical_categories):
                if category == "failure":
                    continue
                groups[(category, tuple(sorted(view.experience.context.items())[:8]))].append(view)
        drafts = []
        for (category, items), views in sorted(groups.items(), key=lambda item: repr(item[0])):
            conditions = tuple(Condition(attribute=key, value=value) for key, value in items)
            where = " and ".join(c.describe() for c in conditions) or "the recorded conditions"
            latest = max(views, key=lambda view: view.experience.occurred_at)
            drafts.append(
                PatternDraft(
                    signature=("critical", category, *(f"{k}={v!r}" for k, v in items)),
                    type=PatternType.CONSTRAINT,
                    subject=f"{category} failure",
                    claim=(
                        f"A {category} failure occurred when {where}. Treat these conditions as a "
                        "constraint until reviewed."
                    ),
                    explanation=(
                        f"{len(views)} {category} failure(s); latest: {latest.experience.description[:300]}"
                    ),
                    representation={"category": category, "occurrences": len(views)},
                    conditions=conditions,
                    experience_ids=_refs(views),
                    support=_support(views, len(views), polarity=OutcomePolarity.HARMFUL),
                    stability=StabilityAssessment(
                        early_rate=None, late_rate=None, drift=0.0, stable=True
                    ),
                    detection=Detection(
                        detector=self.name,
                        method="critical_category_rule",
                        parameters={"category": category},
                    ),
                    knowledge_type=KnowledgeType.CONSTRAINT,
                    risk=RiskLevel.CRITICAL,
                    volatility=Volatility.STABLE,
                    critical=True,
                    **_span(views),
                )
            )
        return drafts


_WINDOWS = (
    ("night", range(6)),
    ("morning", range(6, 12)),
    ("afternoon", range(12, 18)),
    ("evening", range(18, 24)),
)


class TemporalDetector(PatternDetector):
    """Finds UTC time-of-day windows with unusually high failure rates."""

    name = "temporal"

    @override
    def detect(self, context: DetectionContext) -> list[PatternDraft]:
        cases = _decided(context.views)
        windows: dict[int, list[ExperienceView]] = defaultdict(list)
        for view in cases:
            windows[view.experience.occurred_at.astimezone(_UTC).hour // 6].append(view)
        failures = sum(map(_is_failure, cases))
        drafts = []
        for index, (label, hours) in enumerate(_WINDOWS):
            group = windows[index]
            baseline_size = len(cases) - len(group)
            if len(group) < context.discovery_support or baseline_size < context.discovery_support:
                continue
            matches = [view for view in group if _is_failure(view)]
            rate = len(matches) / len(group)
            baseline = (failures - len(matches)) / baseline_size
            if rate < 0.3 or rate < baseline * context.config.min_lift:
                continue
            condition = Condition(
                attribute="utc_hour", operator=ConditionOperator.IN, value=tuple(hours)
            )
            drafts.append(
                PatternDraft(
                    signature=("temporal", label),
                    type=PatternType.TEMPORAL,
                    subject=f"failures in the {label} (UTC {hours.start:02d}-{hours.stop - 1:02d})",
                    claim=(
                        f"Failures are more frequent in the {label} (UTC hours {hours.start:02d}-"
                        f"{hours.stop - 1:02d}): {_percent(rate)} versus {_percent(baseline)} at other times. "
                        "This is an association, not a proven cause."
                    ),
                    explanation=(
                        f"Compared failure rates of {len(group)} experiences in the window "
                        f"with {baseline_size} others."
                    ),
                    representation={
                        "window": label,
                        "hours": list(hours),
                        "rate": rate,
                        "baseline_rate": baseline,
                    },
                    conditions=(condition,),
                    experience_ids=_refs(matches),
                    counter_experience_ids=_refs(view for view in group if not _is_failure(view)),
                    comparison_experience_ids=_refs(
                        view for other, views in windows.items() if other != index for view in views
                    ),
                    support=_support(
                        matches,
                        len(group),
                        baseline,
                        baseline_size=baseline_size,
                        polarity=OutcomePolarity.HARMFUL,
                    ),
                    stability=_stability(group, _is_failure, context.drift_threshold),
                    detection=Detection(
                        detector=self.name, method="time_window_rate", parameters={"window": label}
                    ),
                    knowledge_type=KnowledgeType.BEHAVIORAL,
                    risk=RiskLevel.LOW,
                    **_span(matches),
                )
            )
        return drafts


class PreferenceDetector(PatternDetector):
    """Finds recurring stated preferences in feedback experiences.

    Reads the ``preference`` context attribute of experiences of type
    ``feedback`` or with category ``preference``.
    """

    name = "preference"

    @override
    def detect(self, context: DetectionContext) -> list[PatternDraft]:
        by_actor: dict[str | None, list[ExperienceView]] = defaultdict(list)
        for view in context.views:
            experience = view.experience
            if "preference" in experience.context and (
                experience.type is ExperienceType.FEEDBACK or "preference" in experience.categories
            ):
                by_actor[experience.actor_ref].append(view)
        drafts = []
        for actor, views in sorted(by_actor.items(), key=lambda item: item[0] or ""):
            counts = Counter(view.experience.context["preference"] for view in views)
            for value, count in sorted(counts.items(), key=lambda item: str(item[0])):
                if count < context.discovery_support:
                    continue
                matches = [view for view in views if view.experience.context["preference"] == value]
                who = f"Actor {actor} prefers" if actor else "Users in this scope prefer"
                conditions = () if actor is None else (Condition(attribute="actor", value=actor),)
                drafts.append(
                    PatternDraft(
                        signature=("preference", actor or "*", repr(value)),
                        type=PatternType.FREQUENCY,
                        subject=f"preference of {actor or 'users'}",
                        claim=(
                            f"{who} {_stated(value)} ({count} of {len(views)} preference statements)."
                        ),
                        explanation=f"Counted {len(views)} feedback experiences stating a preference.",
                        representation={"actor": actor, "preference": value, "count": count},
                        conditions=conditions,
                        experience_ids=_refs(matches),
                        counter_experience_ids=_refs(v for v in views if v not in matches),
                        support=_support(matches, len(views)),
                        stability=_stability(
                            views,
                            lambda view, value=value: (
                                view.experience.context["preference"] == value
                            ),
                            context.drift_threshold,
                        ),
                        detection=Detection(
                            detector=self.name, method="frequency_count", parameters={}
                        ),
                        knowledge_type=KnowledgeType.PREFERENCE,
                        risk=RiskLevel.LOW,
                        volatility=Volatility.MODERATE,
                        **_span(matches),
                    )
                )
        return drafts


DEFAULT_DETECTORS: tuple[PatternDetector, ...] = (
    OutcomeAssociationDetector(),
    ProcedureDetector(),
    PerformanceDetector(),
    TrendDetector(),
    AnomalyDetector(),
    CriticalEventDetector(),
    TemporalDetector(),
    PreferenceDetector(),
)
"""Detectors used when no custom detectors are configured."""
