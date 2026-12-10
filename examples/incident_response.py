"""Incident response: a phishing playbook learned, questioned and suspended.

A security operations centre records how analysts contained synthetic
credential-phishing incidents; no real users, mailboxes or indicators are
involved. The containment sequence that worked is synthesized into a
playbook and supported by analyst feedback. A later red-team exercise
contradicts it: OAuth refresh tokens survive the password reset. The
contradiction is retained and shown to consumers, and the SOC lead suspends
the playbook until it is revised, so agents stop retrieving it.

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
from learnweave.core import Provenance, RiskLevel, SourceKind
from learnweave.evidence import (
    EvidenceInput,
    EvidenceRelation,
    EvidenceType,
    RecordEvidenceRequest,
)
from learnweave.experiences import (
    ExperienceInput,
    ExperienceType,
    IngestExperiencesRequest,
    OutcomeInput,
    OutcomeStatus,
    VerificationStatus,
)
from learnweave.governance import (
    AuditTrailRequest,
    ChangeLifecycleRequest,
    LifecycleAction,
    ReviewDecision,
    ReviewKnowledgeRequest,
    ReviewQueueRequest,
)
from learnweave.knowledge import (
    GetKnowledgeRequest,
    KnowledgeStatus,
    KnowledgeType,
    ListKnowledgeRequest,
)
from learnweave.orchestration import RunLearningRequest

SCOPE = Scope(tenant_id="acme", namespace="soc")
START = datetime(2026, 8, 3, 8, 0, tzinfo=UTC)
NOW = START + timedelta(days=14)
CONTEXT = {"incident": "credential-phishing", "mail_platform": "hosted-mail"}
PLAYBOOK = (
    "purge the phishing message from every mailbox",
    "block the sender domain and lookalike URLs",
    "reset passwords of users who submitted credentials",
    "revoke the active sessions of those users",
)
PARTIAL = ("purge the phishing message from every mailbox", "notify users to ignore the message")
QUERY = "how to contain a credential phishing incident"


def incident(index: int, steps: tuple[str, ...], *, contained: bool) -> ExperienceInput:
    """One synthetic phishing incident and how it was contained."""
    return ExperienceInput(
        type=ExperienceType.RECOVERY,
        categories=frozenset({"phishing", "incident_response"}),
        description=f"Contained synthetic phishing campaign PH-{index:03d}",
        occurred_at=START + timedelta(hours=11 * index),
        context=CONTEXT,
        provenance=Provenance(source_id=f"soc-analyst-{index % 4}", source_kind=SourceKind.HUMAN),
        external_id=f"ph-{index:03d}",
        steps=steps,
        outcome=OutcomeInput(
            status=OutcomeStatus.SUCCESS if contained else OutcomeStatus.FAILURE,
            evaluator="siem-follow-up",
            provenance=Provenance(
                source_id="siem-follow-up", source_kind=SourceKind.EXTERNAL_SYSTEM
            ),
            summary="no further sign-ins from the attacker within 72 hours"
            if contained
            else "attacker sign-ins continued after containment",
        ),
    )


def incidents() -> tuple[ExperienceInput, ...]:
    playbook = (incident(i, PLAYBOOK, contained=i != 9) for i in range(12))
    partial = (incident(12 + i, PARTIAL, contained=False) for i in range(6))
    return (*playbook, *partial)


def analyst_feedback(artifact_id: str) -> tuple[EvidenceInput, ...]:
    return tuple(
        EvidenceInput(
            type=EvidenceType.USAGE_FEEDBACK,
            subject_ids=(artifact_id,),
            summary=f"{analyst}: the playbook contained the last campaign within an hour",
            provenance=Provenance(source_id=analyst, source_kind=SourceKind.HUMAN),
            source_credibility=0.8,
            verification=VerificationStatus.VERIFIED,
            observed_at=NOW - timedelta(days=1),
        )
        for analyst in ("soc-analyst-1", "soc-analyst-3")
    )


def red_team(artifact_id: str) -> EvidenceInput:
    return EvidenceInput(
        type=EvidenceType.EXPERIMENT,
        relation=EvidenceRelation.CONTRADICTS,
        subject_ids=(artifact_id,),
        summary="Red-team exercise RT-17: OAuth refresh tokens granted to a malicious app "
        "kept mailbox access after the password reset and session revocation",
        provenance=Provenance(source_id="red-team", source_kind=SourceKind.HUMAN),
        source_credibility=0.9,
        verification=VerificationStatus.VERIFIED,
        reproducible=True,
        observed_at=NOW,
        severity=RiskLevel.MEDIUM,
    )


async def retrieve(lw: LearnWeave) -> tuple[int, list[str]]:
    found = await lw.knowledge.retrieve(
        RetrieveKnowledgeRequest(scope=SCOPE, query=QUERY, context=CONTEXT)
    )
    return len(found.items), [w for item in found.items for w in item.warnings]


async def main() -> None:
    config = LearnWeaveConfig(skills=SkillsConfig(enabled=False))
    async with LearnWeave(config, components=Components(clock=lambda: NOW)) as lw:
        await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=incidents()))
        await lw.learning.run(RunLearningRequest(scope=SCOPE))

        queue = await lw.governance.review_queue(ReviewQueueRequest(scope=SCOPE))
        pending = next(a for a in queue if a.knowledge_type is KnowledgeType.PROCEDURAL)
        print(f"synthesized playbook: {pending.representation['steps']}")
        assert pending.representation["steps"] == list(PLAYBOOK)
        learned = await lw.knowledge.list(ListKnowledgeRequest(scope=SCOPE))
        warning = next(a for a in learned if a.knowledge_type is KnowledgeType.FAILURE)
        print(f"also learned ({warning.status.value}): {warning.claim}")
        print(f"  not yet reviewable: {warning.status_reason}")
        assert warning.representation["steps"] == list(PARTIAL)
        assert warning.status is KnowledgeStatus.ASSESSED, "six incidents are not enough evidence"

        before = pending.evidence.strength
        await lw.evidence.record(
            RecordEvidenceRequest(scope=SCOPE, evidence=analyst_feedback(pending.id))
        )
        pending = await lw.knowledge.get(GetKnowledgeRequest(scope=SCOPE, artifact_id=pending.id))
        print(f"analyst feedback: strength {before:.2f} -> {pending.evidence.strength:.2f}")
        assert pending.evidence.strength > before

        active = await lw.governance.review(
            ReviewKnowledgeRequest(
                scope=SCOPE,
                artifact_id=pending.id,
                expected_version=pending.version,
                decision=ReviewDecision.APPROVE,
                principal="soc-lead",
                reason="adopted as the phishing containment playbook",
            )
        )
        count, warnings = await retrieve(lw)
        print(f"playbook {active.status.value}; retrieved {count} item(s), warnings {warnings}")
        assert active.status is KnowledgeStatus.ACTIVE
        assert count >= 1

        await lw.evidence.record(
            RecordEvidenceRequest(scope=SCOPE, evidence=(red_team(active.id),))
        )
        questioned = await lw.knowledge.get(GetKnowledgeRequest(scope=SCOPE, artifact_id=active.id))
        count, warnings = await retrieve(lw)
        print(
            f"after the red-team finding: {questioned.status.value}, "
            f"contradicting={questioned.evidence.contradicting}"
        )
        print(f"  retrieved {count} item(s) with warnings {warnings}")
        assert questioned.evidence.contradicting == 1
        assert questioned.evidence.strength < pending.evidence.strength
        assert questioned.status is KnowledgeStatus.ACTIVE, (
            "a medium finding is flagged, not auto-suspended"
        )
        assert warnings, "consumers are told about the contradiction"

        suspended = await lw.governance.change(
            ChangeLifecycleRequest(
                scope=SCOPE,
                artifact_id=active.id,
                action=LifecycleAction.SUSPEND,
                actor="soc-lead",
                reason="add OAuth consent revocation before the playbook is used again",
            )
        )
        count, _ = await retrieve(lw)
        print(f"after suspension: {suspended.status.value}; retrieved {count} item(s)")
        assert suspended.status is KnowledgeStatus.SUSPENDED
        assert count == 0

        trail = await lw.governance.audit_trail(
            AuditTrailRequest(scope=SCOPE, subject_id=active.id)
        )
        actions = [event.action for event in trail]
        print(f"audit trail: {actions}")
        assert any("suspend" in action for action in actions)


if __name__ == "__main__":
    asyncio.run(main())
