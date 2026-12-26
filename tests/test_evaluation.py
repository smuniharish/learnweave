"""Learning evaluation: usage, effectiveness and learning health."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from learnweave.errors import NotFoundError
from learnweave.evaluation import (
    EffectivenessRequest,
    EvaluateLearningRequest,
    RecordUsageRequest,
    UsageRecorded,
)
from learnweave.evidence import EffectDirection, RecordEvidenceRequest
from learnweave.evidence.models import difference_confidence, wilson_interval
from learnweave.governance import LifecycleAction
from learnweave.knowledge import KnowledgeStatus, UsageOutcome
from learnweave.repositories import InMemoryRepository
from learnweave.temporal import (
    ReassessKnowledgeRequest,
    ReassessmentDecision,
    ReassessmentHistoryRequest,
    ReassessmentTrigger,
)
from tests.support import SCOPE, active_procedure, current
from tests.test_governance import AUTO, change, propose, support

if TYPE_CHECKING:
    from learnweave import LearnWeave
    from learnweave.evaluation import Effectiveness
    from learnweave.knowledge import KnowledgeArtifact
    from tests.conftest import Factory
    from tests.support import Clock

OK, FAIL, NA = UsageOutcome.SUCCESS, UsageOutcome.FAILURE, UsageOutcome.NOT_APPLICABLE


@pytest.fixture
async def auto(make: Factory) -> LearnWeave:
    return await make(AUTO)


async def use(
    lw: LearnWeave,
    artifact: KnowledgeArtifact,
    *outcomes: UsageOutcome,
    applied: bool = True,
    **fields: Any,
) -> list[UsageRecorded]:
    return [
        await lw.evaluation.record_usage(
            RecordUsageRequest.model_validate(
                {
                    "scope": SCOPE,
                    "artifact_id": artifact.id,
                    "artifact_version": artifact.version,
                    "consumer": "agent-7",
                    "applied": applied,
                    "outcome": outcome,
                }
                | fields
            )
        )
        for outcome in outcomes
    ]


async def test_usage_of_an_unknown_version_is_rejected(auto: LearnWeave, clock: Clock) -> None:
    active = await propose(auto, clock())

    with pytest.raises(NotFoundError, match="version"):
        await use(auto, active.evolve(version=active.version + 1), OK)


async def test_usage_is_timestamped_when_it_happened(auto: LearnWeave, clock: Clock) -> None:
    active = await propose(auto, clock())
    earlier = clock.advance(days=-1)
    clock.advance(days=1)

    (given,) = await use(auto, active, OK, occurred_at=earlier, context={"region": "eu"})
    (default,) = await use(auto, active, OK)

    assert given.usage.occurred_at == earlier
    assert given.usage.context == {"region": "eu"}
    assert default.usage.occurred_at == clock()


async def test_effectiveness_compares_applied_uses_with_a_baseline(
    auto: LearnWeave, clock: Clock
) -> None:
    active = await propose(auto, clock())
    await use(auto, active, OK, OK, OK, OK, FAIL, NA)
    recorded = await use(auto, active, OK, OK, FAIL, FAIL, NA, applied=False)

    measured = await auto.evaluation.effectiveness(
        EffectivenessRequest(scope=SCOPE, artifact_id=active.id)
    )

    assert not any(r.review_triggered for r in recorded)
    assert (measured.applied, measured.baseline, measured.not_applicable) == (5, 4, 2)
    assert (measured.applied_success_rate, measured.baseline_success_rate) == (0.8, 0.5)
    assert measured.lift == pytest.approx(0.3)
    low, high = wilson_interval(4, 5)
    assert measured.applied_success_interval == (round(low, 6), round(high, 6))
    assert measured.lift_confidence == round(difference_confidence(4, 5, 2, 4), 6)
    assert measured.effect is EffectDirection.INSUFFICIENT_EVIDENCE, "9 uses cannot show a lift"
    assert measured.sufficient


async def test_effectiveness_without_usage_or_baseline_is_undetermined(
    auto: LearnWeave, clock: Clock
) -> None:
    active = await propose(auto, clock())
    unused = await auto.evaluation.effectiveness(
        EffectivenessRequest(scope=SCOPE, artifact_id=active.id)
    )
    await use(auto, active, OK, NA)
    applied_only = await auto.evaluation.effectiveness(
        EffectivenessRequest(scope=SCOPE, artifact_id=active.id)
    )

    assert unused.applied_success_rate is None
    assert unused.applied_success_interval is None
    assert unused.baseline_success_rate is None
    assert unused.lift is None
    assert unused.lift_confidence is None
    assert not unused.sufficient
    assert (applied_only.applied, applied_only.applied_success_rate) == (1, 1.0)
    assert applied_only.lift is None
    assert applied_only.lift_confidence is None
    assert applied_only.effect is unused.effect is None
    assert not applied_only.sufficient


async def test_frequently_failing_knowledge_is_sent_for_review(
    auto: LearnWeave, clock: Clock
) -> None:
    active = await propose(auto, clock())

    *before, failing = await use(auto, active, OK, OK, OK, FAIL, FAIL)
    withdrawn = await current(auto, active.id)
    (after,) = await use(auto, withdrawn, FAIL)

    assert not any(r.review_triggered for r in before)
    assert failing.review_triggered
    assert not after.review_triggered
    assert withdrawn.status is KnowledgeStatus.PENDING_REVIEW
    (record,) = await auto.temporal.history(
        ReassessmentHistoryRequest(scope=SCOPE, artifact_id=active.id)
    )
    assert (record.trigger, record.decision) == (
        ReassessmentTrigger.USAGE,
        ReassessmentDecision.REVIEW_REQUIRED,
    )
    assert record.reasons[0] == "applied knowledge failed in 40% of 5 uses"
    assert record.actor == "agent-7"


async def test_usage_review_triggers_exactly_at_the_failure_rate_threshold(
    make: Factory, clock: Clock
) -> None:
    lw = await make(AUTO.evolve(temporal=AUTO.temporal.evolve(usage_failure_threshold=0.2)))
    active = await propose(lw, clock())

    *successful, failure = await use(lw, active, OK, OK, OK, OK, FAIL)

    assert not any(record.review_triggered for record in successful)
    assert failure.review_triggered
    assert (await current(lw, active.id)).status is KnowledgeStatus.PENDING_REVIEW


async def test_usage_review_is_attributed_to_the_principal(auto: LearnWeave, clock: Clock) -> None:
    active = await propose(auto, clock())

    results = await use(auto, active, FAIL, FAIL, FAIL, FAIL, FAIL, principal="ops-bot")

    assert [r.review_triggered for r in results] == [False] * 4 + [True]
    (record,) = await auto.temporal.history(
        ReassessmentHistoryRequest(scope=SCOPE, artifact_id=active.id)
    )
    assert record.actor == "ops-bot"
    assert record.reasons[0] == "applied knowledge failed in 100% of 5 uses"


async def test_only_failures_of_the_current_version_trigger_review(
    auto: LearnWeave, clock: Clock
) -> None:
    active = await propose(auto, clock())
    clock.advance(days=1)
    await auto.evidence.record(
        RecordEvidenceRequest(
            scope=SCOPE, evidence=(support(clock(), subject=active.id, summary="rerun"),)
        )
    )
    confirmed = await current(auto, active.id)
    assert confirmed.version > active.version

    results = await use(auto, active, FAIL, FAIL, FAIL, FAIL, FAIL)

    assert not any(r.review_triggered for r in results)
    assert (await current(auto, active.id)).status is KnowledgeStatus.ACTIVE


async def test_evaluation_summarises_learning_health(auto: LearnWeave, clock: Clock) -> None:
    now = clock()
    # Failed only in an earlier version: the current version has no usage yet.
    stale = await propose(auto, now, claim="Restart the pod")
    effective = await propose(auto, now, claim="Drain the node first")
    no_baseline = await propose(auto, now, claim="Scale out")
    in_review = await propose(auto, now, claim="Purge the CDN")
    suspended = await propose(auto, now, claim="Rotate certificates")
    clock.advance(days=1)
    await auto.evidence.record(
        RecordEvidenceRequest(
            scope=SCOPE,
            evidence=(support(clock(), subject=stale.id, summary="rerun"),),
        )
    )
    await auto.temporal.reassess(
        ReassessKnowledgeRequest(
            scope=SCOPE,
            trigger=ReassessmentTrigger.HUMAN,
            reason="disputed",
            artifact_ids=frozenset({in_review.id}),
            require_review=True,
        )
    )
    await auto.governance.change(change(suspended, LifecycleAction.SUSPEND))
    await use(auto, stale, FAIL, FAIL, FAIL, OK, OK)
    await use(auto, effective, OK, OK, OK, OK, OK)
    await use(auto, effective, OK, FAIL, applied=False)
    await use(auto, no_baseline, OK, OK, OK, OK, OK)
    await use(auto, in_review.evolve(version=1), FAIL, FAIL, FAIL, FAIL, FAIL)
    clock.advance(days=29.5)

    evaluation = await auto.evaluation.evaluate(EvaluateLearningRequest(scope=SCOPE))

    assert evaluation.knowledge_by_status == {"active": 3, "pending_review": 1, "suspended": 1}
    assert evaluation.pending_review == 1
    assert evaluation.needs_temporal_attention == 2
    assert evaluation.underperforming == ()
    assert evaluation.mean_lift == 0.5
    assert evaluation.contradicted == 0
    assert evaluation.patterns_by_status == {}
    assert evaluation.evaluated_at == clock()


async def test_evaluation_of_learned_knowledge_without_usage(lw: LearnWeave, clock: Clock) -> None:
    await active_procedure(lw, clock)

    evaluation = await lw.evaluation.evaluate(EvaluateLearningRequest(scope=SCOPE))

    assert evaluation.knowledge_by_status["active"] == 1
    assert sum(evaluation.patterns_by_status.values()) >= 2
    assert evaluation.needs_temporal_attention == 0
    assert evaluation.underperforming == ()
    assert evaluation.mean_lift is None


async def revised(lw: LearnWeave, clock: Clock, artifact: KnowledgeArtifact) -> KnowledgeArtifact:
    """Confirm ``artifact`` with new evidence, which makes a new version current."""
    clock.advance(days=1)
    await lw.evidence.record(
        RecordEvidenceRequest(
            scope=SCOPE, evidence=(support(clock(), subject=artifact.id, summary="rerun"),)
        )
    )
    later = await current(lw, artifact.id)
    assert later.version > artifact.version
    return later


async def measure(lw: LearnWeave, artifact_id: str, version: int | None = None) -> Effectiveness:
    return await lw.evaluation.effectiveness(
        EffectivenessRequest(scope=SCOPE, artifact_id=artifact_id, version=version)
    )


@pytest.mark.parametrize(("earlier", "later"), [(OK, FAIL), (FAIL, OK)])
async def test_effectiveness_counts_only_the_measured_version(
    auto: LearnWeave, clock: Clock, earlier: UsageOutcome, later: UsageOutcome
) -> None:
    first = await propose(auto, clock())
    await use(auto, first, earlier, earlier, earlier, earlier)
    second = await revised(auto, clock, first)
    await use(auto, second, later, later, later, NA)

    now = await measure(auto, first.id)
    then = await measure(auto, first.id, version=first.version)

    assert (now.artifact_version, now.applied, now.not_applicable) == (second.version, 3, 1)
    assert now.applied_success_rate == (1.0 if later is OK else 0.0)
    assert (then.artifact_version, then.applied, then.not_applicable) == (first.version, 4, 0)
    assert then.applied_success_rate == (1.0 if earlier is OK else 0.0)
    assert await measure(auto, first.id, version=second.version) == now


async def test_a_new_version_starts_without_usage(auto: LearnWeave, clock: Clock) -> None:
    first = await propose(auto, clock())
    await use(auto, first, OK, OK, OK, OK, OK)
    second = await revised(auto, clock, first)

    unused = await measure(auto, first.id)

    assert (unused.artifact_version, unused.applied, unused.baseline) == (second.version, 0, 0)
    assert unused.applied_success_rate is None
    assert not unused.sufficient
    assert (await measure(auto, first.id, version=first.version)).applied == 5
    with pytest.raises(NotFoundError, match="version"):
        await measure(auto, first.id, version=second.version + 1)


async def test_underperformance_is_judged_on_each_current_version(
    make: Factory, clock: Clock
) -> None:
    repository = InMemoryRepository()
    auto = await make(AUTO, repository=repository)
    # Records usage without triggering reviews, as a deployment with a higher bar would.
    lenient = await make(
        AUTO.model_copy(
            update={"temporal": AUTO.temporal.model_copy(update={"usage_min_samples": 50})}
        ),
        repository=repository,
    )
    recovered = await propose(auto, clock(), claim="Restart the pod")
    regressed = await propose(auto, clock(), claim="Drain the node first")
    failing = await propose(auto, clock(), claim="Scale out")
    await use(lenient, recovered, FAIL, FAIL, FAIL, FAIL, FAIL)
    await use(lenient, regressed, OK, OK, OK, OK, OK)
    recovered, regressed = (
        await revised(auto, clock, recovered),
        await revised(auto, clock, regressed),
    )
    await use(lenient, recovered, OK, OK, OK, OK, OK)
    await use(lenient, regressed, FAIL, FAIL, FAIL, OK, OK)
    await use(lenient, failing, FAIL, FAIL, OK, OK, OK)

    evaluation = await auto.evaluation.evaluate(EvaluateLearningRequest(scope=SCOPE))

    assert set(evaluation.underperforming) == {regressed.id, failing.id}
    reviewed = await use(auto, await current(auto, recovered.id), OK)
    assert not reviewed[0].review_triggered
    (triggered,) = await use(auto, await current(auto, regressed.id), FAIL)
    assert triggered.review_triggered
    assert (await current(auto, regressed.id)).status is KnowledgeStatus.PENDING_REVIEW
