"""Knowledge governance: review, lifecycle, supersession, policy and audit."""

from __future__ import annotations

import asyncio
import dataclasses
from datetime import timedelta
from typing import TYPE_CHECKING, Any, ClassVar, override

import pytest
from pydantic import ValidationError

from learnweave import (
    AccessDeniedError,
    ConflictError,
    GovernanceError,
    InvalidRequestError,
    LearnWeaveConfig,
    NotFoundError,
)
from learnweave.config import GovernanceConfig, GovernancePolicy
from learnweave.core import (
    AccessCheck,
    AccessPolicy,
    Action,
    AllowAllPolicy,
    Identity,
    RiskLevel,
    SourceKind,
    Volatility,
)
from learnweave.core.resilience import ExternalCaller
from learnweave.core.runtime import Runtime
from learnweave.evidence import (
    Evidence,
    EvidenceInput,
    EvidenceRelation,
    EvidenceType,
    RecordEvidenceRequest,
    Statistic,
)
from learnweave.evidence.models import ANALYSIS_SOURCE
from learnweave.experiences import (
    CorrectExperienceRequest,
    IngestExperiencesRequest,
    VerificationStatus,
)
from learnweave.governance import (
    AuditTrailRequest,
    ChangeLifecycleRequest,
    LifecycleAction,
    ReviewDecision,
    ReviewKnowledgeRequest,
    ReviewQueueRequest,
    ReviewSummaryRequest,
    SupersedeKnowledgeRequest,
)
from learnweave.governance.policy import Assessor, PolicyCheck
from learnweave.intelligence import RetirePatternRequest
from learnweave.knowledge import KnowledgeArtifact, KnowledgeStatus, KnowledgeType
from learnweave.learning import ProposeKnowledgeRequest
from learnweave.repositories.base import Store
from learnweave.repositories.memory import InMemoryRepository
from tests.support import (
    OTHER_SCOPE,
    SCOPE,
    active_procedure,
    approve,
    current,
    pending_procedure,
    provenance,
    recovery,
)

if TYPE_CHECKING:
    from datetime import datetime

    from learnweave import LearnWeave
    from tests.conftest import Factory
    from tests.support import Clock, ScriptedProvider

AUTO = LearnWeaveConfig(
    governance=GovernanceConfig(
        policies=(GovernancePolicy(name="auto", require_human_review=False, auto_activate=True),)
    )
)
"""Policy that activates knowledge meeting the evidence requirements without review."""


def support(
    at: datetime,
    *,
    subject: str = "ticket-1",
    sources: tuple[str, ...] = ("lab-a", "lab-b", "lab-c"),
    successes: int = 39,
    summary: str = "Rotating the key 7 days early avoided every outage in the drill",
    **fields: Any,
) -> EvidenceInput:
    """Verified evidence from several independent origins, observed an hour before ``at``."""
    return EvidenceInput.model_validate(
        {
            "type": EvidenceType.EXPERIMENT,
            "subject_ids": (subject,),
            "summary": summary,
            "provenance": provenance("drill-suite", SourceKind.AUTOMATION),
            "source_credibility": 0.9,
            "origin_sources": sources,
            "verification": VerificationStatus.VERIFIED,
            "observed_at": at - timedelta(hours=1),
            "statistic": Statistic(sample_size=40, successes=successes),
        }
        | fields
    )


def contradiction(
    at: datetime, subject: str, severity: RiskLevel = RiskLevel.HIGH, summary: str = "outage"
) -> RecordEvidenceRequest:
    return RecordEvidenceRequest(
        scope=SCOPE,
        evidence=(
            EvidenceInput(
                type=EvidenceType.OBSERVATION,
                relation=EvidenceRelation.CONTRADICTS,
                subject_ids=(subject,),
                summary=f"Following the knowledge caused an {summary}",
                provenance=provenance("pager", SourceKind.EXTERNAL_SYSTEM),
                observed_at=at,
                severity=severity,
            ),
        ),
    )


async def propose(
    lw: LearnWeave,
    at: datetime,
    *,
    claim: str = "Rotate API keys seven days before they expire",
    evidence: tuple[EvidenceInput, ...] | None = None,
    **fields: Any,
) -> KnowledgeArtifact:
    """Propose human-authored knowledge backed by strong evidence."""
    return await lw.learning.propose(
        ProposeKnowledgeRequest(
            scope=SCOPE,
            claim=claim,
            knowledge_type=fields.pop("knowledge_type", KnowledgeType.PROCEDURAL),
            subject="api-keys",
            explanation="Repeated drills show early rotation prevents outages",
            evidence=evidence or (support(at),),
            provenance=provenance("sre-lead", SourceKind.HUMAN),
            **fields,
        )
    )


