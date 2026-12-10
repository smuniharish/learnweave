"""Skill Management capability contracts owned by LearnWeave.

LearnWeave decides whether validated knowledge should become a skill and
records what happened. AGSkillManager owns the skill itself: generation,
validation, storage, versioning, approval, publication and discovery.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, ClassVar, Self, override

from pydantic import AwareDatetime, Field, model_validator

from learnweave.core.models import (
    Condition,
    FrozenModel,
    Label,
    ModelProvenance,
    Payload,
    RiskLevel,
    Text,
)
from learnweave.knowledge.models import TemporalValidity
from learnweave.repositories.base import IndexValues, Record, index_of

MAX_SKILL_INSTRUCTIONS = 100
"""Most instructions one skill can carry; AGSkillManager enforces the same limit."""
MAX_SKILL_PARAGRAPH = 4_000
"""Longest description or decision reason AGSkillManager accepts."""

Statement = Annotated[str, Field(min_length=1, max_length=1_000)]
Statements = Annotated[tuple[Statement, ...], Field(max_length=50)]
SkillParagraph = Annotated[str, Field(min_length=1, max_length=MAX_SKILL_PARAGRAPH)]


class SkillEligibility(FrozenModel):
    """Whether knowledge qualifies for promotion to a skill.

    Attributes:
        eligible: Whether every requirement is met.
        satisfied: Requirements met.
        unmet: Requirements not met.
        requires_human_approval: Whether promotion needs a person regardless
            of configuration, for example for high-risk knowledge.
    """

    eligible: bool
    satisfied: tuple[str, ...] = ()
    unmet: tuple[str, ...] = ()
    requires_human_approval: bool = False


class OpportunityState(StrEnum):
    """State of a skill opportunity."""

    OPEN = "open"
    PROPOSED = "proposed"
    INELIGIBLE = "ineligible"


class SkillOpportunity(Record):
    """Knowledge version identified as a candidate for promotion.

    Opportunities are recorded even while skill management is disabled, if
    configured, so promotions can resume later.
    """

    KIND: ClassVar[str] = "skill_opportunity"
    artifact_id: str
    artifact_version: int
    state: OpportunityState
    eligibility: SkillEligibility
    assessed_at: AwareDatetime

    @override
    def index_values(self) -> IndexValues:
        return index_of(state=self.state.value, artifact=self.artifact_id)


class ApprovalState(StrEnum):
    """Approval state of a promotion proposal."""

    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"
    """The source knowledge was withdrawn before promotion."""


class SkillPromotionProposal(Record):
    """Neutral proposal to turn one knowledge version into a skill.

    The ``id`` is derived from the idempotency key, so proposing the same
    knowledge version twice yields the same proposal.

    Attributes:
        artifact_id: Source knowledge.
        artifact_version: Source knowledge version.
        evidence_ids: Evidence supporting the knowledge.
        conditions: Applicability conditions.
        name: Skill name, lowercase words separated by hyphens.
        purpose: One-sentence purpose.
        description: Description for skill consumers.
        required_capabilities: Capabilities the skill needs.
        preconditions: What must hold before use.
        steps: Instructions to follow.
        postconditions: What holds after successful use.
        inputs: Inputs the skill takes.
        outputs: Outputs the skill produces.
        safety_constraints: Safety and execution constraints.
        risk: Risk of the source knowledge.
        temporal: Temporal validity of the source knowledge.
        reassessment: When the skill must be reassessed.
        rationale: Why promotion is proposed.
        eligibility: Eligibility at proposal time.
        approval: Approval state.
        approved_by: Approver, or ``policy`` when configuration approved it.
        decision_reason: Reason recorded with the decision.
        idempotency_key: ``artifact_id:version``.
        model: Model step that drafted wording, if any.
        revision: Number of changes.
        created_at: When it was proposed.
        updated_at: Last change.
    """

    KIND: ClassVar[str] = "skill_proposal"
    artifact_id: str
    artifact_version: int
    evidence_ids: tuple[str, ...]
    conditions: tuple[Condition, ...]
    name: Annotated[str, Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=64)]
    purpose: Text
    description: SkillParagraph
    required_capabilities: Annotated[tuple[Label, ...], Field(max_length=20)] = ()
    preconditions: Statements = ()
    steps: Annotated[tuple[Statement, ...], Field(min_length=1, max_length=MAX_SKILL_INSTRUCTIONS)]
    postconditions: Statements = ()
    inputs: Payload = {}
    outputs: Payload = {}
    safety_constraints: Statements = ()
    risk: RiskLevel
    temporal: TemporalValidity
    reassessment: tuple[str, ...] = ()
    rationale: SkillParagraph
    eligibility: SkillEligibility
    approval: ApprovalState
    approved_by: str | None = None
    decision_reason: SkillParagraph | None = None
    idempotency_key: str
    model: ModelProvenance | None = None
    revision: int = 1
    created_at: AwareDatetime
    updated_at: AwareDatetime

    @model_validator(mode="after")
    def _fits(self) -> Self:
        if self.instruction_count > MAX_SKILL_INSTRUCTIONS:
            raise ValueError(
                f"the skill needs {self.instruction_count} instructions but at most "
                f"{MAX_SKILL_INSTRUCTIONS} fit; nothing is dropped, so the procedure must be shortened"
            )
        return self

    @property
    def instruction_count(self) -> int:
        """Return how many instructions the skill carries, mandatory ones included."""
        return instruction_count(
            conditions=len(self.conditions),
            preconditions=len(self.preconditions),
            steps=len(self.steps),
            postconditions=len(self.postconditions),
            constraints=len(self.safety_constraints),
        )

    @override
    def index_values(self) -> IndexValues:
        return index_of(approval=self.approval.value, artifact=self.artifact_id)


def instruction_count(
    *, conditions: int, preconditions: int, steps: int, postconditions: int, constraints: int
) -> int:
    """Return the instructions of a skill: an applicability line, then every listed statement."""
    return (1 if conditions else 0) + preconditions + steps + postconditions + constraints


class SyncStatus(StrEnum):
    """Synchronization status between knowledge and its skill."""

    SYNCED = "synced"
    PENDING = "pending"
    """An AGSkillManager call is outstanding and will be retried."""
    FAILED = "failed"
    """Retries were exhausted; reconciliation will try again."""
    FLAGGED = "flagged"
    """The knowledge changed and the configured policy only flags the skill."""
    OUTDATED = "outdated"
    """A newer knowledge version exists; the skill reflects an older one."""


class SkillAction(StrEnum):
    """An AGSkillManager action LearnWeave still has to perform."""

    REGISTER = "register"
    APPROVE = "approve"
    REJECT = "reject"
    REMOVE = "remove"


class SkillLink(Record):
    """Provenance and synchronization link between knowledge and a skill.

    The ``id`` equals the proposal id. Lifecycle facts are only recorded
    after AGSkillManager confirmed them.

    Attributes:
        proposal_id: Promotion proposal.
        artifact_id: Source knowledge.
        artifact_version: Knowledge version the skill reflects.
        content_digest: Fingerprint of that version's claim, steps and conditions.
        skill_id: AGSkillManager skill identifier, once registered.
        skill_version: AGSkillManager skill version.
        lifecycle: Last lifecycle state AGSkillManager confirmed, or ``REMOVED``.
        publication: Reference to the skill in AGSkillManager.
        validation: Validation result reported by AGSkillManager.
        sync: Synchronization status.
        pending: Action still to perform.
        attempts: Failed attempts of the pending action.
        last_error: Type of the last failure.
        last_synced_at: Last confirmed synchronization.
        notes: Synchronization notes, newest last.
        revision: Number of changes.
    """

    KIND: ClassVar[str] = "skill_link"
    proposal_id: str
    artifact_id: str
    artifact_version: int
    content_digest: str
    skill_id: str | None = None
    skill_version: str | None = None
    lifecycle: str | None = None
    publication: str | None = None
    validation: str | None = None
    sync: SyncStatus
    pending: SkillAction | None = None
    attempts: int = 0
    last_error: str | None = None
    last_synced_at: AwareDatetime | None = None
    notes: Annotated[tuple[str, ...], Field(max_length=50)] = ()
    revision: int = 1

    @override
    def index_values(self) -> IndexValues:
        return index_of(artifact=self.artifact_id, sync=self.sync.value)
