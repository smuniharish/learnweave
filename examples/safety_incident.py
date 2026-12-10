"""Safety incident: critical contradicting evidence suspends active knowledge.

A conveyor jam-clearing procedure was learned and approved. An incident
report then shows it is unsafe in one situation. The governance policy
suspends the knowledge immediately, retrieval stops returning it, and it
cannot be reactivated while the critical contradiction stands.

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
from learnweave.core import Provenance, RiskLevel, SourceKind
from learnweave.evidence import (
    EvidenceInput,
    EvidenceRelation,
    EvidenceType,
    RecordEvidenceRequest,
)
from learnweave.experiences import (
    EvaluationMethod,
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

SCOPE = Scope(tenant_id="acme", namespace="warehouse-ops")
START = datetime(2026, 9, 7, 6, 0, tzinfo=UTC)
NOW = START + timedelta(days=3)
CONTEXT = {"task": "clear-conveyor-jam", "conveyor": "sorter-2"}
STEPS = (
    "press the emergency stop",
    "lock out the main electrical isolator",
    "remove the jammed parcel",
    "restart from the control panel",
)
QUERY = "how to clear a conveyor jam"


def jam_cleared(index: int) -> ExperienceInput:
    return ExperienceInput(
        type=ExperienceType.EXECUTION,
        categories=frozenset({"maintenance"}),
        description=f"Cleared a parcel jam on sorter-2 (shift {index})",
        occurred_at=START + timedelta(hours=3 * index),
        context=CONTEXT,
        provenance=Provenance(source_id=f"technician-{index % 4}", source_kind=SourceKind.HUMAN),
        external_id=f"jam-{index}",
        steps=STEPS,
        outcome=OutcomeInput(
            status=OutcomeStatus.SUCCESS,
            evaluator="shift-supervisor",
            method=EvaluationMethod.HUMAN,
            provenance=Provenance(source_id="shift-supervisor", source_kind=SourceKind.HUMAN),
        ),
    )


def incident(artifact_id: str) -> RecordEvidenceRequest:
    return RecordEvidenceRequest(
        scope=SCOPE,
        evidence=(
            EvidenceInput(
                type=EvidenceType.EXTERNAL_REPORT,
                relation=EvidenceRelation.CONTRADICTS,
                subject_ids=(artifact_id,),
                summary="Incident INC-2291: the diverter arm moved on stored air pressure "
                "after electrical lockout; pneumatic isolation is missing from the procedure",
                provenance=Provenance(source_id="ehs-investigation", source_kind=SourceKind.HUMAN),
                source_credibility=0.95,
                verification=VerificationStatus.VERIFIED,
                observed_at=NOW,
                severity=RiskLevel.CRITICAL,
            ),
        ),
    )


async def retrievable(lw: LearnWeave) -> int:
    found = await lw.knowledge.retrieve(
        RetrieveKnowledgeRequest(scope=SCOPE, query=QUERY, context=CONTEXT)
    )
    return len(found.items)


async def main() -> None:
    config = LearnWeaveConfig(skills=SkillsConfig(enabled=False))
    async with LearnWeave(config, components=Components(clock=lambda: NOW)) as lw:
        await lw.experiences.ingest(
            IngestExperiencesRequest(
                scope=SCOPE, experiences=tuple(jam_cleared(i) for i in range(16))
            )
        )
        await lw.learning.run(RunLearningRequest(scope=SCOPE))
        queue = await lw.governance.review_queue(ReviewQueueRequest(scope=SCOPE))
        pending = next(a for a in queue if a.knowledge_type is KnowledgeType.PROCEDURAL)
        active = await lw.governance.review(
            ReviewKnowledgeRequest(
                scope=SCOPE,
                artifact_id=pending.id,
                expected_version=pending.version,
                decision=ReviewDecision.APPROVE,
                principal="maintenance-manager",
                reason="matches the work instruction",
            )
        )
        print(f"procedure {active.status.value}; retrieved {await retrievable(lw)} item(s)")

        await lw.evidence.record(incident(active.id))
        suspended = await lw.knowledge.get(GetKnowledgeRequest(scope=SCOPE, artifact_id=active.id))
        print(f"after incident report: {suspended.status.value} ({suspended.status_reason})")
        print(f"  critical contradictions: {suspended.evidence.critical_contradictions}")
        print(f"retrieved {await retrievable(lw)} item(s)")

        try:
            await lw.governance.change(
                ChangeLifecycleRequest(
                    scope=SCOPE,
                    artifact_id=active.id,
                    action=LifecycleAction.REACTIVATE,
                    actor="shift-supervisor",
                    reason="we need the procedure back",
                )
            )
        except GovernanceError as error:
            print(f"reactivation refused: {error}")


if __name__ == "__main__":
    asyncio.run(main())
