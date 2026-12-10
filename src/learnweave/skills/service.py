"""Skill Management capability: promotion decisions and lifecycle synchronization.

LearnWeave decides *whether* knowledge becomes a skill and keeps the
provenance link. AGSkillManager, behind `SkillGateway`, performs every skill
operation. Lifecycle facts are recorded only after the gateway confirmed them.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import logging
import re
from typing import TYPE_CHECKING, Annotated

from pydantic import Field

from learnweave.core.models import (
    FrozenModel,
    Identifier,
    Request,
    Scope,
    fingerprint,
    stable_id,
)
from learnweave.core.runtime import Action
from learnweave.errors import (
    ClosedError,
    ConflictError,
    GovernanceError,
    IntegrationError,
    NotFoundError,
    OperationTimeoutError,
    OptionalDependencyError,
    SkillIntegrationError,
    SkillManagementDisabledError,
)
from learnweave.knowledge.types import KnowledgeStatus
from learnweave.repositories.base import Operation, Store
from learnweave.skills.eligibility import assess_eligibility, skill_outline
from learnweave.skills.models import (
    ApprovalState,
    OpportunityState,
    SkillAction,
    SkillEligibility,
    SkillLink,
    SkillOpportunity,
    SkillParagraph,
    SkillPromotionProposal,
    SyncStatus,
)
from learnweave.temporal.assessment import assess_freshness

if TYPE_CHECKING:
    from skill_manager import SkillManager

    from learnweave.core.runtime import Runtime
    from learnweave.evaluation.service import EvaluationService
    from learnweave.integrations.assistant import ModelAssistant
    from learnweave.knowledge.ledger import KnowledgeLedger
    from learnweave.knowledge.models import KnowledgeArtifact
    from learnweave.skills.gateway import SkillGateway

logger = logging.getLogger("learnweave")

_MISSING_DEPENDENCY = (
    "skill management is enabled but AGSkillManager is not installed; "
    "install 'learnweave[skills]' or set skills.enabled=False"
)
_LIVE_LIFECYCLES = frozenset({"PENDING_APPROVAL", "ACTIVE"})
_PUBLISHING = frozenset({SkillAction.REGISTER, SkillAction.APPROVE})
_WITHDRAWING = frozenset({SkillAction.REJECT, SkillAction.REMOVE})
_OPEN = frozenset({ApprovalState.PENDING_APPROVAL, ApprovalState.APPROVED})
_REMOVED = "REMOVED"
_MAX_NOTES = 50


class SkillCapabilityStatusRequest(Request):
    """Report whether skill management is enabled and available."""


class SkillCapabilityStatus(FrozenModel):
    """State of the skill management capability.

    Attributes:
        enabled: Whether configuration enables it.
        available: Whether a skill gateway can be used; ``False`` when
            AGSkillManager is not installed and no gateway was supplied.
        auto_promote: Whether learning runs promote eligible knowledge.
        require_proposal_approval: Whether proposals need a person.
    """

    enabled: bool
    available: bool
    auto_promote: bool
    require_proposal_approval: bool


class IdentifyOpportunitiesRequest(Request):
    """Assess active knowledge for promotion and record opportunities.

    Attributes:
        scope: Scope to assess.
        artifact_ids: Limit to these artifacts; all active knowledge when empty.
    """

    scope: Scope
    artifact_ids: Annotated[tuple[Identifier, ...], Field(max_length=1_000)] = ()


class ListOpportunitiesRequest(Request):
    """List recorded skill opportunities."""

    scope: Scope
    state: OpportunityState | None = None


class SkillEligibilityRequest(Request):
    """Assess the current version of knowledge for promotion without recording anything."""

    scope: Scope
    artifact_id: Identifier


class ProposeSkillRequest(Request):
    """Build a promotion proposal for the current version of knowledge.

    Proposing the same knowledge version again returns the existing proposal.

    Attributes:
        scope: Scope of the knowledge.
        artifact_id: Knowledge to promote.
        expected_version: Version the caller assessed; rejected if it moved on.
        name: Skill name override, lowercase words separated by hyphens.
        model_wording: Let the configured model draft name, purpose and
            description. Model-drafted proposals always need human approval.
        actor: Who proposes.
    """

    scope: Scope
    artifact_id: Identifier
    expected_version: Annotated[int, Field(ge=1)] | None = None
    name: Annotated[str, Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=64)] | None = None
    model_wording: bool = False
    actor: Identifier = "learnweave"


class DecideProposalRequest(Request):
    """Approve or reject a promotion proposal.

    The decision is made by the authenticated ``principal``, which the access
    policy must identify as a human; agents, automations and models cannot
    decide.

    Attributes:
        scope: Scope of the proposal.
        proposal_id: Proposal decided.
        approve: ``True`` to approve, ``False`` to reject.
        reason: Recorded reason.
    """

    scope: Scope
    proposal_id: Identifier
    approve: bool
    reason: SkillParagraph


class ListProposalsRequest(Request):
    """List promotion proposals."""

    scope: Scope
    approval: ApprovalState | None = None


class PromoteSkillRequest(Request):
    """Hand an approved proposal to the skill manager.

    Promotion is idempotent: repeating it continues or confirms the same skill.
    """

    scope: Scope
    proposal_id: Identifier


class PromotionResult(FrozenModel):
    """Outcome of a promotion.

    Attributes:
        proposal: The proposal promoted.
        link: Knowledge-to-skill link with the confirmed skill state.
        completed: Whether AGSkillManager confirmed every step; otherwise
            the link stays pending and reconciliation retries it.
    """

    proposal: SkillPromotionProposal
    link: SkillLink
    completed: bool


class ListSkillLinksRequest(Request):
    """List knowledge-to-skill links."""

    scope: Scope
    artifact_id: Identifier | None = None


class ReconcileSkillsRequest(Request):
    """Retry outstanding skill actions and verify links against the skill manager."""

    scope: Scope


class SkillReconcileReport(FrozenModel):
    """Result of skill reconciliation.

    Attributes:
        synced: Links confirmed or completed.
        failed: Links whose actions still fail.
        flagged: Links that need human attention.
    """

    synced: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
    flagged: tuple[str, ...] = ()


class AutoPromotionReport(FrozenModel):
    """Result of automatic promotion in a learning run.

    Attributes:
        opportunities: Eligible opportunities found.
        proposed: Proposals created or found.
        awaiting_approval: Proposals waiting for a person.
        promoted: Proposals AGSkillManager confirmed.
        failed: Proposals whose promotion is pending retry.
    """

    opportunities: int = 0
    proposed: tuple[str, ...] = ()
    awaiting_approval: tuple[str, ...] = ()
    promoted: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()


class SkillService:
    """Skill Management domain.

    Args:
        runtime: Shared services.
        ledger: Authoritative knowledge.
        evaluation: Operational effectiveness, used by eligibility.
        assistant: Optional model assistant for proposal wording.
        gateway: Skill gateway to use instead of the AGSkillManager adapter.
        manager: A configured AGSkillManager ``SkillManager`` for the adapter.
    """

    def __init__(
        self,
        runtime: Runtime,
        ledger: KnowledgeLedger,
        evaluation: EvaluationService,
        assistant: ModelAssistant | None,
        *,
        gateway: SkillGateway | None = None,
        manager: SkillManager | None = None,
    ) -> None:
        self._runtime = runtime
        self._ledger = ledger
        self._evaluation = evaluation
        self._assistant = assistant
        self._supplied = gateway
        self._manager = manager
        self._gateway_instance: SkillGateway | None = None
        self._closed = False
        self._lock = asyncio.Lock()

    @property
    def _config(self):
        return self._runtime.config.skills

    async def status(self, request: SkillCapabilityStatusRequest) -> SkillCapabilityStatus:
        """Report the capability state without importing AGSkillManager."""
        del request
        self._runtime.store.require_open()
        config = self._config
        available = config.enabled and (
            self._supplied is not None or importlib.util.find_spec("skill_manager") is not None
        )
        return SkillCapabilityStatus(
            enabled=config.enabled,
            available=available,
            auto_promote=config.auto_promote,
            require_proposal_approval=config.require_proposal_approval,
        )

    async def close(self) -> None:
        """Close the gateway this service started; no gateway starts afterwards.

        A gateway whose close fails stays registered, so calling `close`
        again retries it.
        """
        async with self._lock:
            self._closed = True
            gateway = self._gateway_instance
            if gateway is not None:
                await gateway.close()
                self._gateway_instance = None

    async def eligibility(self, request: SkillEligibilityRequest) -> SkillEligibility:
        """Assess whether the current version of knowledge qualifies for promotion."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "skills.eligibility"
        )
        return await self._assess(await self._ledger.require(request.scope, request.artifact_id))

    async def identify(self, request: IdentifyOpportunitiesRequest) -> list[SkillOpportunity]:
        """Assess active knowledge and record one opportunity per knowledge version.

        Raises:
            SkillManagementDisabledError: Skills are disabled and opportunities
                are not retained while disabled.
        """
        await self._runtime.authorize(
            request.principal, request.scope, Action.LEARN, "skills.identify"
        )
        self._require_tracking()
        if request.artifact_ids:
            artifacts = [
                await self._ledger.require(request.scope, artifact_id)
                for artifact_id in request.artifact_ids
            ]
        else:
            artifacts = await self._ledger.find(
                request.scope, field="status", value=KnowledgeStatus.ACTIVE.value
            )
        return [await self._record_opportunity(artifact) for artifact in artifacts]

    async def opportunities(self, request: ListOpportunitiesRequest) -> list[SkillOpportunity]:
        """List recorded opportunities."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "skills.opportunities"
        )
        if request.state is None:
            return await self._runtime.store.find(SkillOpportunity, request.scope)
        return await self._runtime.store.find(
            SkillOpportunity, request.scope, field="state", value=request.state.value
        )

    async def propose(self, request: ProposeSkillRequest) -> SkillPromotionProposal:
        """Build, or return the existing, proposal for the current knowledge version.

        Raises:
            SkillManagementDisabledError: Skill management is disabled.
            ConflictError: The knowledge moved past ``expected_version``.
            GovernanceError: The knowledge is not eligible.
        """
        runtime = self._runtime
        await runtime.authorize(request.principal, request.scope, Action.PROMOTE, "skills.propose")
        self._require_enabled()
        artifact = await self._ledger.require(request.scope, request.artifact_id)
        if request.expected_version is not None and artifact.version != request.expected_version:
            raise GovernanceError(
                f"knowledge is at version {artifact.version}, not {request.expected_version}; reassess first"
            )
        key = f"{artifact.id}:{artifact.version}"
        proposal_id = stable_id("skp", request.scope.key, key)
        existing = await runtime.store.get(SkillPromotionProposal, request.scope, proposal_id)
        if existing is not None:
            return existing
        eligibility = await self._assess(artifact)
        if not eligibility.eligible:
            await self._record_opportunity(artifact, eligibility=eligibility)
            raise GovernanceError(
                "knowledge is not eligible for promotion: " + "; ".join(eligibility.unmet)
            )
        proposal = await self._build(artifact, eligibility, proposal_id, key, request)
        opportunity = await self._opportunity_put(artifact, eligibility, OpportunityState.PROPOSED)
        await runtime.store.commit(
            [
                Store.insert(proposal),
                opportunity,
                runtime.audit(
                    request.scope,
                    subject_kind="skill_proposal",
                    subject_id=proposal.id,
                    action="propose",
                    actor=request.principal or request.actor,
                    reason=proposal.rationale,
                    details={"artifact": artifact.version_id, "approval": proposal.approval.value},
                ),
            ]
        )
        await runtime.emit(
            "skill.proposed", request.scope, proposal.id, artifact=artifact.version_id
        )
        return proposal

    async def proposals(self, request: ListProposalsRequest) -> list[SkillPromotionProposal]:
        """List proposals, optionally by approval state."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "skills.proposals"
        )
        if request.approval is None:
            return await self._runtime.store.find(SkillPromotionProposal, request.scope)
        return await self._runtime.store.find(
            SkillPromotionProposal, request.scope, field="approval", value=request.approval.value
        )

    async def decide(self, request: DecideProposalRequest) -> SkillPromotionProposal:
        """Approve or reject a proposal waiting for approval.

        Raises:
            AccessDeniedError: The principal lacks governance permission or
                is not an authenticated human.
            GovernanceError: The proposal is not waiting for approval.
        """
        runtime = self._runtime
        await runtime.authorize(request.principal, request.scope, Action.GOVERN, "skills.decide")
        reviewer = await runtime.human(request.principal, "skills.decide")
        self._require_enabled()
        proposal = await self._proposal(request.scope, request.proposal_id)
        target = ApprovalState.APPROVED if request.approve else ApprovalState.REJECTED
        if proposal.approval is target and proposal.approved_by == reviewer:
            return proposal
        if proposal.approval is not ApprovalState.PENDING_APPROVAL:
            raise GovernanceError(f"proposal is {proposal.approval.value}")
        if request.approve:
            artifact = await self._ledger.get(request.scope, proposal.artifact_id)
            problem = await self._problem(proposal, None, artifact, human=True)
            if problem is not None:
                await self._withdraw_proposal(proposal, f"{problem} before approval")
                raise GovernanceError(f"{problem}; propose again")
        decided = proposal.evolve(
            approval=target,
            approved_by=reviewer,
            decision_reason=request.reason,
            revision=proposal.revision + 1,
            updated_at=runtime.clock(),
        )
        await runtime.store.commit(
            [
                Store.put(decided, expected_revision=proposal.revision),
                runtime.audit(
                    request.scope,
                    subject_kind="skill_proposal",
                    subject_id=proposal.id,
                    action="approve" if request.approve else "reject",
                    actor=reviewer,
                    reason=request.reason,
                ),
            ]
        )
        await runtime.emit(
            "skill.proposal_decided", request.scope, proposal.id, approval=target.value
        )
        return decided

    async def promote(self, request: PromoteSkillRequest) -> PromotionResult:
        """Register an approved proposal in AGSkillManager and publish it.

        Raises:
            SkillManagementDisabledError: Skill management is disabled.
            OptionalDependencyError: AGSkillManager is not installed.
            GovernanceError: The proposal is not approved, or its knowledge changed.
        """
        runtime = self._runtime
        await runtime.authorize(request.principal, request.scope, Action.PROMOTE, "skills.promote")
        self._require_enabled()
        proposal = await self._proposal(request.scope, request.proposal_id)
        if proposal.approval is not ApprovalState.APPROVED:
            raise GovernanceError(f"proposal is {proposal.approval.value}, not approved")
        gateway = await self._gateway()
        found = await runtime.store.get_with_revision(SkillLink, request.scope, proposal.id)
        # Every attempt revalidates the source; a pending link never authorizes publication.
        artifact = await self._ledger.get(request.scope, proposal.artifact_id)
        problem = await self._problem(proposal, None if found is None else found[0], artifact)
        if problem is not None:
            await self._withdraw_proposal(proposal, f"{problem} before promotion")
            if found is not None:
                await self._withdraw_link(found[0], problem, apply=True)
            raise GovernanceError(f"{problem}; propose again")
        if found is None:
            assert artifact is not None
            link = SkillLink(
                id=proposal.id,
                scope=request.scope,
                proposal_id=proposal.id,
                artifact_id=proposal.artifact_id,
                artifact_version=proposal.artifact_version,
                content_digest=_digest(artifact),
                sync=SyncStatus.PENDING,
                pending=SkillAction.REGISTER,
                revision=0,
            )
        else:
            link = found[0]
        link = await self._advance(gateway, proposal, link)
        return PromotionResult(proposal=proposal, link=link, completed=link.pending is None)

    async def links(self, request: ListSkillLinksRequest) -> list[SkillLink]:
        """List knowledge-to-skill links."""
        await self._runtime.authorize(request.principal, request.scope, Action.READ, "skills.links")
        if request.artifact_id is None:
            return await self._runtime.store.find(SkillLink, request.scope)
        return await self._runtime.store.find(
            SkillLink, request.scope, field="artifact", value=request.artifact_id
        )

    async def reconcile(self, request: ReconcileSkillsRequest) -> SkillReconcileReport:
        """Retry outstanding actions, apply missed withdrawals and verify skills still exist."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.MAINTAIN, "skills.reconcile"
        )
        self._require_enabled()
        gateway = await self._gateway()
        synced: list[str] = []
        failed: list[str] = []
        flagged: list[str] = []
        for link in await self._runtime.store.find(SkillLink, request.scope):
            proposal = await self._proposal(request.scope, link.proposal_id)
            if _tracked(link):
                # Repairs anything a failed ledger listener missed: expiry,
                # erasure, status, content and eligibility changes.
                artifact = await self._ledger.get(request.scope, link.artifact_id)
                link = await self._refresh(proposal, link, artifact)
            if (
                link.pending is None
                and link.lifecycle in _LIVE_LIFECYCLES
                and link.skill_id is not None
            ):
                link = await self._verify(gateway, link)
            if link.pending is not None:
                link = await self._advance(gateway, proposal, link)
            target = {SyncStatus.FAILED: failed, SyncStatus.FLAGGED: flagged}.get(link.sync, synced)
            target.append(link.id)
        return SkillReconcileReport(
            synced=tuple(synced), failed=tuple(failed), flagged=tuple(flagged)
        )

    async def auto_promote(
        self, scope: Scope, actor: str, principal: str | None = None
    ) -> AutoPromotionReport:
        """Identify opportunities and promote eligible knowledge as configuration allows.

        Proposals that need a person stay pending; only policy-approved
        proposals reach AGSkillManager. Proposing and promoting are authorized
        for ``principal``, the caller of the learning run.
        """
        config = self._config
        if not config.enabled:
            if config.retain_opportunities_when_disabled:
                for artifact in await self._ledger.find(
                    scope, field="status", value=KnowledgeStatus.ACTIVE.value
                ):
                    await self._record_opportunity(artifact)
            return AutoPromotionReport()
        artifacts = await self._ledger.find(
            scope, field="status", value=KnowledgeStatus.ACTIVE.value
        )
        opportunities = [await self._record_opportunity(artifact) for artifact in artifacts]
        eligible = [item for item in opportunities if item.eligibility.eligible]
        report = AutoPromotionReport(opportunities=len(eligible))
        if not config.auto_promote:
            return report
        proposed: list[str] = []
        waiting: list[str] = []
        promoted: list[str] = []
        failed: list[str] = []
        for opportunity in eligible:
            proposal = await self.propose(
                ProposeSkillRequest(
                    scope=scope,
                    artifact_id=opportunity.artifact_id,
                    actor=actor,
                    principal=principal,
                )
            )
            proposed.append(proposal.id)
            if proposal.approval is not ApprovalState.APPROVED:
                waiting.append(proposal.id)
                continue
            result = await self.promote(
                PromoteSkillRequest(scope=scope, proposal_id=proposal.id, principal=principal)
            )
            (promoted if result.completed else failed).append(proposal.id)
        return report.evolve(
            proposed=tuple(proposed),
            awaiting_approval=tuple(waiting),
            promoted=tuple(promoted),
            failed=tuple(failed),
        )

    async def on_change(
        self, previous: KnowledgeArtifact | None, current: KnowledgeArtifact
    ) -> None:
        """Ledger listener: track opportunities and keep linked skills consistent with knowledge."""
        config = self._config
        if current.status is KnowledgeStatus.ACTIVE and (
            config.enabled or config.retain_opportunities_when_disabled
        ):
            await self._record_opportunity(current)
        if previous is None:
            return
        links = await self._runtime.store.find(
            SkillLink, current.scope, field="artifact", value=current.id
        )
        linked = {link.id for link in links}
        for proposal in await self._runtime.store.find(
            SkillPromotionProposal, current.scope, field="artifact", value=current.id
        ):
            stale = (
                current.status is not KnowledgeStatus.ACTIVE
                or current.version != proposal.artifact_version
            )
            if stale and proposal.approval in _OPEN and proposal.id not in linked:
                await self._withdraw_proposal(
                    proposal, f"source knowledge became {current.status.value} v{current.version}"
                )
        for link in links:
            if _tracked(link):
                proposal = await self._proposal(current.scope, link.proposal_id)
                await self._refresh(proposal, link, current, apply=True)

    # -- internals -------------------------------------------------------

    def _require_enabled(self) -> None:
        if not self._config.enabled:
            raise SkillManagementDisabledError("skill management is disabled by configuration")

    def _require_tracking(self) -> None:
        if not self._config.enabled and not self._config.retain_opportunities_when_disabled:
            raise SkillManagementDisabledError("skill management is disabled by configuration")

    async def _gateway(self) -> SkillGateway:
        async with self._lock:
            if self._closed:
                raise ClosedError("this LearnWeave instance is closed")
            if self._gateway_instance is not None:
                return self._gateway_instance
            gateway = self._supplied
            if gateway is None:
                try:
                    from learnweave.integrations.agskillmanager import AGSkillManagerGateway
                except ImportError as error:
                    raise OptionalDependencyError(_MISSING_DEPENDENCY) from error
                gateway = AGSkillManagerGateway(
                    self._runtime.caller,
                    manager=self._manager,
                    directory=self._config.skills_directory,
                )
            try:
                await gateway.start()
            except BaseException:
                # Release whatever a failed start acquired, such as a temporary directory.
                with contextlib.suppress(Exception):
                    await gateway.close()
                raise
            self._gateway_instance = gateway
            return gateway

    async def _proposal(self, scope: Scope, proposal_id: str) -> SkillPromotionProposal:
        proposal = await self._runtime.store.get(SkillPromotionProposal, scope, proposal_id)
        if proposal is None:
            raise NotFoundError("skill proposal not found")
        return proposal

    async def _assess(self, artifact: KnowledgeArtifact) -> SkillEligibility:
        runtime = self._runtime
        freshness = assess_freshness(runtime.config.temporal, artifact, at=runtime.clock())
        effectiveness = await self._evaluation.measure(artifact.scope, artifact.id)
        return assess_eligibility(self._config, artifact, freshness, effectiveness)

    async def _record_opportunity(
        self, artifact: KnowledgeArtifact, *, eligibility: SkillEligibility | None = None
    ) -> SkillOpportunity:
        eligibility = eligibility or await self._assess(artifact)
        opportunity_id = stable_id("opp", artifact.scope.key, artifact.id, artifact.version)
        existing = await self._runtime.store.get(SkillOpportunity, artifact.scope, opportunity_id)
        if existing is not None and existing.state is OpportunityState.PROPOSED:
            return existing
        state = OpportunityState.OPEN if eligibility.eligible else OpportunityState.INELIGIBLE
        operation = await self._opportunity_put(artifact, eligibility, state)
        await self._runtime.store.commit([operation])
        return SkillOpportunity.model_validate(operation.data)

    async def _opportunity_put(
        self, artifact: KnowledgeArtifact, eligibility: SkillEligibility, state: OpportunityState
    ):
        opportunity_id = stable_id("opp", artifact.scope.key, artifact.id, artifact.version)
        found = await self._runtime.store.get_with_revision(
            SkillOpportunity, artifact.scope, opportunity_id
        )
        opportunity = SkillOpportunity(
            id=opportunity_id,
            scope=artifact.scope,
            artifact_id=artifact.id,
            artifact_version=artifact.version,
            state=state,
            eligibility=eligibility,
            assessed_at=self._runtime.clock(),
        )
        return Store.put(opportunity, expected_revision=0 if found is None else found[1])

    async def _build(
        self,
        artifact: KnowledgeArtifact,
        eligibility: SkillEligibility,
        proposal_id: str,
        key: str,
        request: ProposeSkillRequest,
    ) -> SkillPromotionProposal:
        name = request.name or _slug(artifact.subject, artifact.id)
        purpose = (
            f"Apply validated {artifact.knowledge_type.value} knowledge about {artifact.subject}."
        )
        description = artifact.claim
        model = None
        if request.model_wording and self._assistant is not None:
            wording = await self._assistant.draft_skill(artifact)
            model = wording.model
            if model is not None:
                name = request.name or wording.name
                purpose, description = wording.purpose, wording.description
                eligibility = eligibility.evolve(requires_human_approval=True)
        needs_person = self._config.require_proposal_approval or eligibility.requires_human_approval
        now = self._runtime.clock()
        # Eligibility already rejected knowledge whose outline does not fit.
        outline = skill_outline(artifact)
        reassessment = ["whenever the source knowledge changes version or status"]
        if artifact.temporal.review_after is not None:
            reassessment.append(f"review after {artifact.temporal.review_after.isoformat()}")
        capabilities = artifact.representation.get("capabilities")
        return SkillPromotionProposal(
            id=proposal_id,
            scope=artifact.scope,
            artifact_id=artifact.id,
            artifact_version=artifact.version,
            evidence_ids=artifact.evidence_ids,
            conditions=artifact.conditions,
            name=name,
            purpose=purpose,
            description=description,
            required_capabilities=tuple(str(item) for item in capabilities[:20])
            if isinstance(capabilities, list)
            else (),
            preconditions=outline.preconditions,
            steps=outline.steps,
            postconditions=outline.postconditions,
            inputs={"context": [condition.attribute for condition in artifact.conditions]},
            outputs={"outcome": "success or failure, reported as knowledge usage"},
            safety_constraints=outline.safety_constraints,
            risk=artifact.risk,
            temporal=artifact.temporal,
            reassessment=tuple(reassessment),
            rationale="; ".join(eligibility.satisfied),
            eligibility=eligibility,
            approval=ApprovalState.PENDING_APPROVAL if needs_person else ApprovalState.APPROVED,
            approved_by=None if needs_person else "policy",
            decision_reason=None
            if needs_person
            else "configuration permits promotion without human approval",
            idempotency_key=key,
            model=model,
            created_at=now,
            updated_at=now,
        )

    async def _problem(
        self,
        proposal: SkillPromotionProposal,
        link: SkillLink | None,
        artifact: KnowledgeArtifact | None,
        *,
        exact: bool = True,
        human: bool = False,
    ) -> str | None:
        """Return why the source no longer supports the skill, or ``None``.

        ``exact`` requires the version the link (or proposal) reflects;
        otherwise a new version with the same skill content is acceptable.
        ``human`` means a person is deciding now, so policy approval is moot.
        """
        if artifact is None:
            return "source knowledge no longer exists"
        if artifact.status is not KnowledgeStatus.ACTIVE:
            return f"knowledge is {artifact.status.value}"
        if link is not None and _digest(artifact) != link.content_digest:
            return f"source knowledge v{artifact.version} changed what the skill reflects"
        version = proposal.artifact_version if link is None else link.artifact_version
        if exact and artifact.version != version:
            return f"source knowledge moved from v{version} to v{artifact.version}"
        eligibility = await self._assess(artifact)
        if not eligibility.eligible:
            return "source knowledge is no longer eligible: " + "; ".join(eligibility.unmet)
        needs_person = eligibility.requires_human_approval or self._config.require_proposal_approval
        if not human and needs_person and proposal.approved_by in {None, "policy"}:
            return "promotion now requires human approval"
        return None

    async def _refresh(
        self,
        proposal: SkillPromotionProposal,
        link: SkillLink,
        artifact: KnowledgeArtifact | None,
        *,
        apply: bool = False,
    ) -> SkillLink:
        """Reassess a link against its source and withdraw the skill if it is no longer supported."""
        if link.pending in _WITHDRAWING:
            return await self._run(link) if apply else link
        problem = await self._problem(proposal, link, artifact, exact=False)
        if problem is None:
            assert artifact is not None
            if link.sync in {SyncStatus.FLAGGED, SyncStatus.OUTDATED}:
                return await self._save(
                    link,
                    sync=SyncStatus.SYNCED,
                    artifact_version=artifact.version,
                    note=f"confirmed by v{artifact.version}",
                )
            if link.artifact_version != artifact.version:
                return await self._save(link, artifact_version=artifact.version)
            return link
        if proposal.approval in _OPEN:
            await self._withdraw_proposal(proposal, problem)
        changed = artifact is not None and _digest(artifact) != link.content_digest
        return await self._withdraw_link(link, problem, apply=apply, outdated=changed)

    async def _withdraw_proposal(self, proposal: SkillPromotionProposal, reason: str) -> None:
        runtime = self._runtime
        proposal = await self._proposal(proposal.scope, proposal.id)
        if proposal.approval not in _OPEN:
            return
        withdrawn = proposal.evolve(
            approval=ApprovalState.WITHDRAWN,
            decision_reason=reason,
            revision=proposal.revision + 1,
            updated_at=runtime.clock(),
        )
        await runtime.store.commit(
            [
                Store.put(withdrawn, expected_revision=proposal.revision),
                runtime.audit(
                    proposal.scope,
                    subject_kind="skill_proposal",
                    subject_id=proposal.id,
                    action="withdraw",
                    actor="learnweave",
                    reason=reason,
                ),
            ]
        )

    async def _withdraw_link(
        self, link: SkillLink, reason: str, *, apply: bool = False, outdated: bool = False
    ) -> SkillLink:
        """Decide the withdrawal action for a link; ``apply`` performs it now.

        An unpublished skill is always stopped. A published one is removed,
        or only flagged when configuration or a disabled capability says so.
        """
        config = self._config
        published = link.lifecycle == "ACTIVE" and link.pending not in _PUBLISHING
        if published and (not config.enabled or config.on_knowledge_withdrawn.value == "flag"):
            target = SyncStatus.OUTDATED if outdated else SyncStatus.FLAGGED
            if link.sync is target:
                return link
            return await self._save(
                link, sync=target, note=f"{reason}; skill left unchanged by policy"
            )
        # Without a recorded skill id a registration may still have reached
        # AGSkillManager (in flight, or confirmed but not saved), so removal
        # first looks the skill up by proposal id.
        action = SkillAction.REJECT if link.lifecycle == "PENDING_APPROVAL" else SkillAction.REMOVE
        link = await self._save(
            link, sync=SyncStatus.PENDING, pending=action, attempts=0, note=reason
        )
        return await self._run(link) if apply else link

    async def _run(self, link: SkillLink) -> SkillLink:
        """Perform a link's pending action now; failures stay pending for reconciliation."""
        try:
            gateway = await self._gateway()
        except OptionalDependencyError:
            return await self._save(
                link, sync=SyncStatus.FAILED, last_error="OptionalDependencyError"
            )
        proposal = await self._proposal(link.scope, link.proposal_id)
        return await self._advance(gateway, proposal, link)

    async def _link(self, link: SkillLink) -> SkillLink:
        found = await self._runtime.store.get_with_revision(SkillLink, link.scope, link.id)
        assert found is not None
        return found[0]

    async def _verify(self, gateway: SkillGateway, link: SkillLink) -> SkillLink:
        try:
            state = await gateway.find(link.proposal_id)
        except (IntegrationError, OperationTimeoutError) as failure:
            return await self._save(link, last_error=type(failure).__name__)
        if state is None:
            return await self._save(
                link,
                lifecycle=_REMOVED,
                sync=SyncStatus.FLAGGED,
                note="skill no longer exists in AGSkillManager",
            )
        if state.lifecycle != link.lifecycle:
            return await self._save(
                link, lifecycle=state.lifecycle, note=f"AGSkillManager reports {state.lifecycle}"
            )
        return link

    async def _advance(
        self, gateway: SkillGateway, proposal: SkillPromotionProposal, link: SkillLink
    ) -> SkillLink:
        """Perform pending actions until done or one fails; every confirmed step is saved."""
        if link.revision == 0:
            link = await self._save(link, note="promotion started")
        while link.pending is not None:
            action = link.pending
            if action in _PUBLISHING:
                artifact = await self._ledger.get(link.scope, link.artifact_id)
                problem = await self._problem(proposal, link, artifact)
                if problem is not None:
                    await self._withdraw_proposal(proposal, problem)
                    link = await self._withdraw_link(link, problem)
                    continue
            try:
                link = await self._perform(gateway, proposal, link, action)
            except ConflictError:
                # A concurrent ledger listener changed the link; continue from its decision.
                link = await self._link(link)
            except (IntegrationError, OperationTimeoutError) as failure:
                logger.warning(
                    "skill synchronization failed",
                    extra={"action": action.value, "error": type(failure).__name__},
                )
                return await self._save(
                    link,
                    sync=SyncStatus.FAILED,
                    attempts=link.attempts + 1,
                    last_error=type(failure).__name__,
                )
        return link

    async def _perform(
        self,
        gateway: SkillGateway,
        proposal: SkillPromotionProposal,
        link: SkillLink,
        action: SkillAction,
    ) -> SkillLink:
        reviewer = proposal.approved_by or "learnweave"
        if action is SkillAction.REGISTER:
            state = await gateway.find(proposal.id) or await gateway.register(proposal)
            following = SkillAction.APPROVE if state.lifecycle == "PENDING_APPROVAL" else None
            return await self._confirmed(link, state, following, f"registered as {state.skill_id}")
        if link.skill_id is None and action in _WITHDRAWING:
            state = await gateway.find(proposal.id)
            if state is None or state.lifecycle not in _LIVE_LIFECYCLES:
                return await self._save(
                    link,
                    sync=SyncStatus.SYNCED,
                    pending=None,
                    lifecycle=None if state is None else state.lifecycle,
                    attempts=0,
                    last_error=None,
                    note="never registered in AGSkillManager",
                )
            following = (
                SkillAction.REJECT if state.lifecycle == "PENDING_APPROVAL" else SkillAction.REMOVE
            )
            return await self._save(
                link,
                skill_id=state.skill_id,
                lifecycle=state.lifecycle,
                pending=following,
                note=f"found unrecorded {state.skill_id} in AGSkillManager",
            )
        skill_id = link.skill_id or ""
        if action is SkillAction.APPROVE:
            state = await gateway.approve(
                skill_id,
                reviewer=reviewer,
                reason=proposal.decision_reason or proposal.rationale,
                idempotency_key=f"{proposal.id}:approve",
            )
            return await self._confirmed(link, state, None, "published")
        if action is SkillAction.REJECT:
            state = await gateway.reject(
                skill_id,
                reviewer="learnweave",
                reason=link.notes[-1] if link.notes else "source knowledge withdrawn",
                idempotency_key=f"{proposal.id}:reject",
            )
            return await self._confirmed(link, state, None, "rejected in AGSkillManager")
        await gateway.remove(skill_id)
        remaining = await gateway.find(proposal.id)
        if remaining is not None and remaining.lifecycle in _LIVE_LIFECYCLES:
            raise SkillIntegrationError(
                "agskillmanager", f"skill is still {remaining.lifecycle} after removal"
            )
        return await self._save(
            link,
            lifecycle=_REMOVED,
            sync=SyncStatus.SYNCED,
            pending=None,
            attempts=0,
            last_error=None,
            last_synced_at=self._runtime.clock(),
            note="removed from AGSkillManager",
        )

    async def _confirmed(
        self, link: SkillLink, state, following: SkillAction | None, note: str
    ) -> SkillLink:
        return await self._save(
            link,
            skill_id=state.skill_id,
            skill_version=state.version,
            lifecycle=state.lifecycle,
            publication=state.publication,
            validation=state.validation,
            sync=SyncStatus.SYNCED if following is None else SyncStatus.PENDING,
            pending=following,
            attempts=0,
            last_error=None,
            last_synced_at=self._runtime.clock(),
            note=note,
        )

    async def _save(
        self, link: SkillLink, *, note: str | None = None, **changes: object
    ) -> SkillLink:
        runtime = self._runtime
        notes = (*link.notes, note)[-_MAX_NOTES:] if note else link.notes
        updated = link.evolve(**changes, notes=notes, revision=link.revision + 1)
        operations: list[Operation] = [Store.put(updated, expected_revision=link.revision)]
        if note:
            operations.append(
                runtime.audit(
                    link.scope,
                    subject_kind="skill_link",
                    subject_id=link.id,
                    action=f"sync.{updated.sync.value}",
                    actor="learnweave",
                    reason=note,
                    details={"skill_id": updated.skill_id, "lifecycle": updated.lifecycle},
                )
            )
        await runtime.store.commit(operations)
        await runtime.emit(
            "skill.synchronized",
            link.scope,
            link.id,
            sync=updated.sync.value,
            lifecycle=updated.lifecycle,
        )
        return updated


