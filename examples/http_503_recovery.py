"""HTTP 503 recovery: from agent experiences to governed, then revoked, knowledge.

Illustrative only: the data is synthetic and the scenario demonstrates
LearnWeave's behaviour; it is not operational, medical, financial or
safety guidance.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from learnweave import Components, LearnWeave, Scope
from learnweave.consumption import RetrieveKnowledgeRequest
from learnweave.core import Provenance, SourceKind
from learnweave.evidence import EvidenceInput, EvidenceType, RecordEvidenceRequest, Statistic
from learnweave.experiences import (
    ExperienceInput,
    ExperienceType,
    IngestExperiencesRequest,
    OutcomeInput,
    OutcomeStatus,
    VerificationStatus,
)
from learnweave.governance import (
    ChangeLifecycleRequest,
    LifecycleAction,
    ReviewDecision,
    ReviewKnowledgeRequest,
    ReviewQueueRequest,
)
from learnweave.knowledge import GetKnowledgeRequest, KnowledgeType
from learnweave.orchestration import RunLearningRequest

SCOPE = Scope(tenant_id="acme", namespace="ops")
START = datetime(2026, 1, 5, 8, 0, tzinfo=UTC)
NOW = START + timedelta(days=2)
CONTEXT = {"error_code": 503, "service": "payments-api"}
GOOD_STEPS = (
    "wait for 2 seconds",
    "retry the request with exponential backoff",
    "verify the health endpoint",
)
BAD_STEPS = ("restart the client", "retry immediately")


def attempt(index: int, steps: tuple[str, ...], *, ok: bool) -> ExperienceInput:
    return ExperienceInput(
        type=ExperienceType.RECOVERY,
        categories=frozenset({"recovery"}),
        description=f"Recovered from HTTP 503 on the payments API (run {index})",
        occurred_at=START + timedelta(hours=index % 40),
        context=CONTEXT,
        provenance=Provenance(source_id=f"agent-{index % 3}", source_kind=SourceKind.AGENT),
        external_id=f"run-{index}",
        steps=steps,
        outcome=OutcomeInput(
            status=OutcomeStatus.SUCCESS if ok else OutcomeStatus.FAILURE,
            evaluator="http-monitor",
            provenance=Provenance(source_id="http-monitor", source_kind=SourceKind.TOOL),
        ),
    )


def experiences() -> tuple[ExperienceInput, ...]:
    """A reliable procedure (13/14) and an unreliable alternative (1/8)."""
    good = [attempt(i, GOOD_STEPS, ok=i != 3) for i in range(14)]
    bad = [attempt(100 + i, BAD_STEPS, ok=i == 0) for i in range(8)]
    return (*good, *bad)


def chaos_test(artifact_id: str) -> RecordEvidenceRequest:
    """Independent, verified and reproducible confirmation of the procedure."""
    return RecordEvidenceRequest(
        scope=SCOPE,
        evidence=(
            EvidenceInput(
                type=EvidenceType.EXPERIMENT,
                subject_ids=(artifact_id,),
                summary="Chaos test: 39 of 40 injected 503s recovered with the procedure",
                provenance=Provenance(source_id="chaos-suite", source_kind=SourceKind.AUTOMATION),
                source_credibility=0.9,
                verification=VerificationStatus.VERIFIED,
                observed_at=NOW,
                reproducible=True,
                statistic=Statistic(sample_size=40, successes=39),
            ),
        ),
    )


async def main() -> None:
    async with LearnWeave(components=Components(clock=lambda: NOW)) as lw:
        await lw.experiences.ingest(
            IngestExperiencesRequest(scope=SCOPE, experiences=experiences())
        )
        await lw.learning.run(RunLearningRequest(scope=SCOPE))
        queue = await lw.governance.review_queue(ReviewQueueRequest(scope=SCOPE))
        pending = next(a for a in queue if a.knowledge_type is KnowledgeType.PROCEDURAL)
        print(f"learned: {pending.claim}")

        active = await lw.governance.review(
            ReviewKnowledgeRequest(
                scope=SCOPE,
                artifact_id=pending.id,
                expected_version=pending.version,
                decision=ReviewDecision.APPROVE,
                principal="sre-lead",
                reason="matches the runbook",
            )
        )
        await lw.evidence.record(chaos_test(active.id))
        active = await lw.knowledge.get(GetKnowledgeRequest(scope=SCOPE, artifact_id=active.id))
        print(f"status={active.status.value} evidence strength={active.evidence.strength:.2f}")

        found = await lw.knowledge.retrieve(
            RetrieveKnowledgeRequest(scope=SCOPE, query="recover from 503", context=CONTEXT)
        )
        print(f"retrieved {len(found.items)} item(s) for 'recover from 503'")

        await lw.governance.change(
            ChangeLifecycleRequest(
                scope=SCOPE,
                artifact_id=active.id,
                action=LifecycleAction.REVOKE,
                actor="sre-lead",
                reason="runbook replaced by a circuit breaker",
            )
        )
        revoked = await lw.knowledge.get(GetKnowledgeRequest(scope=SCOPE, artifact_id=active.id))
        print(f"after revoke: status={revoked.status.value}")
        found = await lw.knowledge.retrieve(
            RetrieveKnowledgeRequest(scope=SCOPE, query="recover from 503", context=CONTEXT)
        )
        print(f"retrieved {len(found.items)} item(s) after revoke")


if __name__ == "__main__":
    asyncio.run(main())
