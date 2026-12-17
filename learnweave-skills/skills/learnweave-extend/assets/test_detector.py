"""Template: tests for a custom pattern detector, through the public API.

Copy next to your detector, rename the import and adjust `ticket`. Uses only
``asyncio.run``, so it needs no async pytest plugin.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from detector_template import QueueResolutionDetector

from learnweave import Components, LearnWeave, LearnWeaveConfig, Scope
from learnweave.consumption import ExclusionReason, RetrieveKnowledgeRequest
from learnweave.core import Provenance, SourceKind
from learnweave.experiences import (
    ExperienceInput,
    ExperienceType,
    IngestExperiencesRequest,
    OutcomeInput,
    OutcomeStatus,
)
from learnweave.governance import ReviewDecision, ReviewKnowledgeRequest, ReviewQueueRequest
from learnweave.intelligence import ListPatternsRequest
from learnweave.orchestration import RunLearningRequest

START = datetime(2026, 1, 5, 8, 0, tzinfo=UTC)
NOW = START + timedelta(days=3)
SCOPE = Scope(tenant_id="tests", namespace="support")


def ticket(index: int, queue: str, *, resolved: bool) -> ExperienceInput:
    return ExperienceInput(
        type=ExperienceType.EXECUTION,
        description=f"Routed ticket {index} to {queue}",
        occurred_at=START + timedelta(hours=index),
        context={"queue": queue},
        provenance=Provenance(source_id=f"router-{index % 5}", source_kind=SourceKind.AGENT),
        external_id=f"ticket-{index}",
        outcome=OutcomeInput(
            status=OutcomeStatus.SUCCESS if resolved else OutcomeStatus.FAILURE,
            evaluator="helpdesk",
            provenance=Provenance(source_id="helpdesk", source_kind=SourceKind.TOOL),
        ),
    )


# Five independent routers; under the default governance policy fewer tickets or
# sources leave the knowledge ASSESSED (evidence below 0.5) instead of in review.
TICKETS = (
    *(ticket(i, "billing", resolved=i != 4) for i in range(20)),
    *(ticket(i, "general", resolved=i % 2 == 0) for i in range(20, 32)),
)


async def learn(tickets: tuple[ExperienceInput, ...] = TICKETS):
    lw = LearnWeave(
        LearnWeaveConfig(),
        components=Components(detectors=(QueueResolutionDetector(),), clock=lambda: NOW),
    )
    async with lw:
        await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=tickets))
        await lw.learning.run(RunLearningRequest(scope=SCOPE))
        patterns = await lw.patterns.list(ListPatternsRequest(scope=SCOPE))
        queue = await lw.governance.review_queue(ReviewQueueRequest(scope=SCOPE))
        return patterns, queue


def test_reports_only_queues_above_the_resolution_rate() -> None:
    patterns, review = asyncio.run(learn())
    assert len(review) == 1
    assert [p.subject for p in patterns] == ["tickets routed to billing"]
    assert patterns[0].support.matches == 19
    assert patterns[0].support.sample_size == 20


def test_claims_are_observations_not_causes() -> None:
    patterns, _ = asyncio.run(learn())
    assert "resolved in 19 of 20 runs" in patterns[0].claim
    assert not patterns[0].causal


def test_is_deterministic_for_the_same_history() -> None:
    first, _ = asyncio.run(learn())
    second, _ = asyncio.run(learn())
    assert [p.id for p in first] == [p.id for p in second]


def test_too_few_tickets_produce_no_pattern() -> None:
    patterns, _ = asyncio.run(learn(TICKETS[:1]))
    assert not patterns


def test_a_falling_rate_is_reported_as_drift() -> None:
    declining = tuple(ticket(i, "billing", resolved=i < 8) for i in range(10))
    patterns, _ = asyncio.run(learn(declining))
    assert patterns[0].stability.drift > 0
    assert not patterns[0].stability.stable


def test_knowledge_applies_only_in_its_queue() -> None:
    async def scenario() -> tuple[list[str], set[ExclusionReason]]:
        lw = LearnWeave(
            LearnWeaveConfig(),
            components=Components(detectors=(QueueResolutionDetector(),), clock=lambda: NOW),
        )
        async with lw:
            await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=TICKETS))
            await lw.learning.run(RunLearningRequest(scope=SCOPE))
            queue = await lw.governance.review_queue(ReviewQueueRequest(scope=SCOPE))
            for artifact in queue:
                await lw.governance.review(
                    ReviewKnowledgeRequest(
                        scope=SCOPE,
                        artifact_id=artifact.id,
                        expected_version=artifact.version,
                        decision=ReviewDecision.APPROVE,
                        principal="reviewer",
                        reason="checked the resolution counts",
                    )
                )
            billing = await lw.knowledge.retrieve(
                RetrieveKnowledgeRequest(scope=SCOPE, query="billing", context={"queue": "billing"})
            )
            general = await lw.knowledge.retrieve(
                RetrieveKnowledgeRequest(scope=SCOPE, query="billing", context={"queue": "general"})
            )
            return (
                [item.artifact.claim for item in billing.items],
                {exclusion.reason for exclusion in general.excluded},
            )

    found, excluded = asyncio.run(scenario())
    assert len(found) == 1
    assert ExclusionReason.NOT_APPLICABLE in excluded
