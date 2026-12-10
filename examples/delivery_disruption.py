"""Delivery disruption: route-rebalancing knowledge that ages and is reassessed.

A parcel carrier records how dispatchers handled disruptions: depot
congestion and severe weather. Rebalancing routes through an overflow depot
reliably recovers congested days, while simply holding vans at the depot
does not. The approved procedure is reviewed on a schedule: once its review
interval passes, consumers still receive it but with a freshness warning.
The scheduled reassessment finds the evidence has aged and sends it back to
a person, who can only re-approve it once a new dispatch audit is recorded.

Illustrative only: the data is synthetic and the scenario demonstrates
LearnWeave's behaviour; it is not operational, medical, financial or
safety guidance.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from learnweave import Components, GovernanceError, LearnWeave, LearnWeaveConfig, Scope
from learnweave.config import SkillsConfig
from learnweave.consumption import RetrieveKnowledgeRequest
from learnweave.core import Provenance, SourceKind
from learnweave.evidence import EvidenceInput, EvidenceType, RecordEvidenceRequest, Statistic
from learnweave.experiences import (
    ExperienceInput,
    ExperienceType,
    IngestExperiencesRequest,
    Metric,
    OutcomeInput,
    OutcomeStatus,
    VerificationStatus,
)
from learnweave.governance import ReviewDecision, ReviewKnowledgeRequest, ReviewQueueRequest
from learnweave.intelligence import ListPatternsRequest
from learnweave.knowledge import (
    GetKnowledgeRequest,
    KnowledgeArtifact,
    KnowledgeStatus,
    KnowledgeType,
)
from learnweave.orchestration import RunLearningRequest
from learnweave.temporal import (
    DueReviewsRequest,
    FreshnessRequest,
    ReassessKnowledgeRequest,
    ReassessmentTrigger,
)

SCOPE = Scope(tenant_id="acme-logistics", namespace="dispatch")
START = datetime(2026, 10, 5, 5, 0, tzinfo=UTC)
REBALANCE = (
    "divert inbound parcels to the overflow depot",
    "rebalance routes across neighbouring vans",
    "send customers an updated delivery window",
)
HOLD = ("hold vans at the depot until the backlog clears", "dispatch in arrival order")
CONGESTION = {"trigger": "depot-congestion", "region": "north"}
WEATHER = {"trigger": "severe-weather", "region": "north"}
QUERY = "how to recover deliveries when the depot is congested"


class Clock:
    """A clock the example moves forward."""

    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, days: int) -> None:
        self.now += timedelta(days=days)


def disruption(
    index: int, context: dict[str, str], steps: tuple[str, ...], on_time: float
) -> ExperienceInput:
    """One disrupted delivery day and how dispatch handled it."""
    return ExperienceInput(
        type=ExperienceType.RECOVERY,
        categories=frozenset({"disruption"}),
        description=f"Handled {context['trigger']} at the north depot (day {index})",
        occurred_at=START + timedelta(hours=9 * index),
        context=context,
        provenance=Provenance(
            source_id=f"dispatcher-{index // 3 % 4}", source_kind=SourceKind.HUMAN
        ),
        external_id=f"disruption-{context['trigger']}-{steps[0][:4]}-{index}",
        steps=steps,
        outcome=OutcomeInput(
            status=OutcomeStatus.SUCCESS if on_time >= 0.9 else OutcomeStatus.FAILURE,
            evaluator="route-planner",
            provenance=Provenance(source_id="route-planner", source_kind=SourceKind.APPLICATION),
            metrics=(Metric(name="on_time_rate", value=on_time),),
        ),
    )


def disruptions() -> tuple[ExperienceInput, ...]:
    rebalanced = (0.96, 0.93, 0.95, 0.91, 0.97, 0.94, 0.92, 0.95, 0.90, 0.96)
    held = (0.81, 0.86, 0.93, 0.84, 0.88, 0.83)
    weather = (0.85, 0.92, 0.84, 0.81, 0.95, 0.87)
    # Interleaved in time, so no outcome trend appears across the period.
    return (
        *(disruption(3 * i, CONGESTION, REBALANCE, r) for i, r in enumerate(rebalanced)),
        *(disruption(3 * i + 1, CONGESTION, HOLD, r) for i, r in enumerate(held)),
        *(disruption(3 * i + 2, WEATHER, HOLD, r) for i, r in enumerate(weather)),
    )


def approval(artifact: KnowledgeArtifact, reason: str) -> ReviewKnowledgeRequest:
    return ReviewKnowledgeRequest(
        scope=SCOPE,
        artifact_id=artifact.id,
        expected_version=artifact.version,
        decision=ReviewDecision.APPROVE,
        principal="regional-operations-manager",
        reason=reason,
    )


async def main() -> None:
    clock = Clock(START + timedelta(days=9))
    config = LearnWeaveConfig(skills=SkillsConfig(enabled=False))
    async with LearnWeave(config, components=Components(clock=clock)) as lw:
        await lw.experiences.ingest(
            IngestExperiencesRequest(scope=SCOPE, experiences=disruptions())
        )
        await lw.learning.run(RunLearningRequest(scope=SCOPE))
        patterns = await lw.patterns.list(ListPatternsRequest(scope=SCOPE))
        for pattern in patterns:
            print(f"pattern [{pattern.type.value}/{pattern.status.value}]: {pattern.claim}")
        assert any(p.representation.get("steps") == list(REBALANCE) for p in patterns)

        queue = await lw.governance.review_queue(ReviewQueueRequest(scope=SCOPE))
        pending = next(
            a
            for a in queue
            if a.knowledge_type is KnowledgeType.PROCEDURAL
            and a.representation.get("steps") == list(REBALANCE)
        )
        active = await lw.governance.review(
            approval(pending, "adopted as the congestion playbook for the north region")
        )
        assert active.status is KnowledgeStatus.ACTIVE
        assert active.temporal.review_after is not None
        print(f"approved; review due after {active.temporal.review_after:%Y-%m-%d}")

        fresh = await lw.knowledge.retrieve(
            RetrieveKnowledgeRequest(scope=SCOPE, query=QUERY, context=CONGESTION)
        )
        (item,) = (i for i in fresh.items if i.artifact.id == active.id)
        print(f"today: {item.freshness.state.value}, warnings: {list(item.warnings)}")
        assert not item.freshness.review_due

        clock.now = active.temporal.review_after + timedelta(days=5)
        due = await lw.temporal.due(DueReviewsRequest(scope=SCOPE))
        freshness = await lw.temporal.freshness(
            FreshnessRequest(scope=SCOPE, artifact_id=active.id)
        )
        aged = await lw.knowledge.retrieve(
            RetrieveKnowledgeRequest(scope=SCOPE, query=QUERY, context=CONGESTION)
        )
        (item,) = (i for i in aged.items if i.artifact.id == active.id)
        print(f"{clock.now:%Y-%m-%d}: {freshness.state.value}, review due={freshness.review_due}")
        print(f"  retrieved with warnings: {list(item.warnings)}")
        assert freshness.review_due
        assert any(review.artifact_id == active.id for review in due)
        assert item.warnings, "consumers are told the knowledge is overdue for review"

        result = await lw.temporal.reassess(
            ReassessKnowledgeRequest(
                scope=SCOPE,
                trigger=ReassessmentTrigger.TIME,
                reason="quarterly playbook review",
                artifact_ids=frozenset({active.id}),
            )
        )
        (review,) = result.reassessments
        print(f"scheduled reassessment: {review.decision.value}, now {review.to_status.value}")
        print(f"  reasons: {list(review.reasons)}")
        assert review.to_status is KnowledgeStatus.PENDING_REVIEW

        pending = await lw.knowledge.get(GetKnowledgeRequest(scope=SCOPE, artifact_id=active.id))
        try:
            await lw.governance.review(approval(pending, "nothing has changed"))
        except GovernanceError as error:
            print(f"re-approval without new evidence refused: {error}")
        else:
            raise AssertionError("aged evidence must not be re-approved as is")

        await lw.evidence.record(
            RecordEvidenceRequest(
                scope=SCOPE,
                evidence=(
                    EvidenceInput(
                        type=EvidenceType.MEASUREMENT,
                        subject_ids=(active.id,),
                        summary="November dispatch audit: rebalancing recovered 18 of 19 "
                        "congested days, holding vans recovered 2 of 9",
                        provenance=Provenance(
                            source_id="dispatch-audit", source_kind=SourceKind.HUMAN
                        ),
                        source_credibility=0.9,
                        verification=VerificationStatus.VERIFIED,
                        observed_at=clock.now,
                        statistic=Statistic(
                            sample_size=19, successes=18, baseline_size=9, baseline_successes=2
                        ),
                    ),
                ),
            )
        )
        pending = await lw.knowledge.get(GetKnowledgeRequest(scope=SCOPE, artifact_id=active.id))
        revalidated = await lw.governance.review(
            approval(pending, "the November audit confirms the playbook")
        )
        renewed = await lw.temporal.freshness(
            FreshnessRequest(scope=SCOPE, artifact_id=revalidated.id)
        )
        print(
            f"after a new audit and re-approval: {revalidated.status.value}, {renewed.state.value}"
        )
        assert revalidated.status is KnowledgeStatus.ACTIVE
        assert not renewed.review_due


if __name__ == "__main__":
    asyncio.run(main())
