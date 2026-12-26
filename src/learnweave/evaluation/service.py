"""Learning Evaluation: operational effectiveness of knowledge and health of the learning system."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, Annotated

from pydantic import AwareDatetime, Field

from learnweave.core.models import Context, FrozenModel, Identifier, Request, Scope, new_id
from learnweave.core.runtime import Action
from learnweave.errors import NotFoundError
from learnweave.evidence.models import (
    EffectDirection,
    difference_confidence,
    effect_direction,
    wilson_interval,
)
from learnweave.intelligence.models import Pattern
from learnweave.knowledge.models import KnowledgeUsage, UsageOutcome
from learnweave.knowledge.types import KnowledgeStatus
from learnweave.repositories.base import Store
from learnweave.temporal.assessment import assess_freshness
from learnweave.temporal.service import ReassessmentTrigger

if TYPE_CHECKING:
    from learnweave.core.runtime import Runtime
    from learnweave.knowledge.ledger import KnowledgeLedger
    from learnweave.temporal.service import TemporalService


class RecordUsageRequest(Request):
    """Record that knowledge was, or deliberately was not, applied.

    Records with ``applied=False`` form the comparison baseline for
    effectiveness, so consumers should record both.

    Attributes:
        scope: Scope of the knowledge.
        artifact_id: Knowledge involved.
        artifact_version: Version consumed.
        consumer: Consuming agent, person or system.
        applied: Whether the knowledge was applied.
        outcome: Observed result.
        context: Context of use.
        occurred_at: When it happened; defaults to now.
    """

    scope: Scope
    artifact_id: Identifier
    artifact_version: Annotated[int, Field(ge=1)]
    consumer: Identifier
    applied: bool = True
    outcome: UsageOutcome
    context: Context = {}
    occurred_at: AwareDatetime | None = None


class UsageRecorded(FrozenModel):
    """Result of recording usage.

    Attributes:
        usage: Stored usage record.
        review_triggered: Whether poor results triggered a review.
    """

    usage: KnowledgeUsage
    review_triggered: bool


class EffectivenessRequest(Request):
    """Measure the operational effectiveness of one version of knowledge.

    Attributes:
        scope: Scope of the knowledge.
        artifact_id: Knowledge to measure.
        version: Version to measure, for historical reporting. Defaults to
            the current version; usage of other versions never counts.
    """

    scope: Scope
    artifact_id: Identifier
    version: Annotated[int, Field(ge=1)] | None = None


class Effectiveness(FrozenModel):
    """Operational effectiveness of knowledge, separate from evidence and confidence.

    Attributes:
        artifact_id: Knowledge measured.
        artifact_version: Version measured; only its usage counts.
        applied: Decided uses where the knowledge was applied.
        applied_success_rate: Success rate when applied.
        applied_success_interval: 95% Wilson interval of that rate.
        baseline: Decided cases where it was not applied.
        baseline_success_rate: Success rate when not applied.
        lift: Difference between the applied and baseline success rates.
        lift_confidence: One-sided confidence that applying the knowledge
            raises the success rate; below 0.5 when it lowers it.
        effect: Whether applying it credibly improves, worsens or does not
            change the success rate, or the uses are insufficient to tell.
        not_applicable: Uses where the consumer found it did not apply.
        sufficient: Whether enough applied uses exist to judge.
    """

    artifact_id: str
    artifact_version: int
    applied: int
    applied_success_rate: float | None
    applied_success_interval: tuple[float, float] | None
    baseline: int
    baseline_success_rate: float | None
    lift: float | None
    lift_confidence: float | None
    effect: EffectDirection | None
    not_applicable: int
    sufficient: bool


class EvaluateLearningRequest(Request):
    """Summarise the state and health of learning in a scope."""

    scope: Scope


class LearningEvaluation(FrozenModel):
    """Health of learning in a scope.

    Attributes:
        patterns_by_status: Pattern counts by status.
        knowledge_by_status: Knowledge counts by status.
        pending_review: Knowledge waiting for review.
        needs_temporal_attention: Usable knowledge that is due, stale or expired.
        contradicted: Non-terminal knowledge with contradictions.
        underperforming: Active knowledge whose success rate is below the
            configured usage threshold.
        mean_lift: Mean effectiveness lift of knowledge with sufficient usage.
        evaluated_at: When the evaluation was made.
    """

    patterns_by_status: dict[str, int]
    knowledge_by_status: dict[str, int]
    pending_review: int
    needs_temporal_attention: int
    contradicted: int
    underperforming: tuple[str, ...]
    mean_lift: float | None
    evaluated_at: AwareDatetime


class EvaluationService:
    """Learning Evaluation domain."""

    def __init__(
        self, runtime: Runtime, ledger: KnowledgeLedger, temporal: TemporalService
    ) -> None:
        self._runtime = runtime
        self._ledger = ledger
        self._temporal = temporal

    async def record_usage(self, request: RecordUsageRequest) -> UsageRecorded:
        """Record usage and trigger a review when applied knowledge fails too often.

        Raises:
            NotFoundError: The knowledge version does not exist.
        """
        runtime = self._runtime
        await runtime.authorize(
            request.principal, request.scope, Action.WRITE, "evaluation.record_usage"
        )
        artifact = await self._ledger.require(request.scope, request.artifact_id)
        if request.artifact_version > artifact.version:
            raise NotFoundError("knowledge version not found")
        usage = KnowledgeUsage(
            id=new_id("use"),
            scope=request.scope,
            artifact_id=request.artifact_id,
            artifact_version=request.artifact_version,
            consumer=request.consumer,
            applied=request.applied,
            outcome=request.outcome,
            context=request.context,
            occurred_at=request.occurred_at or runtime.clock(),
        )
        await runtime.store.commit([Store.insert(usage)])
        effectiveness, failure_rate = await self._measure(
            request.scope, request.artifact_id, artifact.version
        )
        config = runtime.config.temporal
        if (
            failure_rate is not None
            and artifact.status is KnowledgeStatus.ACTIVE
            and effectiveness.sufficient
            and failure_rate >= config.usage_failure_threshold
        ):
            await self._temporal.run(
                [artifact],
                ReassessmentTrigger.USAGE,
                f"applied knowledge failed in {failure_rate:.0%} of {effectiveness.applied} uses",
                actor=request.principal or request.consumer,
                require_review=True,
            )
            return UsageRecorded(usage=usage, review_triggered=True)
        return UsageRecorded(usage=usage, review_triggered=False)

    async def effectiveness(self, request: EffectivenessRequest) -> Effectiveness:
        """Return the effectiveness of the current, or the requested, version of knowledge.

        Raises:
            NotFoundError: The knowledge or the requested version does not exist.
        """
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "evaluation.effectiveness"
        )
        artifact = await self._ledger.require(request.scope, request.artifact_id)
        version = artifact.version if request.version is None else request.version
        if version > artifact.version:
            raise NotFoundError("knowledge version not found")
        measured, _ = await self._measure(request.scope, artifact.id, version)
        return measured

    async def evaluate(self, request: EvaluateLearningRequest) -> LearningEvaluation:
        """Summarise learning health in a scope."""
        runtime = self._runtime
        await runtime.authorize(
            request.principal, request.scope, Action.READ, "evaluation.evaluate"
        )
        now = runtime.clock()
        patterns = await runtime.store.find(Pattern, request.scope)
        artifacts = await self._ledger.find(request.scope)
        config = runtime.config.temporal
        attention = 0
        underperforming: list[str] = []
        lifts: list[float] = []
        for artifact in artifacts:
            if artifact.status in {KnowledgeStatus.ACTIVE, KnowledgeStatus.VALIDATED}:
                freshness = assess_freshness(config, artifact, at=now)
                attention += freshness.review_due or freshness.state.value != "fresh"
            if artifact.status is not KnowledgeStatus.ACTIVE:
                continue
            measured, failure_rate = await self._measure(
                request.scope, artifact.id, artifact.version
            )
            if measured.sufficient and failure_rate is not None:
                if failure_rate >= config.usage_failure_threshold:
                    underperforming.append(artifact.id)
                if measured.lift is not None:
                    lifts.append(measured.lift)
        return LearningEvaluation(
            patterns_by_status=dict(sorted(Counter(p.status.value for p in patterns).items())),
            knowledge_by_status=dict(sorted(Counter(a.status.value for a in artifacts).items())),
            pending_review=sum(a.status is KnowledgeStatus.PENDING_REVIEW for a in artifacts),
            needs_temporal_attention=attention,
            contradicted=sum(
                bool(a.contradicts or a.evidence.contradicting) and not a.status.is_terminal
                for a in artifacts
            ),
            underperforming=tuple(underperforming),
            mean_lift=round(sum(lifts) / len(lifts), 6) if lifts else None,
            evaluated_at=now,
        )

    async def _measure(
        self, scope: Scope, artifact_id: str, version: int
    ) -> tuple[Effectiveness, float | None]:
        """Return one version's effectiveness and its unrounded applied failure rate."""
        records = [
            record
            for record in await self._runtime.store.find(
                KnowledgeUsage, scope, field="artifact", value=artifact_id
            )
            if record.artifact_version == version
        ]
        decided = [
            record for record in records if record.outcome is not UsageOutcome.NOT_APPLICABLE
        ]
        applied = [record for record in decided if record.applied]
        baseline = [record for record in decided if not record.applied]
        applied_ok = sum(record.outcome is UsageOutcome.SUCCESS for record in applied)
        baseline_ok = sum(record.outcome is UsageOutcome.SUCCESS for record in baseline)
        rate = applied_ok / len(applied) if applied else None
        base_rate = baseline_ok / len(baseline) if baseline else None
        lift = None if rate is None or base_rate is None else round(rate - base_rate, 6)
        measured = Effectiveness(
            artifact_id=artifact_id,
            artifact_version=version,
            applied=len(applied),
            applied_success_rate=None if rate is None else round(rate, 6),
            applied_success_interval=(
                None if not applied else _rounded(wilson_interval(applied_ok, len(applied)))
            ),
            baseline=len(baseline),
            baseline_success_rate=None if base_rate is None else round(base_rate, 6),
            lift=lift,
            lift_confidence=(
                None
                if lift is None
                else round(
                    difference_confidence(applied_ok, len(applied), baseline_ok, len(baseline)), 6
                )
            ),
            effect=(
                None
                if lift is None
                else effect_direction(applied_ok, len(applied), baseline_ok, len(baseline))
            ),
            not_applicable=len(records) - len(decided),
            sufficient=len(applied) >= self._runtime.config.temporal.usage_min_samples,
        )
        return measured, None if not applied else (len(applied) - applied_ok) / len(applied)


def _rounded(interval: tuple[float, float]) -> tuple[float, float]:
    return round(interval[0], 6), round(interval[1], 6)


__all__ = [
    "Effectiveness",
    "EffectivenessRequest",
    "EvaluateLearningRequest",
    "EvaluationService",
    "LearningEvaluation",
    "RecordUsageRequest",
    "UsageRecorded",
]
