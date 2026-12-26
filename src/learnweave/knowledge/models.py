"""Knowledge candidates, authoritative knowledge artifacts and their versions."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, ClassVar, Self, override

from pydantic import AwareDatetime, Field, model_validator

from learnweave.core.models import (
    Condition,
    Context,
    FrozenModel,
    Identifier,
    Label,
    ModelProvenance,
    Payload,
    Provenance,
    RiskLevel,
    Text,
    Volatility,
)
from learnweave.evidence.models import ClaimConfidence, EvidenceAssessment
from learnweave.knowledge.types import KnowledgeStatus, KnowledgeType
from learnweave.repositories.base import IndexValues, Record, index_of


class TemporalValidity(FrozenModel):
    """Bitemporal and review timestamps of a knowledge version.

    The fields are independent: validity bounds describe when the claim holds
    in the world, ``recorded_at`` when LearnWeave recorded this version,
    ``last_validated_at`` when it was last confirmed, ``review_after`` when a
    review becomes due, and ``expires_at`` an explicit hard expiry.
    """

    valid_from: AwareDatetime | None = None
    valid_until: AwareDatetime | None = None
    recorded_at: AwareDatetime
    last_validated_at: AwareDatetime | None = None
    review_after: AwareDatetime | None = None
    expires_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.valid_from and self.valid_until and self.valid_until <= self.valid_from:
            raise ValueError("valid_until must be after valid_from")
        return self


class SynthesisMethod(StrEnum):
    """How a knowledge candidate was produced."""

    DETERMINISTIC_RULE = "deterministic_rule"
    STATISTICAL_ANALYSIS = "statistical_analysis"
    FREQUENCY_ANALYSIS = "frequency_analysis"
    TREND_ANALYSIS = "trend_analysis"
    PATTERN_MINING = "pattern_mining"
    TEMPORAL_ANALYSIS = "temporal_analysis"
    HUMAN_AUTHORED = "human_authored"
    """Proposed by an authenticated or declared human author."""
    SYSTEM_AUTHORED = "system_authored"
    """Proposed by a system, automation or agent; never presented as human-authored."""
    MODEL_ASSISTED = "model_assisted"
    HYBRID = "hybrid"


class CandidateState(StrEnum):
    """Assessment state of a knowledge candidate."""

    PROPOSED = "proposed"
    ASSESSED = "assessed"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class KnowledgeCandidate(Record):
    """A proposed claim that is not yet authoritative knowledge.

    Attributes:
        claim: Proposed claim.
        knowledge_type: Knowledge dimension.
        representation: Structured reusable representation.
        explanation: Why the claim is proposed.
        conditions: Applicability conditions.
        source_experience_ids: Experiences behind the claim.
        source_pattern_ids: Patterns behind the claim, as ``id@vN`` references.
        evidence_ids: Supporting evidence records.
        method: Synthesis method.
        assessment: Evidence assessment at proposal time.
        confidence: Claim confidence at proposal time.
        contradictions: Knowledge artifacts the claim contradicts.
        provenance: Producer of the candidate.
        model: Model step that drafted wording, if any; never evidence.
        rejected_model: Model wording rejected because it did not preserve
            the facts of the claim; the deterministic claim was used.
        state: Assessment state.
        artifact_id: Knowledge artifact created from the candidate.
        risk: Consequence of acting on it incorrectly.
        volatility: Expected rate of change.
        created_at: When it was proposed.
    """

    KIND: ClassVar[str] = "knowledge_candidate"
    claim: Text
    knowledge_type: KnowledgeType
    representation: Payload
    explanation: Text
    conditions: tuple[Condition, ...]
    source_experience_ids: tuple[str, ...]
    source_pattern_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    method: SynthesisMethod
    assessment: EvidenceAssessment
    confidence: ClaimConfidence
    contradictions: tuple[str, ...] = ()
    provenance: Provenance
    model: ModelProvenance | None = None
    rejected_model: ModelProvenance | None = None
    state: CandidateState
    artifact_id: str | None = None
    risk: RiskLevel
    volatility: Volatility
    created_at: AwareDatetime

    @override
    def index_values(self) -> IndexValues:
        return index_of(
            state=self.state.value, pattern=[ref.split("@")[0] for ref in self.source_pattern_ids]
        )


class KnowledgeArtifact(Record):
    """LearnWeave's authoritative knowledge record (current version).

    Every change writes a new immutable `KnowledgeVersion`; the artifact
    identity is stable across versions.

    Attributes:
        version: Current version number.
        status: Governance status.
        status_reason: Why the status was assigned.
        knowledge_type: Knowledge dimension.
        category: Optional free-form category.
        subject: What the knowledge is about.
        claim: The claim or reusable representation in words.
        representation: Structured representation.
        explanation: Evidence summary for people.
        conditions: Applicability conditions.
        dependencies: Environment attributes the knowledge depends on, such as
            ``tool_version``; a change to any of them triggers reassessment.
        candidate_id: Candidate the artifact came from.
        source_pattern_ids: Patterns behind it, as ``id@vN`` references.
        source_experience_ids: Experiences behind it.
        evidence_ids: Evidence records behind it.
        evidence: Evidence assessment of this version.
        confidence: Claim confidence of this version.
        risk: Consequence of acting on it incorrectly.
        volatility: Expected rate of change.
        temporal: Temporal validity and review schedule.
        policy: Governance policy applied.
        provenance: Producer of the knowledge.
        model: Model step that drafted wording, if any; never evidence.
        contradicts: Artifacts with contradicting claims.
        supersedes: Artifact this one replaces.
        superseded_by: Artifact replacing this one.
        changed_by: Who made the change that produced this version.
        created_at: When version 1 was recorded.
    """

    KIND: ClassVar[str] = "knowledge_artifact"
    version: Annotated[int, Field(ge=1)]
    status: KnowledgeStatus
    status_reason: str
    knowledge_type: KnowledgeType
    category: Label | None = None
    subject: Label
    claim: Text
    representation: Payload
    explanation: Text
    conditions: tuple[Condition, ...]
    dependencies: Context = {}
    candidate_id: str
    source_pattern_ids: tuple[str, ...]
    source_experience_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    evidence: EvidenceAssessment
    confidence: ClaimConfidence
    risk: RiskLevel
    volatility: Volatility
    temporal: TemporalValidity
    policy: str
    provenance: Provenance
    model: ModelProvenance | None = None
    contradicts: tuple[str, ...] = ()
    supersedes: str | None = None
    superseded_by: str | None = None
    changed_by: str
    created_at: AwareDatetime

    @override
    def index_values(self) -> IndexValues:
        return index_of(
            key=self.id,
            status=self.status.value,
            type=self.knowledge_type.value,
            pattern=[ref.split("@")[0] for ref in self.source_pattern_ids],
            experience=self.source_experience_ids,
            evidence=self.evidence_ids,
            dependency=list(self.dependencies),
            attribute=[condition.attribute for condition in self.conditions],
            subject=self.subject,
        )

    @property
    def version_id(self) -> str:
        """Return the identifier of the current immutable version."""
        return f"{self.id}@v{self.version}"


class KnowledgeVersion(Record):
    """Immutable snapshot of one knowledge artifact version."""

    KIND: ClassVar[str] = "knowledge_version"
    artifact: KnowledgeArtifact
    recorded_at: AwareDatetime

    @override
    def index_values(self) -> IndexValues:
        return index_of(artifact=self.artifact.id)


class Applicability(StrEnum):
    """Whether knowledge applies in a context."""

    APPLICABLE = "applicable"
    NOT_APPLICABLE = "not_applicable"
    UNKNOWN = "unknown"
    """At least one condition refers to an attribute the context does not provide."""


class ApplicabilityAssessment(FrozenModel):
    """Result of checking applicability conditions against a context.

    Attributes:
        result: Overall result.
        satisfied: Conditions that hold.
        violated: Conditions that do not hold.
        unknown: Conditions that could not be checked.
    """

    result: Applicability
    satisfied: tuple[str, ...] = ()
    violated: tuple[str, ...] = ()
    unknown: tuple[str, ...] = ()


class FreshnessState(StrEnum):
    """Temporal state of knowledge. Stale does not mean false; fresh does not mean true."""

    FRESH = "fresh"
    REVIEW_DUE = "review_due"
    STALE = "stale"
    EXPIRED = "expired"
    NOT_YET_VALID = "not_yet_valid"
    NO_LONGER_VALID = "no_longer_valid"


class FreshnessAssessment(FrozenModel):
    """Temporal assessment of a knowledge version at a point in time.

    Attributes:
        state: Freshness state.
        decay_weight: Recency weight of the newest validation, from 0 to 1.
        evidence_age_days: Age of the newest supporting evidence.
        review_due: Whether a review is due.
        reasons: Explanations of the state.
        assessed_at: Time the assessment refers to.
    """

    state: FreshnessState
    decay_weight: Annotated[float, Field(ge=0.0, le=1.0)]
    evidence_age_days: float | None
    review_due: bool
    reasons: tuple[str, ...] = ()
    assessed_at: AwareDatetime

    @property
    def usable(self) -> bool:
        """Return whether the knowledge is within its validity and expiry bounds."""
        return self.state in {FreshnessState.FRESH, FreshnessState.REVIEW_DUE, FreshnessState.STALE}


class UsageOutcome(StrEnum):
    """Observed result of consuming knowledge."""

    SUCCESS = "success"
    FAILURE = "failure"
    NOT_APPLICABLE = "not_applicable"


class KnowledgeUsage(Record):
    """An immutable record of knowledge being used, or deliberately not used.

    Attributes:
        artifact_id: Knowledge involved.
        artifact_version: Version consumed.
        consumer: Consuming agent, person or system.
        applied: Whether the knowledge was applied; unapplied records form the baseline.
        outcome: Result.
        context: Context of use.
        occurred_at: When it was used.
    """

    KIND: ClassVar[str] = "knowledge_usage"
    artifact_id: str
    artifact_version: Annotated[int, Field(ge=1)]
    consumer: Identifier
    applied: bool
    outcome: UsageOutcome
    context: Context = {}
    occurred_at: AwareDatetime

    @override
    def index_values(self) -> IndexValues:
        return index_of(artifact=self.artifact_id)