def review(
    artifact: KnowledgeArtifact, decision: ReviewDecision, **fields: Any
) -> ReviewKnowledgeRequest:
    return ReviewKnowledgeRequest.model_validate(
        {
            "scope": artifact.scope,
            "artifact_id": artifact.id,
            "expected_version": artifact.version,
            "decision": decision,
            "principal": "sre-lead",
            "reason": f"{decision.value} after review",
        }
        | fields
    )


def change(
    artifact: KnowledgeArtifact, action: LifecycleAction, **fields: Any
) -> ChangeLifecycleRequest:
    return ChangeLifecycleRequest.model_validate(
        {
            "scope": artifact.scope,
            "artifact_id": artifact.id,
            "action": action,
            "actor": "governor",
            "reason": f"{action.value} requested",
        }
        | fields
    )


async def actions(lw: LearnWeave, artifact_id: str) -> list[str]:
    trail = await lw.governance.audit_trail(AuditTrailRequest(scope=SCOPE, subject_id=artifact_id))
    return [event.action for event in trail]


async def test_review_queue_is_oldest_first_and_bounded(lw: LearnWeave, clock: Clock) -> None:
    procedure = await pending_procedure(lw)
    clock.advance(hours=1)
    proposal = await propose(lw, clock())

    queue = await lw.governance.review_queue(ReviewQueueRequest(scope=SCOPE))
    first = await lw.governance.review_queue(ReviewQueueRequest(scope=SCOPE, limit=1))

    assert [a.id for a in queue] == [procedure.id, proposal.id]
    assert [a.id for a in first] == [procedure.id]


async def test_approval_validates_schedules_and_activates(lw: LearnWeave, clock: Clock) -> None:
    pending = await pending_procedure(lw)
    clock.advance(hours=2)

    active = await lw.governance.review(review(pending, ReviewDecision.APPROVE))

    assert active.status is KnowledgeStatus.ACTIVE
    assert active.version == pending.version + 2
    assert active.temporal.last_validated_at == clock()
    assert active.temporal.review_after == clock() + timedelta(days=30)
    assert active.evidence.assessed_at == clock()
    trail = await actions(lw, active.id)
    assert {"knowledge.approved", "knowledge.activated"} <= set(trail)
    trail_head = await lw.governance.audit_trail(
        AuditTrailRequest(scope=SCOPE, subject_id=active.id, limit=2)
    )
    assert [e.action for e in trail_head] == trail[:2]


async def test_approval_without_activation_then_explicit_activation(lw: LearnWeave) -> None:
    pending = await pending_procedure(lw)

    validated = await lw.governance.review(review(pending, ReviewDecision.APPROVE, activate=False))
    assert validated.status is KnowledgeStatus.VALIDATED

    active = await lw.governance.change(
        change(validated, LifecycleAction.ACTIVATE, expected_version=validated.version)
    )
    assert active.status is KnowledgeStatus.ACTIVE
    assert "knowledge.active" in await actions(lw, active.id)


@pytest.mark.parametrize(
    ("decision", "status", "action"),
    [
        (ReviewDecision.REJECT, KnowledgeStatus.REJECTED, "knowledge.rejected"),
        (ReviewDecision.RETURN, KnowledgeStatus.ASSESSED, "knowledge.returned"),
    ],
)
async def test_reject_and_return(
    lw: LearnWeave, decision: ReviewDecision, status: KnowledgeStatus, action: str
) -> None:
    pending = await pending_procedure(lw)

    decided = await lw.governance.review(review(pending, decision, principal="auditor"))

    assert decided.status is status
    assert decided.status_reason == f"{decision.value} after review"
    assert decided.changed_by == "auditor"
    assert action in await actions(lw, pending.id)


async def test_decisions_on_a_changed_version_conflict(lw: LearnWeave, clock: Clock) -> None:
    active = await active_procedure(lw, clock, evidence=False)
    stale_version = active.version - 1

    with pytest.raises(ConflictError, match="reload before deciding"):
        await lw.governance.review(
            review(active, ReviewDecision.APPROVE, expected_version=stale_version)
        )
    with pytest.raises(ConflictError):
        await lw.governance.change(
            change(active, LifecycleAction.SUSPEND, expected_version=stale_version)
        )
    assert (await current(lw, active.id)).version == active.version


