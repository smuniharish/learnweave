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
    SourceKind,
    Text,
)
from learnweave.core.runtime import Action, AuditEvent
from learnweave.errors import ConflictError, GovernanceError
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

    Attributes:
        scope: Scope of the knowledge.
        artifact_id: Knowledge reviewed.
        expected_version: Version the reviewer saw; the decision fails if it changed.
        decision: Review decision.
        reviewer: Reviewer identity.
        reviewer_kind: Kind of reviewer; models cannot review.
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
    reviewer: Identifier
    reviewer_kind: SourceKind = SourceKind.HUMAN
    reason: Text
    activate: bool = True
    dependencies: Context | None = None

    @model_validator(mode="after")
    def _valid(self) -> Self:
        if self.reviewer_kind is SourceKind.MODEL:
            raise ValueError("a model cannot review knowledge")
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
        actor: Who makes the change.
        reason: Justification recorded in the audit trail.
        expected_version: Version the change is based on, if known.
    """

    scope: Scope
    artifact_id: Identifier
    action: LifecycleAction
    actor: Identifier
    reason: Text
    expected_version: Annotated[int, Field(ge=1)] | None = None


class SupersedeKnowledgeRequest(Request):
    """Replace knowledge with a newer artifact; both histories are preserved."""

    scope: Scope
    artifact_id: Identifier
    replacement_id: Identifier
    actor: Identifier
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
            ConflictError: The knowledge changed since the reviewer saw it.
            GovernanceError: The knowledge is not pending review, or its
                evidence no longer meets policy.
        """
        await self._runtime.authorize(
            request.principal, request.scope, Action.GOVERN, "governance.review"
        )
        current = await self._current(request.scope, request.artifact_id, request.expected_version)
        if current.status is not KnowledgeStatus.PENDING_REVIEW:
            raise GovernanceError(f"knowledge is {current.status.value}, not pending review")
        actor = request.reviewer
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
        if not check.met:
            raise GovernanceError(
                "the evidence no longer meets policy: " + "; ".join(check.failures)
            )
        from learnweave.temporal.assessment import schedule

        validated = await self._ledger.write(
            current.evolve(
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
            ),
            current,
            action="knowledge.approved",
            actor=actor,
            reason=request.reason,
        )
        if not request.activate:
            return validated
        return await self._ledger.write(
            validated.evolve(status=KnowledgeStatus.ACTIVE, status_reason=request.reason),
            validated,
            action="knowledge.activated",
            actor=actor,
            reason=request.reason,
        )

    async def change(self, request: ChangeLifecycleRequest) -> KnowledgeArtifact:
        """Apply a lifecycle action.

        Reactivation re-checks the evidence and refuses knowledge with
        critical contradictions.

        Raises:
            GovernanceError: The action is not permitted from the current
                status, or reactivation is not supported by the evidence.
        """
        await self._runtime.authorize(
            request.principal, request.scope, Action.GOVERN, "governance.change"
        )
        current = await self._current(request.scope, request.artifact_id, request.expected_version)
        sources, target = _TARGETS[request.action]
        if current.status not in sources:
            raise GovernanceError(
                f"cannot {request.action.value} knowledge that is {current.status.value}"
            )
        changes: dict[str, object] = {"status": target, "status_reason": request.reason}
        if request.action is LifecycleAction.REACTIVATE:
            check = await self._assessor.check_artifact(current)
            if not check.met or check.critical_contradiction:
                problems = [*check.failures]
                if check.critical_contradiction:
                    problems.append("critical contradicting evidence")
                raise GovernanceError("cannot reactivate: " + "; ".join(problems))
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
            actor=request.actor,
            reason=request.reason,
        )

    async def supersede(self, request: SupersedeKnowledgeRequest) -> KnowledgeArtifact:
        """Mark knowledge superseded by a validated or active replacement.

        Raises:
            GovernanceError: The replacement is not usable or the knowledge
                cannot be superseded from its status.
        """
        await self._runtime.authorize(
            request.principal, request.scope, Action.GOVERN, "governance.supersede"
        )
        current = await self._ledger.require(request.scope, request.artifact_id)
        replacement = await self._ledger.require(request.scope, request.replacement_id)
        if replacement.status not in {KnowledgeStatus.VALIDATED, KnowledgeStatus.ACTIVE}:
            raise GovernanceError("the replacement must be validated or active")
        if current.status not in {KnowledgeStatus.ACTIVE, KnowledgeStatus.SUSPENDED}:
            raise GovernanceError(f"knowledge that is {current.status.value} cannot be superseded")
        superseded = await self._ledger.write(
            current.evolve(
                status=KnowledgeStatus.SUPERSEDED,
                status_reason=request.reason,
                superseded_by=replacement.id,
            ),
            current,
            action="knowledge.superseded",
            actor=request.actor,
            reason=request.reason,
        )
        await self._ledger.write(
            replacement.evolve(supersedes=current.id),
            replacement,
            action="knowledge.supersedes",
            actor=request.actor,
            reason=request.reason,
        )
        return superseded

    async def audit_trail(self, request: AuditTrailRequest) -> tuple[AuditEvent, ...]:
        """Return the audit events of a subject, oldest first."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "governance.audit_trail"
        )
        events = await self._runtime.store.find(
            AuditEvent, request.scope, field="subject", value=request.subject_id
        )
        events.sort(key=lambda event: (event.at, event.id))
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
