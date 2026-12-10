"""Clinical handoff: a process improvement learned from synthetic ward handoffs.

Data notice: this example uses only synthetic, aggregate process records.
No patient data, patient identifiers or clinical details of any person are
used; each record describes one shift handoff on a ward and counts the
follow-up tasks that were missed.

Wards that use a structured handoff checklist miss far fewer tasks than wards
that hand over verbally. The resulting knowledge must be approved by a
person before use, and it is scoped to one hospital tenant: another hospital,
or another namespace of the same hospital, does not see it.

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
    EvaluationMethod,
    ExperienceInput,
    ExperienceType,
    IngestExperiencesRequest,
    Metric,
    OutcomeInput,
    OutcomeStatus,
)
from learnweave.governance import ReviewDecision, ReviewKnowledgeRequest, ReviewQueueRequest
from learnweave.knowledge import KnowledgeStatus, ListKnowledgeRequest
from learnweave.orchestration import RunLearningRequest

SCOPE = Scope(tenant_id="general-hospital-example", namespace="ward-handoff")
OTHER_HOSPITAL = Scope(tenant_id="county-hospital-example", namespace="ward-handoff")
OTHER_NAMESPACE = Scope(tenant_id="general-hospital-example", namespace="pharmacy")
START = datetime(2026, 7, 6, 7, 0, tzinfo=UTC)
NOW = START + timedelta(days=21)
WARDS = ("ward-3a", "ward-4b", "ward-5c")
QUERY = "how to reduce missed tasks at shift handoff"
# Missed follow-up tasks per synthetic handoff.
CHECKLIST_MISSED = (0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0) * 2
VERBAL_MISSED = (2, 0, 3, 1, 0, 2, 1, 2, 0, 1, 3, 1) * 2


def handoff(index: int, method: str, missed: int) -> ExperienceInput:
    ward = WARDS[index % len(WARDS)]
    return ExperienceInput(
        type=ExperienceType.EXECUTION,
        categories=frozenset({"handoff"}),
        description=f"Shift handoff on {ward} using a {method} handoff",
        occurred_at=START + timedelta(hours=12 * index),
        context={"handoff_method": method},
        provenance=Provenance(source_id=f"{ward}-charge-nurse", source_kind=SourceKind.HUMAN),
        external_id=f"handoff-{method}-{index}",
        outcome=OutcomeInput(
            status=OutcomeStatus.SUCCESS if missed == 0 else OutcomeStatus.FAILURE,
            evaluator="next-shift-audit",
            method=EvaluationMethod.HUMAN,
            provenance=Provenance(source_id="next-shift-audit", source_kind=SourceKind.HUMAN),
            metrics=(Metric(name="missed_tasks", value=missed),),
        ),
    )


def handoffs() -> tuple[ExperienceInput, ...]:
    checklist = (handoff(i, "structured-checklist", m) for i, m in enumerate(CHECKLIST_MISSED))
    verbal = (handoff(i, "verbal-only", m) for i, m in enumerate(VERBAL_MISSED))
    return (*checklist, *verbal)


async def main() -> None:
    config = LearnWeaveConfig(skills=SkillsConfig(enabled=False))
    async with LearnWeave(config, components=Components(clock=lambda: NOW)) as lw:
        await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=handoffs()))
        await lw.learning.run(RunLearningRequest(scope=SCOPE))

        queue = await lw.governance.review_queue(ReviewQueueRequest(scope=SCOPE))
        for artifact in queue:
            print(f"awaiting review [{artifact.knowledge_type.value}]: {artifact.claim}")
        checklist = next(
            a
            for a in queue
            if any(c.value == "structured-checklist" for c in a.conditions)
            and a.representation.get("polarity") == "success"
        )
        assert checklist.status is KnowledgeStatus.PENDING_REVIEW, "a person must approve it"
        before = await lw.knowledge.retrieve(RetrieveKnowledgeRequest(scope=SCOPE, query=QUERY))
        assert all(item.artifact.id != checklist.id for item in before.items)
        print("not retrievable before review")

        active = await lw.governance.review(
            ReviewKnowledgeRequest(
                scope=SCOPE,
                artifact_id=checklist.id,
                expected_version=checklist.version,
                decision=ReviewDecision.APPROVE,
                principal="nursing-quality-lead",
                reason="consistent with the ward handoff audit",
            )
        )
        print(f"after review: {active.status.value}")
        assert active.status is KnowledgeStatus.ACTIVE

        context = {"handoff_method": "structured-checklist"}
        found = await lw.knowledge.retrieve(
            RetrieveKnowledgeRequest(scope=SCOPE, query=QUERY, context=context)
        )
        print(f"{SCOPE.tenant_id}/{SCOPE.namespace}: retrieved {len(found.items)} item(s)")
        assert any(item.artifact.id == active.id for item in found.items)

        for other in (OTHER_HOSPITAL, OTHER_NAMESPACE):
            elsewhere = await lw.knowledge.retrieve(
                RetrieveKnowledgeRequest(scope=other, query=QUERY, context=context)
            )
            listed = await lw.knowledge.list(ListKnowledgeRequest(scope=other))
            print(
                f"{other.tenant_id}/{other.namespace}: retrieved {len(elsewhere.items)} item(s), "
                f"{len(listed)} artifact(s) visible"
            )
            assert not elsewhere.items
            assert not listed


if __name__ == "__main__":
    asyncio.run(main())
