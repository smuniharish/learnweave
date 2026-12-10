"""Process bottleneck: temporal intelligence for learned knowledge.

Manufacturing execution data shows one process step is a bottleneck. Over
time the knowledge becomes due for review and then stale. Stale does not
mean false: it stays usable with warnings, consumers that need fresh
knowledge can exclude it, and new confirming evidence makes it fresh again.

Illustrative only: the data is synthetic and the scenario demonstrates
LearnWeave's behaviour; it is not operational, medical, financial or
safety guidance.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from learnweave import Components, LearnWeave, LearnWeaveConfig, Scope
from learnweave.config import SkillsConfig
from learnweave.consumption import ConsumerPolicy, RetrieveKnowledgeRequest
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
from learnweave.knowledge import KnowledgeType
from learnweave.orchestration import RunLearningRequest
from learnweave.temporal import (
    DueReviewsRequest,
    FreshnessRequest,
    ReassessKnowledgeRequest,
    ReassessmentTrigger,
)

SCOPE = Scope(tenant_id="acme", namespace="assembly")
START = datetime(2026, 3, 2, 6, 0, tzinfo=UTC)
STEP_MINUTES = {"kitting": (11, 12, 10), "welding": (14, 13, 15), "inspection": (41, 44, 39)}
QUERY = "which assembly step is the bottleneck"
CONTEXT = {"step": "inspection"}


class Clock:
    """A clock the example moves forward."""

    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, days: int) -> None:
        self.now += timedelta(days=days)


def step_run(step: str, index: int) -> ExperienceInput:
    minutes = STEP_MINUTES[step][index % 3]
    return ExperienceInput(
        type=ExperienceType.EXECUTION,
        categories=frozenset({"assembly"}),
        description=f"Completed the {step} step for unit {index}",
        occurred_at=START + timedelta(hours=index),
        context={"step": step},
        provenance=Provenance(
            source_id=f"mes-station-{index % 4}", source_kind=SourceKind.EQUIPMENT
        ),
        external_id=f"unit-{index}-{step}",
        outcome=OutcomeInput(
            status=OutcomeStatus.SUCCESS,
            evaluator="mes",
            provenance=Provenance(source_id="mes", source_kind=SourceKind.EXTERNAL_SYSTEM),
            metrics=(Metric(name="duration_minutes", value=minutes, unit="min"),),
        ),
    )


def step_runs() -> tuple[ExperienceInput, ...]:
    return tuple(step_run(step, index) for step in STEP_MINUTES for index in range(30))


async def report(lw: LearnWeave, clock: Clock, artifact_id: str, label: str) -> None:
    freshness = await lw.temporal.freshness(FreshnessRequest(scope=SCOPE, artifact_id=artifact_id))
    due = await lw.temporal.due(DueReviewsRequest(scope=SCOPE))
    found = await lw.knowledge.retrieve(
        RetrieveKnowledgeRequest(scope=SCOPE, query=QUERY, context=CONTEXT)
    )
    strict = await lw.knowledge.retrieve(
        RetrieveKnowledgeRequest(
            scope=SCOPE, query=QUERY, context=CONTEXT, policy=ConsumerPolicy(require_fresh=True)
        )
    )
    print(
        f"{label} ({clock.now:%Y-%m-%d}): {freshness.state.value}, "
        f"weight {freshness.decay_weight:.2f}, usable={freshness.usable}, due reviews={len(due)}"
    )
    warnings = [w for item in found.items for w in item.warnings]
    print(
        f"  retrieved {len(found.items)} (warnings: {warnings}); require_fresh: {len(strict.items)}"
    )


async def main() -> None:
    clock = Clock(START + timedelta(days=2))
    config = LearnWeaveConfig(skills=SkillsConfig(enabled=False))
    async with LearnWeave(config, components=Components(clock=clock)) as lw:
        await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=step_runs()))
        await lw.learning.run(RunLearningRequest(scope=SCOPE))
        queue = await lw.governance.review_queue(ReviewQueueRequest(scope=SCOPE))
        pending = next(a for a in queue if a.knowledge_type is KnowledgeType.BEHAVIORAL)
        print(f"learned: {pending.claim}")
        active = await lw.governance.review(
            ReviewKnowledgeRequest(
                scope=SCOPE,
                artifact_id=pending.id,
                expected_version=pending.version,
                decision=ReviewDecision.APPROVE,
                principal="process-engineer",
                reason="confirmed on the shop floor",
            )
        )
        await report(lw, clock, active.id, "just approved")

        clock.advance(days=40)
        await report(lw, clock, active.id, "40 days later")
        result = await lw.temporal.reassess(
            ReassessKnowledgeRequest(
                scope=SCOPE,
                trigger=ReassessmentTrigger.TIME,
                reason="scheduled review",
                artifact_ids=frozenset({active.id}),
            )
        )
        (time_review,) = result.reassessments
        print(
            f"  time reassessment: {time_review.decision.value}, "
            f"still {time_review.to_status.value} ({time_review.reasons[-1]})"
        )

        clock.advance(days=120)
        await report(lw, clock, active.id, "160 days later")

        await lw.evidence.record(
            RecordEvidenceRequest(
                scope=SCOPE,
                evidence=(
                    EvidenceInput(
                        type=EvidenceType.MEASUREMENT,
                        subject_ids=(active.id,),
                        summary="Time study: inspection still takes 3x longer than other steps",
                        provenance=Provenance(source_id="time-study", source_kind=SourceKind.HUMAN),
                        source_credibility=0.9,
                        verification=VerificationStatus.VERIFIED,
                        observed_at=clock.now,
                        statistic=Statistic(sample_size=30, successes=29),
                    ),
                ),
            )
        )
        await report(lw, clock, active.id, "after a new time study")


if __name__ == "__main__":
    asyncio.run(main())