def _digest(artifact: KnowledgeArtifact) -> str:
    """Fingerprint everything that shapes a skill's content or safety.

    Recording and validation timestamps are excluded: they change on every
    version without changing what the skill tells its user.
    """
    temporal = artifact.temporal
    return fingerprint(
        {
            "type": artifact.knowledge_type.value,
            "subject": artifact.subject,
            "claim": artifact.claim,
            "representation": artifact.representation,
            "conditions": artifact.conditions,
            "dependencies": artifact.dependencies,
            "risk": artifact.risk.value,
            "volatility": artifact.volatility.value,
            "valid_from": temporal.valid_from,
            "valid_until": temporal.valid_until,
            "review_after": temporal.review_after,
            "expires_at": temporal.expires_at,
            "policy": artifact.policy,
            "model": artifact.model is not None,
        }
    )


def _tracked(link: SkillLink) -> bool:
    """Return whether a link still has a skill, or an action, to keep consistent."""
    return link.lifecycle in _LIVE_LIFECYCLES or link.pending is not None


def _slug(subject: str, artifact_id: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", subject.lower()).strip("-")[:48].strip("-")
    suffix = artifact_id[-6:].lower()
    suffix = re.sub(r"[^a-z0-9]", "", suffix) or "skill"
    return f"{slug}-{suffix}" if slug else f"skill-{suffix}"
