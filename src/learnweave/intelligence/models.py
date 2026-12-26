"""Pattern records."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, ClassVar, Self, override

from pydantic import AwareDatetime, Field, JsonValue, model_validator

from learnweave.core.models import (
    Condition,
    FrozenModel,
    Label,
    Payload,
    RiskLevel,
    Text,
    Volatility,
)
from learnweave.evidence.models import OutcomePolarity, TrendStatistic
from learnweave.knowledge.types import KnowledgeType
from learnweave.repositories.base import IndexValues, Record, index_of

if TYPE_CHECKING:
    from learnweave.core.models import Scope

Fraction = Annotated[float, Field(ge=0.0, le=1.0)]
MAX_REFERENCES = 1_000
"""Most experience identifiers shown on one pattern version.

It bounds presentation only: every experience a pattern depends on is also
recorded as a `PatternMembership`, which is what deletion relies on.
"""


class PatternType(StrEnum):
    """Kind of discovered regularity."""

    FREQUENCY = "frequency"
    TREND = "trend"
    SEQUENCE = "sequence"
    CORRELATION = "correlation"
    BEHAVIORAL = "behavioral"
    SUCCESS = "success"
    FAILURE = "failure"
    RECOVERY = "recovery"
    PERFORMANCE = "performance"
    ANOMALY = "anomaly"
    TEMPORAL = "temporal"
    CONSTRAINT = "constraint"
    COMPOSITE = "composite"


class PatternStatus(StrEnum):
    """Furthest analysis stage a pattern version has reached."""

    DETECTED = "detected"
    """Found, but its support does not meet acceptance requirements."""
    ANALYZED = "analyzed"
    """Support, stability and contradictions were measured; acceptance is pending more evidence."""
    ACCEPTED = "accepted"
    """Accepted as a real regularity, but not suitable for knowledge synthesis."""
    ELIGIBLE_FOR_SYNTHESIS = "eligible_for_synthesis"
    """Accepted and suitable for synthesizing a knowledge candidate."""
    PENDING_REASSESSMENT = "pending_reassessment"
    """Supporting experiences were deleted and the surviving history has not yet
    been reassessed completely; not usable for synthesis until it is."""
    SUPERSEDED = "superseded"
    RETIRED = "retired"


class SupportStatistics(FrozenModel):
    """How much data backs a pattern.

    Attributes:
        sample_size: Experiences in the analysed population.
        matches: Experiences consistent with the pattern.
        rate: ``matches / sample_size``; for a trend, every fitted measurement
            matches, and the fit itself is described by ``trend``.
        baseline_rate: Rate in the comparison population, where one exists.
        baseline_size: Experiences in the comparison population; ``0`` when there is none.
        lift: ``rate / baseline_rate``, where defined.
        independent_sources: Distinct provenance sources among matches.
        sources: Those provenance sources, at most MAX_REFERENCES.
        model_assisted_share: Share of matches whose outcome was evaluated with model assistance.
        model_derived_share: Share of matches whose experience or outcome was
            produced or extracted by a model, whatever its evaluation method.
        verified_share: Share of matches independently verified: no model
            involvement, and a human evaluated the outcome, a system other than
            the producer measured it directly, or a direct observation was verified.
        trend: Least-squares fit, for trend patterns only.
        polarity: What a higher ``rate`` means for outcomes: beneficial for a
            success rate, harmful for a failure rate, neutral otherwise.
    """

    sample_size: Annotated[int, Field(ge=1)]
    matches: Annotated[int, Field(ge=0)]
    rate: Fraction
    baseline_rate: Fraction | None = None
    baseline_size: Annotated[int, Field(ge=0)] = 0
    lift: Annotated[float, Field(ge=0.0)] | None = None
    independent_sources: Annotated[int, Field(ge=0)]
    sources: tuple[str, ...] = ()
    model_assisted_share: Fraction = 0.0
    model_derived_share: Fraction = 0.0
    verified_share: Fraction = 0.0
    trend: TrendStatistic | None = None
    polarity: OutcomePolarity = OutcomePolarity.NEUTRAL


class StabilityAssessment(FrozenModel):
    """Whether a pattern holds steadily over time.

    Attributes:
        early_rate: Rate in the older half of the matches' time range.
        late_rate: Rate in the newer half.
        drift: Absolute change between the halves.
        stable: Whether the drift is below the configured threshold.
    """

    early_rate: Fraction | None
    late_rate: Fraction | None
    drift: Fraction
    stable: bool


class Detection(FrozenModel):
    """How a pattern was detected.

    Attributes:
        detector: Detector name.
        method: Analysis method.
        parameters: Parameters used.
    """

    detector: Label
    method: Label
    parameters: dict[str, JsonValue] = {}


class PatternDraft(FrozenModel):
    """A detector's proposal, before identity and lifecycle are assigned.

    Attributes:
        signature: Values that identify the same pattern across runs.
        type: Pattern type.
        subject: What the pattern is about.
        claim: Proposed claim if the pattern becomes knowledge.
        explanation: Human-readable explanation of the evidence.
        representation: Structured representation.
        conditions: Applicability conditions.
        experience_ids: Every supporting experience.
        counter_experience_ids: Every experience that contradicts the pattern.
        comparison_experience_ids: Other experiences used to compute its statistics.
        support: Support statistics.
        stability: Stability over time.
        detection: Detector details.
        knowledge_type: Knowledge dimension suggested for synthesis, or ``None``
            when the pattern is informative but should not become knowledge.
        risk: Consequence of acting on it incorrectly.
        volatility: Expected rate of change.
        critical: Whether it is meaningful from very few occurrences.
        causal: Whether a causal claim is justified; detectors only find associations.
        first_observed: Oldest supporting experience.
        last_observed: Newest supporting experience.
    """

    signature: tuple[str, ...]
    type: PatternType
    subject: Label
    claim: Text
    explanation: Text
    representation: Payload
    conditions: tuple[Condition, ...] = ()
    experience_ids: tuple[str, ...]
    counter_experience_ids: tuple[str, ...] = ()
    comparison_experience_ids: tuple[str, ...] = Field(
        default=(), exclude_if=lambda values: not values
    )
    support: SupportStatistics
    stability: StabilityAssessment
    detection: Detection
    knowledge_type: KnowledgeType | None
    risk: RiskLevel = RiskLevel.LOW
    volatility: Volatility = Volatility.MODERATE
    critical: bool = False
    causal: bool = False
    first_observed: AwareDatetime
    last_observed: AwareDatetime


class Pattern(Record):
    """Current state of a pattern; every change also writes an immutable `PatternVersion`.

    Attributes:
        version: Current version number.
        status: Lifecycle status.
        status_reason: Why the status was assigned.
        experience_ids: Supporting experiences, at most `MAX_REFERENCES`.
        counter_experience_ids: Contradicting experiences, at most `MAX_REFERENCES`.
        evidence_ids: Evidence records derived for this version.
        content_digest: Fingerprint of the detected content, used to skip unchanged re-detections.
        detected_at: When the pattern was first detected.
        updated_at: When the current version was recorded.
        explanation_model: Model that drafted ``explanation``, if any.
        members_indexed: Whether every experience of this version is recorded
            as a `PatternMembership`. Only patterns stored before membership
            tracking lack it; see `PatternMembership`.
    """

    KIND: ClassVar[str] = "pattern"
    version: Annotated[int, Field(ge=1)]
    status: PatternStatus
    status_reason: str
    type: PatternType
    subject: Label
    claim: Text
    explanation: Text
    representation: Payload
    conditions: tuple[Condition, ...]
    experience_ids: tuple[str, ...]
    counter_experience_ids: tuple[str, ...]
    support: SupportStatistics
    stability: StabilityAssessment
    detection: Detection
    knowledge_type: KnowledgeType | None
    risk: RiskLevel
    volatility: Volatility
    critical: bool
    causal: bool
    first_observed: AwareDatetime
    last_observed: AwareDatetime
    evidence_ids: tuple[str, ...] = ()
    content_digest: str
    detected_at: AwareDatetime
    updated_at: AwareDatetime
    explanation_model: str | None = None
    members_indexed: bool = False
    comparison_indexed: bool = Field(default=False, exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def _synthesizable(self) -> Self:
        if self.status is PatternStatus.ELIGIBLE_FOR_SYNTHESIS and self.knowledge_type is None:
            raise ValueError("a pattern eligible for synthesis needs a knowledge type")
        return self

    @override
    def index_values(self) -> IndexValues:
        return index_of(status=self.status.value, type=self.type.value)

    @property
    def membership_incomplete(self) -> bool:
        """Return whether a live pattern may depend on experiences it does not record.

        Legacy patterns can have truncated member lists or lack links to
        the comparison population used to compute their statistics.
        """
        if self.status in {PatternStatus.RETIRED, PatternStatus.SUPERSEDED}:
            return False
        return (
            not self.members_indexed
            and max(len(self.experience_ids), len(self.counter_experience_ids)) >= MAX_REFERENCES
        ) or (
            not self.comparison_indexed
            and (
                self.support.baseline_size > 0
                or self.detection.method in {"median_ratio", "median_absolute_deviation"}
            )
        )

    @property
    def version_id(self) -> str:
        """Return the identifier of the current immutable version."""
        return f"{self.id}@v{self.version}"


class MembershipRole(StrEnum):
    """How an experience relates to a pattern."""

    SUPPORTING = "supporting"
    CONTRADICTING = "contradicting"
    COMPARISON = "comparison"


class PatternMembership(Record):
    """Link from the current version of a pattern to one experience it depends on.

    Patterns show at most `MAX_REFERENCES` experiences; these records hold
    the complete membership, so deleting any experience finds every pattern
    that depends on it. They are written in the same transaction as the
    pattern version they describe and change only when the experiences of
    the pattern change.

    Attributes:
        pattern_id: The pattern.
        experience_id: The experience.
        role: How the experience contributed to the pattern.
    """

    KIND: ClassVar[str] = "pattern_membership"
    pattern_id: str
    experience_id: str
    role: MembershipRole

    @classmethod
    def of(cls, scope: Scope, pattern_id: str, experience_id: str, role: MembershipRole) -> Self:
        """Return the membership record with its deterministic identifier."""
        return cls(
            id=f"{pattern_id}:{role.value}:{experience_id}",
            scope=scope,
            pattern_id=pattern_id,
            experience_id=experience_id,
            role=role,
        )

    @override
    def index_values(self) -> IndexValues:
        return index_of(pattern=self.pattern_id, experience=self.experience_id)


class PatternVersion(Record):
    """Immutable snapshot of a pattern version."""

    KIND: ClassVar[str] = "pattern_version"
    pattern: Pattern
    recorded_at: AwareDatetime

    @override
    def index_values(self) -> IndexValues:
        return index_of(pattern=self.pattern.id)


__all__ = [
    "MAX_REFERENCES",
    "Detection",
    "MembershipRole",
    "Pattern",
    "PatternDraft",
    "PatternMembership",
    "PatternStatus",
    "PatternType",
    "PatternVersion",
    "StabilityAssessment",
    "SupportStatistics",
]