async def test_only_pending_knowledge_can_be_reviewed(lw: LearnWeave, clock: Clock) -> None:
    active = await active_procedure(lw, clock, evidence=False)
    with pytest.raises(GovernanceError, match="not pending review"):
        await lw.governance.review(review(active, ReviewDecision.REJECT))


class Directory(AccessPolicy):
    """Grants everything except governance to ``viewer``; knows each principal's kind."""

    KINDS: ClassVar[dict[str, SourceKind]] = {
        "alice": SourceKind.HUMAN,
        "viewer": SourceKind.HUMAN,
        "bot": SourceKind.AGENT,
        "cron": SourceKind.AUTOMATION,
        "gpt": SourceKind.MODEL,
    }

    @override
    async def allows(self, check: AccessCheck) -> bool:
        return not (check.action is Action.GOVERN and check.principal == "viewer")

    @override
    async def identify(self, principal: str | None) -> Identity | None:
        if principal == "flaky":
            raise RuntimeError("directory unavailable")
        if principal == "imposter":
            return Identity(principal="alice", kind=SourceKind.HUMAN)
        if principal not in self.KINDS:
            return None
        return Identity(principal=principal, kind=self.KINDS[principal])


@pytest.mark.parametrize(
    ("principal", "reason"),
    [
        ("bot", "a agent principal cannot"),
        ("cron", "a automation principal cannot"),
        ("gpt", "a model principal cannot"),
        ("viewer", "not permitted"),
        ("stranger", "requires an authenticated human"),
        ("flaky", "requires an authenticated human"),
        ("imposter", "requires an authenticated human"),
        (None, "requires an authenticated human"),
    ],
)
async def test_only_authenticated_human_governors_review(
    make: Factory, principal: str | None, reason: str
) -> None:
    lw = await make(access_policy=Directory())
    pending = await pending_procedure(lw)

    for decision in ReviewDecision:
        with pytest.raises(AccessDeniedError, match=reason):
            await lw.governance.review(review(pending, decision, principal=principal))
    assert await current(lw, pending.id) == pending


async def test_the_recorded_reviewer_is_the_authenticated_principal(make: Factory) -> None:
    lw = await make(access_policy=Directory())
    pending = await pending_procedure(lw)
    with pytest.raises(ValidationError, match="reviewer"):
        review(pending, ReviewDecision.APPROVE, principal="bot", reviewer="alice")

    approved = await lw.governance.review(
        review(pending, ReviewDecision.APPROVE, principal="alice")
    )

    assert (approved.status, approved.changed_by) == (KnowledgeStatus.ACTIVE, "alice")
    trail = await lw.governance.audit_trail(AuditTrailRequest(scope=SCOPE, subject_id=pending.id))
    decisions = [
        event for event in trail if event.action in {"knowledge.approved", "knowledge.activated"}
    ]
    assert [(event.action, event.actor) for event in decisions] == [
        ("knowledge.approved", "alice"),
        ("knowledge.activated", "alice"),
    ]


async def test_approval_and_activation_commit_together(
    lw: LearnWeave, monkeypatch: pytest.MonkeyPatch
) -> None:
    pending = await pending_procedure(lw)
    store = lw._store
    commit = store.commit

    async def failing(operations: Any) -> None:
        raise RuntimeError("storage unavailable")

    monkeypatch.setattr(store, "commit", failing)
    with pytest.raises(RuntimeError):
        await lw.governance.review(review(pending, ReviewDecision.APPROVE))
    monkeypatch.setattr(store, "commit", commit)

    assert await current(lw, pending.id) == pending
    active = await lw.governance.review(review(pending, ReviewDecision.APPROVE))
    assert (active.status, active.version) == (KnowledgeStatus.ACTIVE, pending.version + 2)


async def test_lifecycle_actor_is_the_authenticated_principal(lw: LearnWeave, clock: Clock) -> None:
    active = await active_procedure(lw, clock, evidence=False)

    with pytest.raises(AccessDeniedError, match="actor must be the authenticated principal"):
        await lw.governance.change(change(active, LifecycleAction.SUSPEND, principal="ops"))
    with pytest.raises(InvalidRequestError, match="requires an actor"):
        await lw.governance.change(change(active, LifecycleAction.SUSPEND, actor=None))
    suspended = await lw.governance.change(
        change(active, LifecycleAction.SUSPEND, actor=None, principal="ops")
    )

    assert suspended.changed_by == "ops"
    trail = await lw.governance.audit_trail(AuditTrailRequest(scope=SCOPE, subject_id=active.id))
    assert (trail[-1].action, trail[-1].actor) == ("knowledge.suspended", "ops")


