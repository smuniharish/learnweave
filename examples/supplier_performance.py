"""Supplier performance: a performance pattern, then contradicting evidence.

Receiving docks record supplier lead times. LearnWeave learns that one
supplier is consistently slower. A later audit contradicts the claim: the
contradiction is retained next to the supporting evidence, lowers the
evidence strength and is surfaced to consumers instead of being discarded.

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
from learnweave.evidence import (
    AssessEvidenceRequest,
    EvidenceInput,
    EvidenceRelation,
    EvidenceType,
    RecordEvidenceRequest,
)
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
from learnweave.knowledge import GetKnowledgeRequest, KnowledgeType
from learnweave.orchestration import RunLearningRequest

SCOPE = Scope(tenant_id="acme", namespace="procurement")
START = datetime(2026, 1, 12, 7, 0, tzinfo=UTC)
NOW = START + timedelta(days=20)
SUPPLIERS = {
    "northwind": (12, 13, 11, 14, 12),
    "contoso": (5, 4, 6, 5, 5),
    "fabrikam": (4, 5, 5, 6, 4),
}


def delivery(supplier: str, number: int) -> ExperienceInput:
    lead_times = SUPPLIERS[supplier]
    dock = f"dock-{'abc'[number % 3]}"
    return ExperienceInput(
        type=ExperienceType.OBSERVATION,
        categories=frozenset({"delivery"}),
        description=f"Received a {supplier} delivery at {dock}",
        occurred_at=START + timedelta(hours=6 * number),
        context={"supplier": supplier},
        provenance=Provenance(source_id=dock, source_kind=SourceKind.AUTOMATION),
        external_id=f"po-{supplier}-{number}",
        outcome=OutcomeInput(
            status=OutcomeStatus.SUCCESS,
            evaluator="receiving",
            provenance=Provenance(source_id="receiving", source_kind=SourceKind.APPLICATION),
            metrics=(
                Metric(
                    name="lead_time_days", value=lead_times[number % len(lead_times)], unit="days"
                ),
            ),
        ),
    )


def deliveries() -> tuple[ExperienceInput, ...]:
    return tuple(delivery(supplier, number) for supplier in SUPPLIERS for number in range(25))


def audit(artifact_id: str) -> RecordEvidenceRequest:
    """A procurement audit that disagrees with the learned claim."""
    return RecordEvidenceRequest(
        scope=SCOPE,
        evidence=(
            EvidenceInput(
                type=EvidenceType.EXTERNAL_REPORT,
                relation=EvidenceRelation.CONTRADICTS,
                subject_ids=(artifact_id,),
                summary="Quarterly audit: northwind's slow deliveries were caused by a customs "
                "backlog that has since been cleared",
                provenance=Provenance(source_id="procurement-audit", source_kind=SourceKind.HUMAN),
                source_credibility=0.8,
                verification=VerificationStatus.VERIFIED,
                observed_at=NOW,
            ),
        ),
    )


async def main() -> None:
    config = LearnWeaveConfig(skills=SkillsConfig(enabled=False))
    async with LearnWeave(config, components=Components(clock=lambda: NOW)) as lw:
        await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=deliveries()))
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
                principal="category-manager",
                reason="consistent with supplier scorecards",
            )
        )
        before = active.evidence
        print(f"before audit: strength={before.strength:.2f} contradicting={before.contradicting}")

        recorded = await lw.evidence.record(audit(active.id))
        print(f"audit recorded; knowledge reassessed: {recorded.reassessed == (active.id,)}")
        after = await lw.knowledge.get(GetKnowledgeRequest(scope=SCOPE, artifact_id=active.id))
        print(
            f"after audit: strength={after.evidence.strength:.2f} "
            f"contradicting={after.evidence.contradicting} "
            f"share={after.evidence.contradiction_share:.2f} status={after.status.value}"
        )

        direct = await lw.evidence.assess(AssessEvidenceRequest(scope=SCOPE, subject_id=active.id))
        for record in direct.evidence:
            print(f"  retained evidence [{record.relation.value}]: {record.summary}")

        found = await lw.knowledge.retrieve(
            RetrieveKnowledgeRequest(
                scope=SCOPE, query="northwind lead time", context={"supplier": "northwind"}
            )
        )
        for item in found.items:
            print(f"retrieved with warnings: {list(item.warnings)}")
        for exclusion in found.excluded:
            print(f"excluded: {exclusion.reason.value} ({exclusion.detail})")


if __name__ == "__main__":
    asyncio.run(main())
