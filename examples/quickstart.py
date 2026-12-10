"""Quickstart: experiences become governed, retrievable knowledge.

Skill management is disabled, so this runs without the ``skills`` extra.

Illustrative only: the data is synthetic and the scenario demonstrates
LearnWeave's behaviour; it is not operational, medical, financial or
safety guidance.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from learnweave import Components, LearnWeave, LearnWeaveConfig, Scope
from learnweave.config import SkillsConfig
from learnweave.consumption import RetrieveKnowledgeRequest
from learnweave.core import Provenance, SourceKind
from learnweave.experiences import (
    ExperienceInput,
    ExperienceType,
    IngestExperiencesRequest,
    OutcomeInput,
    OutcomeStatus,
)
from learnweave.governance import ReviewDecision, ReviewKnowledgeRequest, ReviewQueueRequest
from learnweave.orchestration import RunLearningRequest

SCOPE = Scope(tenant_id="acme", namespace="ops")
START = datetime(2026, 1, 5, 8, 0, tzinfo=UTC)
NOW = START + timedelta(days=2)
CONTEXT = {"error_code": 503, "service": "payments-api"}
STEPS = ("wait for 2 seconds", "retry with exponential backoff", "verify the health endpoint")


def attempt(index: int) -> ExperienceInput:
    """One agent recovering from an HTTP 503."""
    return ExperienceInput(
        type=ExperienceType.RECOVERY,
        categories=frozenset({"recovery"}),
        description=f"Recovered from HTTP 503 on the payments API (run {index})",
        occurred_at=START + timedelta(hours=index),
        context=CONTEXT,
        provenance=Provenance(source_id=f"agent-{index % 3}", source_kind=SourceKind.AGENT),
        external_id=f"run-{index}",
        steps=STEPS,
        outcome=OutcomeInput(
            status=OutcomeStatus.SUCCESS if index != 3 else OutcomeStatus.FAILURE,
            evaluator="http-monitor",
            provenance=Provenance(source_id="http-monitor", source_kind=SourceKind.TOOL),
        ),
    )


async def main() -> None:
    config = LearnWeaveConfig(skills=SkillsConfig(enabled=False))
    async with LearnWeave(config, components=Components(clock=lambda: NOW)) as lw:
        ingested = await lw.experiences.ingest(
            IngestExperiencesRequest(scope=SCOPE, experiences=tuple(attempt(i) for i in range(12)))
        )
        print(f"ingested {ingested.created} experiences")

        run = await lw.learning.run(RunLearningRequest(scope=SCOPE))
        print(f"learning run: {run.status.value}")

        queue = await lw.governance.review_queue(ReviewQueueRequest(scope=SCOPE))
        candidate = queue[0]
        print(f"awaiting review: {candidate.claim!r} ({candidate.status.value})")

        active = await lw.governance.review(
            ReviewKnowledgeRequest(
                scope=SCOPE,
                artifact_id=candidate.id,
                expected_version=candidate.version,
                decision=ReviewDecision.APPROVE,
                principal="sre-lead",
                reason="matches the runbook",
            )
        )
        print(f"after review: {active.status.value}, version {active.version}")

        found = await lw.knowledge.retrieve(
            RetrieveKnowledgeRequest(scope=SCOPE, query="recover from 503", context=CONTEXT)
        )
        for item in found.items:
            steps = item.artifact.representation.get("steps")
            print(f"retrieved: {item.artifact.claim!r} steps={steps}")


if __name__ == "__main__":
    asyncio.run(main())