async def test_approval_rechecks_evidence(lw: LearnWeave, clock: Clock) -> None:
    pending = await pending_procedure(lw)
    clock.advance(days=3650)

    with pytest.raises(GovernanceError, match="no longer meets policy: evidence strength"):
        await lw.governance.review(review(pending, ReviewDecision.APPROVE))
    assert (await current(lw, pending.id)).status is KnowledgeStatus.PENDING_REVIEW


async def test_suspend_reactivate_and_retire(lw: LearnWeave, clock: Clock) -> None:
    active = await active_procedure(lw, clock, evidence=False)

    clock.advance(days=1)
    suspended = await lw.governance.change(change(active, LifecycleAction.SUSPEND))
    assert suspended.status is KnowledgeStatus.SUSPENDED
    clock.advance(days=1)
    reactivated = await lw.governance.change(change(suspended, LifecycleAction.REACTIVATE))
    assert reactivated.status is KnowledgeStatus.ACTIVE
    assert reactivated.temporal.last_validated_at == clock()
    assert reactivated.evidence.assessed_at == clock()
    clock.advance(days=1)
    retired = await lw.governance.change(change(reactivated, LifecycleAction.RETIRE))
    assert retired.status is KnowledgeStatus.RETIRED

    assert (await actions(lw, active.id))[-3:] == [
        "knowledge.suspended",
        "knowledge.active",
        "knowledge.retired",
    ]


async def test_revoke_suspended_knowledge(lw: LearnWeave, clock: Clock) -> None:
    active = await active_procedure(lw, clock, evidence=False)
    suspended = await lw.governance.change(change(active, LifecycleAction.SUSPEND))

    revoked = await lw.governance.change(change(suspended, LifecycleAction.REVOKE))

    assert revoked.status is KnowledgeStatus.REVOKED
    assert revoked.changed_by == "governor"


@pytest.mark.parametrize("action", list(LifecycleAction))
async def test_lifecycle_actions_are_refused_from_pending_review(
    lw: LearnWeave, action: LifecycleAction
) -> None:
    pending = await pending_procedure(lw)
    with pytest.raises(GovernanceError, match=f"cannot {action.value} knowledge that is pending"):
        await lw.governance.change(change(pending, action))


async def test_illegal_transitions_from_active_and_terminal_states(
    lw: LearnWeave, clock: Clock
) -> None:
    active = await active_procedure(lw, clock, evidence=False)
    for action in (LifecycleAction.ACTIVATE, LifecycleAction.REACTIVATE):
        with pytest.raises(GovernanceError, match="that is active"):
            await lw.governance.change(change(active, action))

    revoked = await lw.governance.change(change(active, LifecycleAction.REVOKE))
    for action in LifecycleAction:
        with pytest.raises(GovernanceError, match="that is revoked"):
            await lw.governance.change(change(revoked, action))


async def test_reactivation_requires_evidence_that_still_meets_policy(
    lw: LearnWeave, clock: Clock
) -> None:
    active = await active_procedure(lw, clock, evidence=False)
    suspended = await lw.governance.change(change(active, LifecycleAction.SUSPEND))
    clock.advance(days=3650)

    with pytest.raises(GovernanceError, match="cannot reactivate: evidence strength") as error:
        await lw.governance.change(change(suspended, LifecycleAction.REACTIVATE))
    assert "critical" not in str(error.value)


async def test_critical_contradiction_suspends_and_blocks_reactivation(
    lw: LearnWeave, clock: Clock
) -> None:
    active = await active_procedure(lw, clock)

    result = await lw.evidence.record(contradiction(clock(), active.id))
    assert result.reassessed == (active.id,)
    suspended = await current(lw, active.id)
    assert suspended.status is KnowledgeStatus.SUSPENDED
    assert suspended.evidence.critical_contradictions == 1

    with pytest.raises(GovernanceError, match="critical contradicting evidence"):
        await lw.governance.change(change(suspended, LifecycleAction.REACTIVATE))


async def test_critical_contradiction_blocks_automatic_activation(
    make: Factory, clock: Clock
) -> None:
    lw = await make(
        LearnWeaveConfig(
            governance=GovernanceConfig(
                policies=(
                    GovernancePolicy(
                        name="automatic",
                        min_evidence_strength=0,
                        min_confidence=0,
                        min_independent_sources=1,
                        require_human_review=False,
                        auto_activate=True,
                    ),
                )
            )
        )
    )
    counterexample = contradiction(clock(), "ticket-1").evidence[0]
    artifact = await propose(lw, clock(), evidence=(support(clock()), counterexample))

    assert artifact.status is KnowledgeStatus.ASSESSED
    assert "critical contradicting evidence" in artifact.status_reason


