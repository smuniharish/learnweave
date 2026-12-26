"""Knowledge Governance: review, approval, lifecycle changes, supersession and audit."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Self

from pydantic import Field, model_validator

from learnweave.core.models import (
    Context,
    FrozenModel,
    Identifier,
    ModelProvenance,
    Request,
    Scope,
    Text,
)
from learnweave.core.runtime import Action, AuditEvent
from learnweave.errors import (
    AccessDeniedError,
    ConflictError,
    GovernanceError,
    InvalidRequestError,
)
from learnweave.knowledge.ledger import Chain, Transition
from learnweave.knowledge.types import KnowledgeStatus

if TYPE_CHECKING:
    from learnweave.core.runtime import Runtime
    from learnweave.governance.policy import Assessor
    from learnweave.integrations.assistant import ModelAssistant
    from learnweave.knowledge.ledger import KnowledgeLedger
    from learnweave.knowledge.models import KnowledgeArtifact


class ReviewDecision(StrEnum):
    """Decision of a human reviewer."""

    APPROVE = "approve"
    REJECT = "reject"
    RETURN = "return"
    """Send back to assessment, for example to gather more evidence."""


class ReviewKnowledgeRequest(Request):
    """Record a human review decision on knowledge pending review.

    The reviewer is the authenticated ``principal``: the access policy must
    identify it as a human. A reviewer name in the request body would be an
    unverifiable claim, so there is none; agents, automations and models
    cannot review.

    Attributes:
        scope: Scope of the knowledge.
        artifact_id: Knowledge reviewed.
        expected_version: Version the reviewer saw; the decision fails if it changed.
        decision: Review decision.
        reason: Justification recorded in the audit trail.
        activate: Activate approved knowledge immediately.
        dependencies: Environment attributes the approved knowledge depends
            on, such as tool or API versions, replacing any it declared.
            Change-triggered reassessment uses them. Only valid with approval.
    """

    scope: Scope
    artifact_id: Identifier
    expected_version: Annotated[int, Field(ge=1)]
    decision: ReviewDecision
    reason: Text
    activate: bool = True
    dependencies: Context | None = None

    @model_validator(mode="after")
    def _valid(self) -> Self:
        if self.dependencies is not None and self.decision is not ReviewDecision.APPROVE:
            raise ValueError("dependencies can only be declared when approving")
        return self


class LifecycleAction(StrEnum):
    """Lifecycle changes a governor can make."""

    ACTIVATE = "activate"
    SUSPEND = "suspend"
    REACTIVATE = "reactivate"
    RETIRE = "retire"
    REVOKE = "revoke"


_TARGETS: dict[LifecycleAction, tuple[frozenset[KnowledgeStatus], KnowledgeStatus]] = {
    LifecycleAction.ACTIVATE: (frozenset({KnowledgeStatus.VALIDATED}), KnowledgeStatus.ACTIVE),
    LifecycleAction.SUSPEND: (
        frozenset({KnowledgeStatus.VALIDATED, KnowledgeStatus.ACTIVE}),
        KnowledgeStatus.SUSPENDED,
    ),
    LifecycleAction.REACTIVATE: (frozenset({KnowledgeStatus.SUSPENDED}), KnowledgeStatus.ACTIVE),
    LifecycleAction.RETIRE: (
        frozenset({KnowledgeStatus.VALIDATED, KnowledgeStatus.ACTIVE, KnowledgeStatus.SUSPENDED}),
        KnowledgeStatus.RETIRED,
    ),
    LifecycleAction.REVOKE: (
        frozenset({KnowledgeStatus.VALIDATED, KnowledgeStatus.ACTIVE, KnowledgeStatus.SUSPENDED}),
        KnowledgeStatus.REVOKED,
    ),
}


class ChangeLifecycleRequest(Request):
    """Activate, suspend, reactivate, retire or revoke knowledge.

    Attributes:
        scope: Scope of the knowledge.
        artifact_id: Knowledge to change.
        action: Lifecycle action.
        actor: Who makes the change. Defaults to the authenticated
            ``principal`` and must match it when both are given.
        reason: Justification recorded in the audit trail.
        expected_version: Version the change is based on, if known.
    """

    scope: Scope
    artifact_id: Identifier
    action: LifecycleAction
    actor: Identifier | None = None
    reason: Text
    expected_version: Annotated[int, Field(ge=1)] | None = None


class SupersedeKnowledgeRequest(Request):
    """Replace knowledge with a newer artifact; both histories are preserved.

    Attributes:
        scope: Scope of both artifacts; a replacement in another scope is
            not found.
        artifact_id: Knowledge being replaced.
        replacement_id: Validated or active knowledge replacing it.
        actor: Who makes the change. Defaults to the authenticated
            ``principal`` and must match it when both are given.
        reason: Justification recorded in the audit trail.
    """

    scope: Scope
    artifact_id: Identifier
    replacement_id: Identifier
    actor: Identifier | None = None
    reason: Text

    @model_validator(mode="after")
    def _different(self) -> Self:
        if self.artifact_id == self.replacement_id:
            raise ValueError("knowledge cannot supersede itself")
        return self


class ReviewQueueRequest(Request):
    """List knowledge waiting for human review."""

    scope: Scope
    limit: Annotated[int, Field(ge=1, le=10_000)] = 100


class AuditTrailRequest(Request):
    """Fetch the audit trail of a subject, such as a knowledge artifact."""

    scope: Scope
    subject_id: Identifier
    limit: Annotated[int, Field(ge=1, le=10_000)] = 500


class ReviewSummaryRequest(Request):
    """Prepare a summary that helps a reviewer decide."""

    scope: Scope
    artifact_id: Identifier


class ReviewSummary(FrozenModel):
    """Reviewer-facing summary; informational only, never a decision.

    Attributes:
        artifact_id: Knowledge summarised.
        version: Version summarised.
        summary: Summary text.
        concerns: Points a reviewer should check.
        policy_failures: Evidence requirements not met.
        model: Model step details; ``None`` for the deterministic summary.
        fallback_reason: Why the deterministic summary was used.
    """

    artifact_id: str
    version: int
    summary: str
    concerns: tuple[str, ...] = ()
    policy_failures: tuple[str, ...] = ()
    model: ModelProvenance | None = None
    fallback_reason: str | None = None


class GovernanceService:
    """Knowledge Governance domain."""

    def __init__(
        self,
        runtime: Runtime,
        ledger: KnowledgeLedger,
        assessor: Assessor,
        assistant: ModelAssistant | None,
    ) -> None:
        self._runtime = runtime
        self._ledger = ledger
        self._assessor = assessor
        self._assistant = assistant

    async def review_queue(self, request: ReviewQueueRequest) -> tuple[KnowledgeArtifact, ...]:
        """Return knowledge pending review, oldest change first."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "governance.review_queue"
        )
        pending = await self._ledger.find(
            request.scope, field="status", value=KnowledgeStatus.PENDING_REVIEW.value
        )
        pending.sort(key=lambda artifact: (artifact.temporal.recorded_at, artifact.id))
        return tuple(pending[: request.limit])

    async def review(self, request: ReviewKnowledgeRequest) -> KnowledgeArtifact:
        """Apply a human review decision.

        Approval re-checks the current evidence against policy; a reviewer
        cannot approve knowledge whose evidence no longer meets it.

        Raises:
            AccessDeniedError: The principal lacks governance permission or
                is not an authenticated human.
            ConflictError: The knowledge changed since the reviewer saw it.
            GovernanceError: The knowledge is not pending review, or its
                evidence no longer meets policy.
        """
        await self._runtime.authorize(
            request.principal, request.scope, Action.GOVERN, "governance.review"
        )
        actor = await self._runtime.human(request.principal, "governance.review")
        current = await self._current(request.scope, request.artifact_id, request.expected_version)
        if current.status is not KnowledgeStatus.PENDING_REVIEW:
            raise GovernanceError(f"knowledge is {current.status.value}, not pending review")
        if request.decision is ReviewDecision.REJECT:
            return await self._ledger.write(
                current.evolve(status=KnowledgeStatus.REJECTED, status_reason=request.reason),
                current,
                action="knowledge.rejected",
                actor=actor,
                reason=request.reason,
            )
        if request.decision is ReviewDecision.RETURN:
            return await self._ledger.write(
                current.evolve(status=KnowledgeStatus.ASSESSED, status_reason=request.reason),
                current,
                action="knowledge.returned",
                actor=actor,
                reason=request.reason,
            )
        check = await self._assessor.check_artifact(current)
        if not check.met or check.critical_contradiction:
            problems = [*check.failures]
            if check.critical_contradiction:
                problems.append("critical contradicting evidence")
            raise GovernanceError("the evidence no longer meets policy: " + "; ".join(problems))
        if blocker := await self._ledger.source_blocker(current):
            raise GovernanceError(blocker)
        from learnweave.temporal.assessment import schedule

        validated = current.evolve(
            status=KnowledgeStatus.VALIDATED,
            status_reason=request.reason,
            evidence=check.assessment,
            confidence=check.confidence,
            temporal=schedule(
                self._runtime.config.temporal,
                current,
                now=self._runtime.clock(),
            ),
            dependencies=current.dependencies
            if request.dependencies is None
            else request.dependencies,
        )
        transitions = [Transition(validated, "knowledge.approved", request.reason)]
        if request.activate:
            transitions.append(
                Transition(
                    validated.evolve(status=KnowledgeStatus.ACTIVE),
                    "knowledge.activated",
                    request.reason,
                )
            )
        (stored,) = await self._ledger.commit([Chain(current, tuple(transitions))], actor=actor)
        return stored[-1]

    async def change(self, request: ChangeLifecycleRequest) -> KnowledgeArtifact:
        """Apply a lifecycle action.

        Activation and reactivation re-check the evidence and refuse
        knowledge with critical contradictions.

        Raises:
            GovernanceError: The action is not permitted from the current
                status, or moving to active is not supported by the evidence.
        """
        await self._runtime.authorize(
            request.principal, request.scope, Action.GOVERN, "governance.change"
        )
        actor = _actor(request.principal, request.actor, "governance.change")
        current = await self._current(request.scope, request.artifact_id, request.expected_version)
        sources, target = _TARGETS[request.action]
        if current.status not in sources:
            raise GovernanceError(
                f"cannot {request.action.value} knowledge that is {current.status.value}"
            )
        changes: dict[str, object] = {"status": target, "status_reason": request.reason}
        if target is KnowledgeStatus.ACTIVE:
            check = await self._assessor.check_artifact(current)
            if not check.met or check.critical_contradiction:
                problems = [*check.failures]
                if check.critical_contradiction:
                    problems.append("critical contradicting evidence")
                raise GovernanceError(f"cannot {request.action.value}: " + "; ".join(problems))
            if blocker := await self._ledger.source_blocker(current):
                raise GovernanceError(blocker)
            from learnweave.temporal.assessment import schedule

            changes |= {
                "evidence": check.assessment,
                "confidence": check.confidence,
                "temporal": schedule(
                    self._runtime.config.temporal,
                    current,
                    now=self._runtime.clock(),
                ),
            }
        return await self._ledger.write(
            current.evolve(**changes),
            current,
            action=f"knowledge.{target.value}",
            actor=actor,
            reason=request.reason,
        )

    async def supersede(self, request: SupersedeKnowledgeRequest) -> KnowledgeArtifact:
        """Mark knowledge superseded by a validated or active replacement.

        Both artifacts, their version snapshots and audit events commit in
        one transaction against the versions read, so a failure or a
        concurrent change leaves neither half of the relationship behind.
        Repeating a completed supersession returns the superseded knowledge.

        Raises:
            AccessDeniedError: ``actor`` differs from the authenticated principal.
            ConflictError: Either artifact changed concurrently.
            GovernanceError: The replacement is not usable or already
                replaces other knowledge, the knowledge cannot be superseded
                from its status, or the supersession would form a cycle.
        """
        await self._runtime.authorize(
            request.principal, request.scope, Action.GOVERN, "governance.supersede"
        )
        actor = _actor(request.principal, request.actor, "governance.supersede")
        current = await self._ledger.require(request.scope, request.artifact_id)
        replacement = await self._ledger.require(request.scope, request.replacement_id)
        if current.status is KnowledgeStatus.SUPERSEDED:
            if current.superseded_by == replacement.id:
                return current
            raise GovernanceError(f"the knowledge is already superseded by {current.superseded_by}")
        if replacement.status not in {KnowledgeStatus.VALIDATED, KnowledgeStatus.ACTIVE}:
            raise GovernanceError("the replacement must be validated or active")
        if current.status not in {KnowledgeStatus.ACTIVE, KnowledgeStatus.SUSPENDED}:
            raise GovernanceError(f"knowledge that is {current.status.value} cannot be superseded")
        if replacement.supersedes not in {None, current.id}:
            raise GovernanceError(f"the replacement already supersedes {replacement.supersedes}")
        await self._reject_cycle(current, replacement.id)
        superseded = current.evolve(
            status=KnowledgeStatus.SUPERSEDED,
            status_reason=request.reason,
            superseded_by=replacement.id,
        )
        (stored, _) = await self._ledger.commit(
            [
                Chain(current, (Transition(superseded, "knowledge.superseded", request.reason),)),
                Chain(
                    replacement,
                    (
                        Transition(
                            replacement.evolve(supersedes=current.id),
                            "knowledge.supersedes",
                            request.reason,
                        ),
                    ),
                ),
            ],
            actor=actor,
        )
        return stored[-1]

    async def _reject_cycle(self, current: KnowledgeArtifact, replacement_id: str) -> None:
        """Refuse a replacement that ``current`` itself (transitively) replaced."""
        seen = {current.id}
        node: KnowledgeArtifact | None = current
        while node is not None and node.supersedes is not None:
            if node.supersedes == replacement_id:
                raise GovernanceError("the supersession would form a cycle")
            if node.supersedes in seen:
                break
            seen.add(node.supersedes)
            node = await self._ledger.get(current.scope, node.supersedes)

    async def audit_trail(self, request: AuditTrailRequest) -> tuple[AuditEvent, ...]:
        """Return the audit events of a subject, oldest first."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "governance.audit_trail"
        )
        events = await self._runtime.store.find(
            AuditEvent, request.scope, field="subject", value=request.subject_id
        )
        events.sort(key=lambda event: (event.at, event.sequence, event.id))
        return tuple(events[: request.limit])

    async def review_summary(self, request: ReviewSummaryRequest) -> ReviewSummary:
        """Summarise knowledge for a reviewer; the summary never changes its status."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "governance.review_summary"
        )
        artifact = await self._ledger.require(request.scope, request.artifact_id)
        check = await self._assessor.check_artifact(artifact)
        from learnweave.integrations.assistant import deterministic_review_summary

        if self._assistant is None:
            return deterministic_review_summary(
                artifact, check.failures, "no model provider is configured"
            )
        return await self._assistant.review_summary(artifact, check.failures)

    async def _current(
        self, scope: Scope, artifact_id: str, expected_version: int | None
    ) -> KnowledgeArtifact:
        current = await self._ledger.require(scope, artifact_id)
        if expected_version is not None and current.version != expected_version:
            raise ConflictError(
                f"knowledge is at version {current.version}, not {expected_version}; reload before deciding"
            )
        return current


def _actor(principal: str | None, declared: str | None, operation: str) -> str:
    """Return who performs an operation: the authenticated principal when known."""
    if principal is None:
        if declared is None:
            raise InvalidRequestError(
                f"{operation} requires an actor or an authenticated principal"
            )
        return declared
    if declared is not None and declared != principal:
        raise AccessDeniedError(f"{operation}: the actor must be the authenticated principal")
    return principal


__all__ = [
    "AuditTrailRequest",
    "ChangeLifecycleRequest",
    "GovernanceService",
    "LifecycleAction",
    "ReviewDecision",
    "ReviewKnowledgeRequest",
    "ReviewQueueRequest",
    "ReviewSummary",
    "ReviewSummaryRequest",
    "SupersedeKnowledgeRequest",
]
