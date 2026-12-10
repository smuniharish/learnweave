"""Fraud investigation: a high-risk control learned from synthetic card transactions.

Analysts investigate anomalies flagged on synthetic card transactions; no
real cardholders, card numbers or merchants are involved. Most flagged
transactions turn out to be legitimate, but every confirmed fraud shares the
same conditions. Confirmed fraud is configured as a critical category, so the
first cases already produce a risk-control constraint. Because the control is
high risk, it needs independent corroborating evidence and a human review
before it becomes active, and consumers see the conditions it applies under.

Illustrative only: the data is synthetic and the scenario demonstrates
LearnWeave's behaviour; it is not operational, medical, financial or
safety guidance.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from learnweave import Components, LearnWeave, LearnWeaveConfig, Scope
from learnweave.config import DetectionConfig, SkillsConfig
from learnweave.consumption import RetrieveKnowledgeRequest
from learnweave.core import Provenance, RiskLevel, SourceKind
from learnweave.evidence import EvidenceInput, EvidenceType, RecordEvidenceRequest, Statistic
from learnweave.experiences import (
    EvaluationMethod,
    ExperienceInput,
    ExperienceType,
    IngestExperiencesRequest,
    OutcomeInput,
    OutcomeStatus,
    VerificationStatus,
)
from learnweave.governance import ReviewDecision, ReviewKnowledgeRequest
from learnweave.knowledge import (
    Applicability,
    ApplicabilityRequest,
    GetKnowledgeRequest,
    KnowledgeStatus,
    KnowledgeType,
    ListKnowledgeRequest,
)
from learnweave.orchestration import RunLearningRequest

SCOPE = Scope(tenant_id="examplebank", namespace="card-risk")
START = datetime(2026, 5, 4, 0, 0, tzinfo=UTC)
NOW = START + timedelta(days=7)
FRAUD = {
    "channel": "card-not-present",
    "device": "first-seen",
    "merchant_category": "electronics",
    "ship_to_billing_match": False,
}
LEGITIMATE: tuple[dict[str, str | bool], ...] = (
    {"channel": "card-present", "device": "known", "merchant_category": "grocery"},
    {"channel": "card-not-present", "device": "known", "merchant_category": "electronics"},
    {"channel": "card-not-present", "device": "first-seen", "merchant_category": "travel"},
    {"channel": "card-present", "device": "known", "merchant_category": "fuel"},
)


def investigation(index: int, context: dict[str, str | bool], *, fraud: bool) -> ExperienceInput:
    """One analyst investigation of a flagged synthetic transaction."""
    return ExperienceInput(
        type=ExperienceType.OBSERVATION,
        categories=frozenset({"fraud", "investigation"} if fraud else {"investigation"}),
        description=(
            f"Synthetic transaction TX-{index:04d}: "
            + ("confirmed account-takeover fraud" if fraud else "flag cleared as legitimate")
        ),
        occurred_at=START + timedelta(hours=5 * index),
        context=context,
        provenance=Provenance(source_id=f"fraud-analyst-{index % 3}", source_kind=SourceKind.HUMAN),
        external_id=f"case-{index:04d}",
        outcome=OutcomeInput(
            status=OutcomeStatus.FAILURE if fraud else OutcomeStatus.SUCCESS,
            evaluator="fraud-operations",
            method=EvaluationMethod.HUMAN,
            provenance=Provenance(source_id="fraud-operations", source_kind=SourceKind.HUMAN),
        ),
    )


def investigations() -> tuple[ExperienceInput, ...]:
    cleared = [investigation(i, LEGITIMATE[i % len(LEGITIMATE)], fraud=False) for i in range(20)]
    confirmed = [investigation(20 + i, FRAUD, fraud=True) for i in range(3)]
    return (*cleared, *confirmed)


def corroboration(artifact_id: str) -> tuple[EvidenceInput, ...]:
    """Chargeback statistics, a network alert and a second-line risk review."""
    return (
        EvidenceInput(
            type=EvidenceType.MEASUREMENT,
            subject_ids=(artifact_id,),
            summary="Chargeback ledger: 47 of 52 matching transactions were charged back "
            "as fraud, against 3 of 900 other card-not-present transactions",
            provenance=Provenance(
                source_id="chargeback-ledger", source_kind=SourceKind.APPLICATION
            ),
            source_credibility=0.9,
            verification=VerificationStatus.VERIFIED,
            observed_at=NOW - timedelta(days=1),
            statistic=Statistic(
                sample_size=52, successes=47, baseline_size=900, baseline_successes=3
            ),
        ),
        EvidenceInput(
            type=EvidenceType.EXTERNAL_REPORT,
            subject_ids=(artifact_id,),
            summary="Card-network bulletin: account-takeover rings target electronics "
            "with mismatched shipping addresses from first-seen devices",
            provenance=Provenance(source_id="card-network", source_kind=SourceKind.EXTERNAL_SYSTEM),
            source_credibility=0.85,
            verification=VerificationStatus.VERIFIED,
            observed_at=NOW - timedelta(days=3),
        ),
        EvidenceInput(
            type=EvidenceType.HUMAN_REVIEW,
            subject_ids=(artifact_id,),
            summary="Second-line risk review: the three confirmed cases share every condition",
            provenance=Provenance(source_id="model-risk-office", source_kind=SourceKind.HUMAN),
            source_credibility=0.9,
            verification=VerificationStatus.VERIFIED,
            observed_at=NOW,
        ),
    )


async def main() -> None:
    config = LearnWeaveConfig(
        detection=DetectionConfig(critical_categories=frozenset({"fraud"})),
        skills=SkillsConfig(enabled=False),
    )
    async with LearnWeave(config, components=Components(clock=lambda: NOW)) as lw:
        await lw.experiences.ingest(
            IngestExperiencesRequest(scope=SCOPE, experiences=investigations())
        )
        await lw.learning.run(RunLearningRequest(scope=SCOPE))

        knowledge = await lw.knowledge.list(ListKnowledgeRequest(scope=SCOPE))
        control = next(a for a in knowledge if a.knowledge_type is KnowledgeType.CONSTRAINT)
        print(f"risk control: {control.claim}")
        print(f"  {control.status.value}, risk {control.risk.value}, policy {control.policy}")
        print(f"  why not yet reviewable: {control.status_reason}")
        assert control.risk is RiskLevel.CRITICAL
        assert control.policy == "high-risk"
        assert control.status is KnowledgeStatus.ASSESSED, "three cases are not enough yet"
        before = control.evidence.strength

        recorded = await lw.evidence.record(
            RecordEvidenceRequest(scope=SCOPE, evidence=corroboration(control.id))
        )
        assert control.id in recorded.reassessed
        control = await lw.knowledge.get(GetKnowledgeRequest(scope=SCOPE, artifact_id=control.id))
        print(
            f"after corroboration: {control.status.value}, "
            f"strength {control.evidence.strength:.2f} "
            f"from {control.evidence.independent_sources} independent sources"
        )
        assert control.evidence.strength > before
        assert control.evidence.independent_sources >= 3
        assert control.status is KnowledgeStatus.PENDING_REVIEW, "high risk needs a human"

        active = await lw.governance.review(
            ReviewKnowledgeRequest(
                scope=SCOPE,
                artifact_id=control.id,
                expected_version=control.version,
                decision=ReviewDecision.APPROVE,
                principal="head-of-fraud-strategy",
                reason="step-up authentication for matching transactions",
            )
        )
        print(f"after review: {active.status.value}")
        assert active.status is KnowledgeStatus.ACTIVE
        print(f"  applies when: {[c.describe() for c in active.conditions]}")

        matching = await lw.knowledge.applicability(
            ApplicabilityRequest(scope=SCOPE, artifact_id=active.id, context=FRAUD)
        )
        other = await lw.knowledge.applicability(
            ApplicabilityRequest(
                scope=SCOPE, artifact_id=active.id, context={**FRAUD, "channel": "card-present"}
            )
        )
        print(f"  matching transaction: {matching.result.value}")
        print(f"  card-present transaction: {other.result.value} (violated {other.violated})")
        assert matching.result is Applicability.APPLICABLE
        assert other.result is Applicability.NOT_APPLICABLE

        query = "should this card transaction be stepped up"
        found = await lw.knowledge.retrieve(
            RetrieveKnowledgeRequest(scope=SCOPE, query=query, context=FRAUD)
        )
        for item in found.items:
            print(f"retrieved ({item.applicability.result.value}): {item.artifact.claim[:60]}...")
        assert any(item.artifact.id == active.id for item in found.items)
        skipped = await lw.knowledge.retrieve(
            RetrieveKnowledgeRequest(
                scope=SCOPE, query=query, context={**FRAUD, "channel": "card-present"}
            )
        )
        reasons = {e.artifact_id: e.reason.value for e in skipped.excluded}
        print(f"card-present transaction: control excluded ({reasons.get(active.id)})")
        assert all(item.artifact.id != active.id for item in skipped.items)


if __name__ == "__main__":
    asyncio.run(main())