async def test_explicit_activation_rechecks_evidence_after_approval(
    lw: LearnWeave, clock: Clock
) -> None:
    pending = await pending_procedure(lw)
    validated = await lw.governance.review(review(pending, ReviewDecision.APPROVE, activate=False))
    clock.advance(days=3650)

    with pytest.raises(GovernanceError, match="cannot activate: evidence strength"):
        await lw.governance.change(change(validated, LifecycleAction.ACTIVATE))

    assert await current(lw, validated.id) == validated


async def test_supersession_links_both_artifacts(lw: LearnWeave, clock: Clock) -> None:
    old = await active_procedure(lw, clock, evidence=False)
    replacement = await approve(lw, await propose(lw, clock()))
    clock.advance(hours=1)

    superseded = await lw.governance.supersede(
        SupersedeKnowledgeRequest(
            scope=SCOPE,
            artifact_id=old.id,
            replacement_id=replacement.id,
            actor="governor",
            reason="new runbook",
        )
    )

    assert superseded.status is KnowledgeStatus.SUPERSEDED
    assert superseded.superseded_by == replacement.id
    successor = await current(lw, replacement.id)
    assert successor.supersedes == old.id
    assert successor.status is KnowledgeStatus.ACTIVE
    assert (await actions(lw, old.id))[-1] == "knowledge.superseded"
    assert (await actions(lw, replacement.id))[-1] == "knowledge.supersedes"


async def test_supersession_requires_usable_replacement_and_supersedable_knowledge(
    lw: LearnWeave, clock: Clock
) -> None:
    pending = await pending_procedure(lw)
    proposal = await propose(lw, clock())

    def request(artifact: KnowledgeArtifact, replacement: KnowledgeArtifact) -> Any:
        return SupersedeKnowledgeRequest(
            scope=SCOPE,
            artifact_id=artifact.id,
            replacement_id=replacement.id,
            actor="governor",
            reason="replace",
        )

    with pytest.raises(GovernanceError, match="replacement must be validated or active"):
        await lw.governance.supersede(request(pending, proposal))
    replacement = await approve(lw, proposal)
    with pytest.raises(GovernanceError, match="pending_review cannot be superseded"):
        await lw.governance.supersede(request(pending, replacement))
    with pytest.raises(ValidationError, match="cannot supersede itself"):
        request(pending, pending)


def supersede(old: KnowledgeArtifact, replacement: KnowledgeArtifact) -> SupersedeKnowledgeRequest:
    return SupersedeKnowledgeRequest(
        scope=SCOPE,
        artifact_id=old.id,
        replacement_id=replacement.id,
        actor="governor",
        reason="replace",
    )


async def two_active(lw: LearnWeave, clock: Clock) -> tuple[KnowledgeArtifact, KnowledgeArtifact]:
    old = await active_procedure(lw, clock, evidence=False)
    return old, await approve(lw, await propose(lw, clock()))


async def test_supersession_retries_are_idempotent(lw: LearnWeave, clock: Clock) -> None:
    old, replacement = await two_active(lw, clock)
    first = await lw.governance.supersede(supersede(old, replacement))
    trail = await actions(lw, old.id)

    again = await lw.governance.supersede(supersede(old, replacement))

    assert again == first
    assert await actions(lw, old.id) == trail
    assert (await current(lw, replacement.id)).version == replacement.version + 1


