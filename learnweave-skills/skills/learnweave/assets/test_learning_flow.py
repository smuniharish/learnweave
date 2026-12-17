"""Template: an offline test of your LearnWeave integration.

Copy into your tests, then replace `attempt` with how your application records
an experience. Runs in memory with a fixed clock and no model endpoint, and
uses only ``asyncio.run``, so it needs no async pytest plugin.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from learnweave import Components, LearnWeave, LearnWeaveConfig, Scope
from learnweave.consumption import ExclusionReason, RetrieveKnowledgeRequest
from learnweave.core import Provenance, SourceKind
from learnweave.experiences import (
    DeleteExperiencesRequest,
    DeletionReason,
    ExperienceInput,
    ExperienceType,
    ExternalReference,
    IngestExperiencesRequest,
    OutcomeInput,
    OutcomeStatus,
)
from learnweave.governance import ReviewDecision, ReviewKnowledgeRequest, ReviewQueueRequest
from learnweave.knowledge import KnowledgeStatus
from learnweave.orchestration import RunLearningRequest

START = datetime(2026, 1, 5, 8, 0, tzinfo=UTC)
NOW = START + timedelta(days=2)
SCOPE = Scope(tenant_id="tests", namespace="ops")
CONTEXT = {"error_code": 503, "service": "payments-api"}


def attempt(index: int, *, succeeded: bool = True) -> ExperienceInput:
    return ExperienceInput(
        type=ExperienceType.RECOVERY,
        description=f"Recovered from HTTP 503 (attempt {index})",
        occurred_at=START + timedelta(hours=index),
        context=CONTEXT,
        provenance=Provenance(source_id=f"agent-{index % 3}", source_kind=SourceKind.AGENT),
        external_id=f"attempt-{index}",
        steps=("wait for 2 seconds", "retry with exponential backoff", "verify the health check"),
        outcome=OutcomeInput(
            status=OutcomeStatus.SUCCESS if succeeded else OutcomeStatus.FAILURE,
            evaluator="http-monitor",
            provenance=Provenance(source_id="http-monitor", source_kind=SourceKind.TOOL),
        ),
    )


def learnweave() -> LearnWeave:
    return LearnWeave(LearnWeaveConfig(), components=Components(clock=lambda: NOW))


async def learn_and_approve(lw: LearnWeave, count: int = 12) -> str:
    runs = tuple(attempt(i, succeeded=i != 3) for i in range(count))
    await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=runs))
    await lw.learning.run(RunLearningRequest(scope=SCOPE))
    queue = await lw.governance.review_queue(ReviewQueueRequest(scope=SCOPE))
    assert len(queue) == 1, "nothing reached review: see references/governance.md"
    approved = await lw.governance.review(
        ReviewKnowledgeRequest(
            scope=SCOPE,
            artifact_id=queue[0].id,
            expected_version=queue[0].version,
            decision=ReviewDecision.APPROVE,
            principal="reviewer",
            reason="matches the runbook",
        )
    )
    assert approved.status is KnowledgeStatus.ACTIVE
    return approved.id


def test_learns_reviewed_knowledge_and_retrieves_it_in_context() -> None:
    async def scenario() -> None:
        async with learnweave() as lw:
            artifact_id = await learn_and_approve(lw)
            found = await lw.knowledge.retrieve(
                RetrieveKnowledgeRequest(scope=SCOPE, query="recover from 503", context=CONTEXT)
            )
            assert [item.artifact.id for item in found.items] == [artifact_id]

    asyncio.run(scenario())


def test_missing_context_excludes_knowledge_with_a_warning() -> None:
    async def scenario() -> None:
        async with learnweave() as lw:
            await learn_and_approve(lw)
            found = await lw.knowledge.retrieve(
                RetrieveKnowledgeRequest(scope=SCOPE, query="recover from 503")
            )
            assert not found.items
            assert {e.reason for e in found.excluded} == {ExclusionReason.UNKNOWN_APPLICABILITY}
            assert found.warnings

    asyncio.run(scenario())


def test_unreviewed_knowledge_is_never_retrieved() -> None:
    async def scenario() -> None:
        async with learnweave() as lw:
            runs = tuple(attempt(i) for i in range(12))
            await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=runs))
            await lw.learning.run(RunLearningRequest(scope=SCOPE))
            found = await lw.knowledge.retrieve(
                RetrieveKnowledgeRequest(scope=SCOPE, query="recover from 503", context=CONTEXT)
            )
            assert not found.items

    asyncio.run(scenario())


def test_deleting_by_external_reference_reassesses_dependent_patterns() -> None:
    async def scenario() -> None:
        async with learnweave() as lw:
            await learn_and_approve(lw)
            impact = await lw.experiences.delete(
                DeleteExperiencesRequest(
                    scope=SCOPE,
                    external_refs=frozenset(
                        {ExternalReference(source_id="agent-0", external_id="attempt-0")}
                    ),
                    reason=DeletionReason.DATA_SUBJECT_REQUEST,
                )
            )
            assert len(impact.deleted) == 1
            assert impact.affected_patterns

    asyncio.run(scenario())
