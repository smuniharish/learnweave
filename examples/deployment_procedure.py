"""Deployment procedure: durable SQLite storage, idempotent runs and restarts.

Learning runs keyed by an idempotency key are executed once; repeating the
key returns the recorded run. Knowledge survives a process restart and is
re-indexed for retrieval from the authoritative store.

Illustrative only: the data is synthetic and the scenario demonstrates
LearnWeave's behaviour; it is not operational, medical, financial or
safety guidance.
"""

from __future__ import annotations

import asyncio
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from learnweave import Components, LearnWeave, LearnWeaveConfig, Scope
from learnweave.config import SkillsConfig, StorageConfig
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

SCOPE = Scope(tenant_id="acme", namespace="delivery")
START = datetime(2026, 2, 2, 9, 0, tzinfo=UTC)
NOW = START + timedelta(days=3)
CONTEXT = {"task": "deploy-api", "environment": "production"}
STEPS = (
    "run database migrations",
    "deploy to the canary pool",
    "watch error rates for 10 minutes",
    "roll out to all pools",
)


def deployment(index: int) -> ExperienceInput:
    return ExperienceInput(
        type=ExperienceType.EXECUTION,
        categories=frozenset({"deployment"}),
        description=f"Production deployment of the API (release {index})",
        occurred_at=START + timedelta(hours=4 * index),
        context=CONTEXT,
        provenance=Provenance(source_id=f"pipeline-{index % 3}", source_kind=SourceKind.AUTOMATION),
        external_id=f"release-{index}",
        steps=STEPS,
        outcome=OutcomeInput(
            status=OutcomeStatus.SUCCESS,
            evaluator="release-checks",
            provenance=Provenance(source_id="release-checks", source_kind=SourceKind.TOOL),
        ),
    )


async def main() -> None:
    with tempfile.TemporaryDirectory(prefix="learnweave-example-") as tmp:
        config = LearnWeaveConfig(
            storage=StorageConfig(path=Path(tmp) / "learnweave.db"),
            skills=SkillsConfig(enabled=False),
        )
        components = Components(clock=lambda: NOW)

        async with LearnWeave(config, components=components) as lw:
            await lw.experiences.ingest(
                IngestExperiencesRequest(
                    scope=SCOPE, experiences=tuple(deployment(i) for i in range(15))
                )
            )
            first = await lw.learning.run(
                RunLearningRequest(scope=SCOPE, idempotency_key="nightly-2026-02-05")
            )
            again = await lw.learning.run(
                RunLearningRequest(scope=SCOPE, idempotency_key="nightly-2026-02-05")
            )
            print(f"run {first.id}: {first.status.value}")
            print(f"same key returns the recorded run: {again == first}")

            (pending,) = await lw.governance.review_queue(ReviewQueueRequest(scope=SCOPE))
            await lw.governance.review(
                ReviewKnowledgeRequest(
                    scope=SCOPE,
                    artifact_id=pending.id,
                    expected_version=pending.version,
                    decision=ReviewDecision.APPROVE,
                    principal="release-manager",
                    reason="matches the release checklist",
                )
            )
            print(f"approved {pending.id}")

        print("-- process restarted --")
        async with LearnWeave(config, components=components) as lw:
            replay = await lw.learning.run(
                RunLearningRequest(scope=SCOPE, idempotency_key="nightly-2026-02-05")
            )
            print(f"after restart the key still returns run {replay.id}")
            found = await lw.knowledge.retrieve(
                RetrieveKnowledgeRequest(
                    scope=SCOPE, query="how to deploy the api to production", context=CONTEXT
                )
            )
            for item in found.items:
                print(f"retrieved {item.artifact.id} ({item.artifact.status.value})")
                print(f"  steps: {item.artifact.representation.get('steps')}")


if __name__ == "__main__":
    asyncio.run(main())