async def test_a_failed_supersession_changes_neither_artifact(
    lw: LearnWeave, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, replacement = await two_active(lw, clock)
    store = lw._store
    commit = store.commit

    async def failing(operations: Any) -> None:
        raise RuntimeError("storage unavailable")

    monkeypatch.setattr(store, "commit", failing)
    with pytest.raises(RuntimeError):
        await lw.governance.supersede(supersede(old, replacement))
    monkeypatch.setattr(store, "commit", commit)

    assert await current(lw, old.id) == old
    assert await current(lw, replacement.id) == replacement
    superseded = await lw.governance.supersede(supersede(old, replacement))
    assert superseded.superseded_by == replacement.id
    assert (await current(lw, replacement.id)).supersedes == old.id


async def test_a_concurrent_replacement_change_aborts_the_supersession(
    lw: LearnWeave, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, replacement = await two_active(lw, clock)
    store = lw._store
    commit = store.commit

    async def interleaved(operations: Any) -> None:
        monkeypatch.setattr(store, "commit", commit)
        await lw.governance.change(change(replacement, LifecycleAction.SUSPEND))
        await commit(operations)

    monkeypatch.setattr(store, "commit", interleaved)
    with pytest.raises(ConflictError):
        await lw.governance.supersede(supersede(old, replacement))

    assert await current(lw, old.id) == old
    changed = await current(lw, replacement.id)
    assert (changed.status, changed.supersedes) == (KnowledgeStatus.SUSPENDED, None)


async def test_concurrent_supersessions_link_exactly_one_replacement(
    lw: LearnWeave, clock: Clock
) -> None:
    old, first = await two_active(lw, clock)
    second = await approve(lw, await propose(lw, clock(), claim="Rotate keys ten days early"))

    results = await asyncio.gather(
        lw.governance.supersede(supersede(old, first)),
        lw.governance.supersede(supersede(old, second)),
        return_exceptions=True,
    )

    (winner,) = [result for result in results if not isinstance(result, BaseException)]
    (loser,) = [result for result in results if isinstance(result, BaseException)]
    assert isinstance(loser, ConflictError | GovernanceError)
    assert isinstance(winner, KnowledgeArtifact)
    linked = {first.id: first, second.id: second}
    assert winner.superseded_by in linked
    assert (await current(lw, winner.superseded_by)).supersedes == old.id
    (other,) = set(linked) - {winner.superseded_by}
    assert (await current(lw, other)).supersedes is None
    with pytest.raises(GovernanceError, match="already superseded by"):
        await lw.governance.supersede(supersede(old, linked[other]))


async def test_supersession_refuses_inconsistent_relationships(
    lw: LearnWeave, clock: Clock
) -> None:
    old, replacement = await two_active(lw, clock)
    third = await approve(lw, await propose(lw, clock(), claim="Rotate keys ten days early"))
    ledger = lw.knowledge._consumption._ledger
    await lw.governance.supersede(supersede(old, replacement))
    replacement = await current(lw, replacement.id)

    with pytest.raises(GovernanceError, match=f"already supersedes {old.id}"):
        await lw.governance.supersede(supersede(third, replacement))
    with pytest.raises(NotFoundError):
        await lw.governance.supersede(
            SupersedeKnowledgeRequest(
                scope=OTHER_SCOPE,
                artifact_id=third.id,
                replacement_id=replacement.id,
                actor="governor",
                reason="replace",
            )
        )
    # Relationships written outside supersession, for example by an import, are still checked.
    fourth = await approve(lw, await propose(lw, clock(), claim="Rotate keys a month early"))
    third = await ledger.write(
        third.evolve(supersedes=fourth.id), third, action="test.linked", actor="test"
    )
    with pytest.raises(GovernanceError, match="would form a cycle"):
        await lw.governance.supersede(supersede(third, fourth))


async def test_cycle_checks_stop_at_loops_and_missing_links(lw: LearnWeave, clock: Clock) -> None:
    old, replacement = await two_active(lw, clock)
    third = await approve(lw, await propose(lw, clock(), claim="Rotate keys ten days early"))
    ledger = lw.knowledge._consumption._ledger
    await ledger.write(old.evolve(supersedes=third.id), old, action="test.linked", actor="test")
    await ledger.write(third.evolve(supersedes=old.id), third, action="test.linked", actor="test")
    looped = await current(lw, old.id)

    superseded = await lw.governance.supersede(supersede(looped, replacement))
    assert superseded.superseded_by == replacement.id

    dangling = await ledger.write(
        replacement.evolve(supersedes="kn_missing"),
        await current(lw, replacement.id),
        action="test.linked",
        actor="test",
    )
    newest = await approve(lw, await propose(lw, clock(), claim="Rotate keys a month early"))
    assert (await lw.governance.supersede(supersede(dangling, newest))).superseded_by == newest.id


def test_policy_selection_by_type_namespace_and_risk() -> None:
    declarative = GovernancePolicy(
        name="facts", knowledge_types=frozenset({KnowledgeType.DECLARATIVE})
    )
    payments = GovernancePolicy(name="payments", namespaces=frozenset({"payments"}))
    critical = GovernancePolicy(name="critical", min_risk=RiskLevel.CRITICAL)
    default = GovernancePolicy(name="default")
    config = GovernanceConfig(policies=(declarative, payments, critical, default))

    assert config.policy_for(KnowledgeType.DECLARATIVE, "ops", RiskLevel.LOW) is declarative
    assert config.policy_for(KnowledgeType.TOOL, "payments", RiskLevel.LOW) is payments
    assert config.policy_for(KnowledgeType.TOOL, "ops", RiskLevel.CRITICAL) is critical
    assert config.policy_for(KnowledgeType.TOOL, "ops", RiskLevel.HIGH) is default


async def test_policy_routes_proposals_by_type_risk_and_volatility(
    make: Factory, clock: Clock
) -> None:
    lw = await make(
        LearnWeaveConfig(
            governance=GovernanceConfig(
                policies=(
                    GovernancePolicy(
                        name="facts",
                        knowledge_types=frozenset({KnowledgeType.DECLARATIVE}),
                        require_human_review=False,
                        auto_activate=True,
                    ),
                    GovernancePolicy(
                        name="strict", min_risk=RiskLevel.HIGH, min_independent_sources=5
                    ),
                    GovernancePolicy(name="lenient", require_human_review=False),
                )
            )
        )
    )
    now = clock()
    fact = await propose(
        lw, now, claim="Keys expire after 90 days", knowledge_type=KnowledgeType.DECLARATIVE
    )
    risky = await propose(lw, now, claim="Rotate root keys", risk=RiskLevel.HIGH)
    routine = await propose(lw, now, claim="Rotate test keys")
    unconvincing = await propose(
        lw,
        now,
        claim="Rotate keys weekly",
        evidence=(support(now, successes=10, summary="weekly"),),
    )
    old = now - timedelta(days=200)
    volatile = await propose(
        lw, now, claim="Use region A", volatility=Volatility.VOLATILE, evidence=(support(old),)
    )
    stable = await propose(
        lw, now, claim="Use region B", volatility=Volatility.STABLE, evidence=(support(old),)
    )

    assert (fact.status, fact.policy) == (KnowledgeStatus.ACTIVE, "facts")
    assert fact.temporal.last_validated_at == now
    assert (risky.status, risky.policy) == (KnowledgeStatus.ASSESSED, "strict")
    assert risky.status_reason == "3 independent sources; policy requires 5"
    assert (routine.status, routine.policy) == (KnowledgeStatus.VALIDATED, "lenient")
    assert unconvincing.status is KnowledgeStatus.ASSESSED
    assert unconvincing.status_reason.startswith("confidence")
    assert volatile.status is KnowledgeStatus.ASSESSED
    assert volatile.status_reason.startswith("evidence strength")
    assert stable.status is KnowledgeStatus.VALIDATED


async def test_assessor_counts_only_the_pattern_analysis_it_was_built_from(clock: Clock) -> None:
    repository = InMemoryRepository()
    await repository.initialize()
    config = LearnWeaveConfig()
    runtime = Runtime(
        config=config,
        store=Store(repository),
        clock=clock,
        caller=ExternalCaller(config.limits),
        access_policy=AllowAllPolicy(),
        event_sink=None,
    )
    now = clock()
    analysis = provenance(ANALYSIS_SOURCE, SourceKind.LEARNWEAVE)
    records = [
        Evidence.from_input(evidence_id, SCOPE, item, now)
        for evidence_id, item in [
            ("pat-1@v1:analysis", support(now, subject="pat-1", summary="v1", provenance=analysis)),
            ("pat-1@v2:analysis", support(now, subject="pat-1", summary="v2", provenance=analysis)),
            ("human", support(now, subject="pat-1", summary="drill")),
            ("ticket", support(now, subject="ticket-9", summary="ticket")),
            ("about-kn", support(now, subject="kn-1", summary="direct")),
        ]
    ]
    await runtime.store.commit([Store.insert(record) for record in records])
    assessor = Assessor(runtime)

    found = await assessor.evidence(
        SCOPE,
        artifact_id="kn-other",
        pattern_refs=("pat-1@v2",),
        evidence_ids=("pat-1@v2:analysis", "ticket", "missing"),
    )
    assert [e.id for e in found] == ["human", "pat-1@v2:analysis", "ticket"]

    with_artifact = await assessor.evidence(
        SCOPE, artifact_id="kn-1", pattern_refs=("pat-1@v2",), evidence_ids=()
    )
    assert [e.id for e in with_artifact] == ["about-kn", "human"]

    check = assessor.check(
        found,
        knowledge_type=KnowledgeType.PROCEDURAL,
        scope=SCOPE,
        risk=RiskLevel.LOW,
        volatility=Volatility.MODERATE,
    )
    assert check.met
    assert not check.critical_contradiction
    assert check.policy.name == "default"
    await repository.close()


async def test_review_summary_without_a_model(lw: LearnWeave) -> None:
    pending = await pending_procedure(lw)
    summary = await lw.governance.review_summary(
        ReviewSummaryRequest(scope=SCOPE, artifact_id=pending.id)
    )
    assert summary.fallback_reason == "no model provider is configured"
    assert summary.model is None
    assert summary.policy_failures == ()
    assert (await current(lw, pending.id)).version == pending.version


async def test_review_summary_with_a_model(
    assisted: LearnWeave, provider: ScriptedProvider
) -> None:
    pending = await pending_procedure(assisted)
    provider.script("review_summary", {"summary": "Reliable retry procedure.", "concerns": []})

    summary = await assisted.governance.review_summary(
        ReviewSummaryRequest(scope=SCOPE, artifact_id=pending.id)
    )

    assert summary.summary == "Reliable retry procedure."
    assert summary.model is not None
    assert (await current(assisted, pending.id)).status is KnowledgeStatus.PENDING_REVIEW


async def test_reviewers_can_declare_dependencies_when_approving(
    lw: LearnWeave, clock: Clock
) -> None:
    pending = await propose(lw, clock(), dependencies={"tool_version": "1.0"})
    assert pending.status is KnowledgeStatus.PENDING_REVIEW

    with pytest.raises(ValidationError, match="only be declared when approving"):
        review(pending, ReviewDecision.REJECT, dependencies={"api": "v2"})

    approved = await lw.governance.review(
        review(pending, ReviewDecision.APPROVE, dependencies={"api": "v2"})
    )
    assert approved.dependencies == {"api": "v2"}


async def test_approval_keeps_declared_dependencies_by_default(
    lw: LearnWeave, clock: Clock
) -> None:
    pending = await propose(lw, clock(), dependencies={"tool_version": "1.0"})

    approved = await lw.governance.review(review(pending, ReviewDecision.APPROVE))

    assert approved.dependencies == {"tool_version": "1.0"}


async def test_approval_refuses_knowledge_whose_source_pattern_was_retired(
    lw: LearnWeave,
) -> None:
    pending = await pending_procedure(lw)
    await lw.patterns.retire(
        RetirePatternRequest(
            scope=SCOPE,
            pattern_id=pending.source_pattern_ids[0].split("@")[0],
            reason="obsolete",
            actor="sre",
        )
    )

    with pytest.raises(GovernanceError, match="source pattern no longer supports"):
        await lw.governance.review(review(pending, ReviewDecision.APPROVE))


async def test_activation_refuses_knowledge_whose_source_pattern_was_retired(
    lw: LearnWeave,
) -> None:
    pending = await pending_procedure(lw)
    validated = await lw.governance.review(review(pending, ReviewDecision.APPROVE, activate=False))
    await lw.patterns.retire(
        RetirePatternRequest(
            scope=SCOPE,
            pattern_id=pending.source_pattern_ids[0].split("@")[0],
            reason="obsolete",
            actor="sre",
        )
    )

    with pytest.raises(GovernanceError, match="source pattern no longer supports"):
        await lw.governance.change(change(validated, LifecycleAction.ACTIVATE))


async def test_approval_refuses_a_contradiction_found_by_the_final_check(
    lw: LearnWeave, monkeypatch: pytest.MonkeyPatch
) -> None:
    pending = await pending_procedure(lw)
    check_artifact = Assessor.check_artifact

    async def contradicted(self: Assessor, artifact: KnowledgeArtifact) -> PolicyCheck:
        check = await check_artifact(self, artifact)
        critical = check.assessment.model_copy(update={"critical_contradictions": 1})
        return dataclasses.replace(check, assessment=critical)

    monkeypatch.setattr(Assessor, "check_artifact", contradicted)

    with pytest.raises(GovernanceError, match="critical contradicting evidence"):
        await lw.governance.review(review(pending, ReviewDecision.APPROVE))


async def test_approval_refuses_knowledge_whose_source_experience_was_corrected(
    lw: LearnWeave, clock: Clock
) -> None:
    ingested = await lw.experiences.ingest(
        IngestExperiencesRequest(scope=SCOPE, experiences=(recovery(1),))
    )
    (source,) = ingested.items
    pending = await propose(lw, clock(), experience_ids=(source.experience_id,))
    replacement = recovery(1).evolve(steps=("retry",))
    await lw.experiences.correct(
        CorrectExperienceRequest(
            scope=SCOPE,
            experience_id=source.experience_id,
            replacement=replacement,
            reason="wrong wait",
        )
    )

    with pytest.raises(GovernanceError, match="source experience was corrected"):
        await lw.governance.review(review(await current(lw, pending.id), ReviewDecision.APPROVE))
