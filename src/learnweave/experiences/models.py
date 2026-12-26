"""Experience, Observation and Outcome records and their inputs."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import UTC
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, ClassVar, Self, override

from pydantic import AwareDatetime, Field, PlainSerializer, StringConstraints, model_validator

from learnweave.core.models import (
    Context,
    FrozenModel,
    Identifier,
    Label,
    Payload,
    Provenance,
    ProvenanceOrigin,
    SafeMetadata,
    Text,
)
from learnweave.core.runtime import LearnWeaveEvent
from learnweave.repositories.base import IndexValues, Record, index_of

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime

    from learnweave.core.models import Scope
    from learnweave.repositories.base import Store

Category = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$", strict=True)]
"""An extensible lowercase category such as ``tool_usage``."""

Categories = Annotated[
    frozenset[Category], PlainSerializer(sorted, return_type=list[str], when_used="json")
]
"""A category set; serialized sorted because set order varies with ``PYTHONHASHSEED``."""


class ExperienceType(StrEnum):
    """Primary nature of an experience."""

    EXECUTION = "execution"
    INTERACTION = "interaction"
    OBSERVATION = "observation"
    FEEDBACK = "feedback"
    DECISION = "decision"
    EXPERIMENT = "experiment"
    RECOVERY = "recovery"


class ExperienceCategory(StrEnum):
    """Well-known experience categories; any `Category` string is accepted."""

    SUCCESS = "success"
    FAILURE = "failure"
    PARTIAL_SUCCESS = "partial_success"
    TOOL_USAGE = "tool_usage"
    STRATEGY = "strategy"
    PREFERENCE = "preference"
    CONSTRAINT = "constraint"
    COLLABORATION = "collaboration"
    PERFORMANCE = "performance"
    QUALITY = "quality"
    SAFETY = "safety"


class VerificationStatus(StrEnum):
    """Whether a claim about what happened has been checked."""

    UNVERIFIED = "unverified"
    VERIFIED = "verified"
    DISPUTED = "disputed"
    REJECTED = "rejected"


class ObservationBasis(StrEnum):
    """How an observation was obtained."""

    DIRECT = "direct"
    REPORTED = "reported"
    DERIVED = "derived"
    INFERRED = "inferred"
    IMPORTED = "imported"


class ObservationCategory(StrEnum):
    """What an observation is about."""

    FACTUAL = "factual"
    MEASUREMENT = "measurement"
    BEHAVIORAL = "behavioral"
    ENVIRONMENTAL = "environmental"
    PERFORMANCE = "performance"
    ERROR = "error"
    FEEDBACK = "feedback"
    INFERENCE = "inference"
    EXTERNAL = "external"


class OutcomeStatus(StrEnum):
    """Result of an experience."""

    SUCCESS = "success"
    FAILURE = "failure"
    PARTIAL = "partial"
    UNKNOWN = "unknown"
    CANCELLED = "cancelled"
    NOT_APPLICABLE = "not_applicable"


class EvaluationMethod(StrEnum):
    """How an outcome was determined."""

    DIRECT = "direct"
    RULE_BASED = "rule_based"
    METRIC_BASED = "metric_based"
    HUMAN = "human"
    MODEL_ASSISTED = "model_assisted"
    EXTERNAL = "external"


class Metric(FrozenModel):
    """A typed measurement.

    Attributes:
        name: Metric name such as ``latency``.
        value: Measured value.
        unit: Unit such as ``ms`` or ``percent``; ``None`` for dimensionless values.
    """

    name: Category
    value: Annotated[float, Field(allow_inf_nan=False)]
    unit: Annotated[str, StringConstraints(min_length=1, max_length=32)] | None = None


Steps = Annotated[tuple[Label, ...], Field(max_length=200)]


class ObservationInput(FrozenModel):
    """An observation to record.

    Model-produced or inferred observations cannot be submitted as verified.

    Attributes:
        category: What the observation is about.
        basis: How it was obtained.
        description: Free-form description.
        values: Structured observed values.
        verification: Initial verification state.
        provenance: Source; defaults to the experience provenance.
        observed_at: When the source made the observation, if known.
    """

    category: ObservationCategory
    basis: ObservationBasis = ObservationBasis.DIRECT
    description: Text
    values: Payload = {}
    verification: VerificationStatus = VerificationStatus.UNVERIFIED
    provenance: Provenance | None = None
    observed_at: AwareDatetime | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def _no_self_verified_inference(self) -> Self:
        if problem := self_verification_problem(self.basis, self.provenance, self.verification):
            raise ValueError(problem)
        return self


def occurred_key(moment: datetime) -> str:
    """Return the fixed-width UTC form of ``moment``, whose text order is time order."""
    return moment.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def self_verification_problem(
    basis: ObservationBasis, provenance: Provenance | None, verification: VerificationStatus
) -> str | None:
    """Return why an observation cannot be recorded as already verified, if it cannot.

    Inferred observations and observations produced or extracted by a model
    or an agent are never verified by their own producer; an independent
    verifier must verify them later.
    """
    if verification is not VerificationStatus.VERIFIED:
        return None
    if basis is ObservationBasis.INFERRED:
        return "inferred observations cannot start verified"
    if provenance is None:
        # Checked again against the provenance the observation inherits.
        return None
    origin = provenance.origin
    if origin.model_derived or origin is ProvenanceOrigin.AGENT_GENERATED:
        return f"{origin.value} observations cannot start verified"
    return None


class OutcomeInput(FrozenModel):
    """An outcome to record.

    Attributes:
        status: Result.
        evaluator: Who or what evaluated the result.
        method: How the result was evaluated.
        metrics: Typed measurements.
        summary: Optional explanation.
        provenance: Source; defaults to the experience provenance.
    """

    status: OutcomeStatus
    evaluator: Identifier
    method: EvaluationMethod = EvaluationMethod.DIRECT
    metrics: Annotated[tuple[Metric, ...], Field(max_length=64)] = ()
    summary: Text | None = None
    provenance: Provenance | None = None

    @model_validator(mode="after")
    def _human_evaluation_is_human(self) -> Self:
        if self.provenance is not None and (
            problem := evaluation_problem(self.method, self.provenance)
        ):
            raise ValueError(problem)
        return self


def evaluation_problem(method: EvaluationMethod, provenance: Provenance) -> str | None:
    """Return why an outcome's evaluation method contradicts its provenance, if it does.

    A ``human`` evaluation must come from human-authored provenance, so model
    or agent judgement is never disguised as a human one.
    """
    origin = provenance.origin
    if method is EvaluationMethod.HUMAN and origin is not ProvenanceOrigin.HUMAN_AUTHORED:
        return f"a human evaluation cannot have {origin.value} provenance"
    return None


class ExperienceInput(FrozenModel):
    """An experience to ingest.

    Attributes:
        type: Primary type.
        categories: Extensible categories.
        description: What happened.
        payload: Structured details.
        occurred_at: When it happened.
        context: Conditions under which it happened.
        provenance: Where the information came from; mandatory.
        external_id: Producer's identifier; repeated ingestion with the same
            external id and source is idempotent.
        actor_ref: Optional acting agent, person or system.
        execution_ref: Optional run, job or trace identifier.
        steps: Ordered actions taken, used for sequence and procedure learning.
        observations: Observations made during the experience.
        outcome: Result of the experience.
        metadata: Non-sensitive metadata.
    """

    type: ExperienceType
    categories: Annotated[Categories, Field(max_length=32)] = frozenset()
    description: Text
    payload: Payload = {}
    occurred_at: AwareDatetime
    context: Context = {}
    provenance: Provenance
    external_id: Identifier | None = None
    actor_ref: Identifier | None = None
    execution_ref: Identifier | None = None
    steps: Steps = ()
    observations: Annotated[tuple[ObservationInput, ...], Field(max_length=200)] = ()
    outcome: OutcomeInput | None = None
    metadata: SafeMetadata = {}

    @model_validator(mode="after")
    def _inherited_provenance_is_consistent(self) -> Self:
        for observation in self.observations:
            if observation.provenance is None and (
                problem := self_verification_problem(
                    observation.basis, self.provenance, observation.verification
                )
            ):
                raise ValueError(problem)
        if (
            self.outcome is not None
            and self.outcome.provenance is None
            and (problem := evaluation_problem(self.outcome.method, self.provenance))
        ):
            raise ValueError(problem)
        return self


class Experience(Record):
    """An immutable record of something that happened.

    Corrections never overwrite an experience: a correcting experience
    references the original through ``corrects``.

    Attributes:
        content_digest: Fingerprint of the submitted content, used to detect
            conflicting re-submissions.
        recorded_at: When LearnWeave recorded it.
        observation_refs: Observations recorded together with the experience.
        outcome_ref: Outcome recorded together with the experience.
        corrects: Identifier of the experience this one corrects.
        correction_reason: Why the correction was made.
    """

    KIND: ClassVar[str] = "experience"
    type: ExperienceType
    categories: Categories
    description: Text
    payload: Payload
    occurred_at: AwareDatetime
    recorded_at: AwareDatetime
    context: Context
    provenance: Provenance
    external_id: Identifier | None
    actor_ref: Identifier | None
    execution_ref: Identifier | None
    steps: Steps
    metadata: SafeMetadata
    content_digest: str
    observation_refs: tuple[str, ...] = ()
    outcome_ref: str | None = None
    corrects: str | None = None
    correction_reason: str | None = None

    @override
    def index_values(self) -> IndexValues:
        return index_of(
            type=self.type.value,
            category=self.categories,
            corrects=self.corrects,
            execution=self.execution_ref,
            actor=self.actor_ref,
            source=self.provenance.source_id,
            occurred=occurred_key(self.occurred_at),
        )


class Observation(Record):
    """An immutable observation belonging to exactly one experience.

    A verification change creates a new observation that supersedes the
    previous one. It preserves source ``observed_at`` separately from the
    time LearnWeave recorded the version.
    """

    KIND: ClassVar[str] = "observation"
    experience_id: str
    category: ObservationCategory
    basis: ObservationBasis
    description: Text
    values: Payload
    verification: VerificationStatus
    provenance: Provenance
    recorded_at: AwareDatetime
    observed_at: AwareDatetime | None = None
    supersedes: str | None = None
    reason: str | None = None

    @override
    def index_values(self) -> IndexValues:
        return index_of(experience=self.experience_id, supersedes=self.supersedes)


class Outcome(Record):
    """An immutable outcome; the newest non-superseded one is canonical."""

    KIND: ClassVar[str] = "outcome"
    experience_id: str
    status: OutcomeStatus
    evaluator: Identifier
    method: EvaluationMethod
    metrics: tuple[Metric, ...]
    summary: Text | None
    provenance: Provenance
    recorded_at: AwareDatetime
    supersedes: str | None = None
    reason: str | None = None

    @override
    def index_values(self) -> IndexValues:
        return index_of(experience=self.experience_id, supersedes=self.supersedes)


class DeletionReason(StrEnum):
    """Why experiences were deleted.

    Deletion records keep only this code, never free text, so a deletion
    cannot itself retain the content it was asked to erase.
    """

    DATA_SUBJECT_REQUEST = "data_subject_request"
    CONSENT_WITHDRAWN = "consent_withdrawn"
    RETENTION_EXPIRED = "retention_expired"
    INCORRECT_DATA = "incorrect_data"
    LEGAL_REQUIREMENT = "legal_requirement"
    SECURITY_INCIDENT = "security_incident"
    OTHER = "other"


SYSTEM_ACTOR = "learnweave"
"""Actor recorded for deletions requested without a principal."""


def deletion_actor(principal: str | None) -> str:
    """Return the actor reference kept in deletion records for ``principal``.

    Principals are expected to be pseudonymous identifiers such as account or
    service ids and are kept as given, so a deletion stays attributable. A
    principal that looks like an e-mail address is personal data; it is kept
    only as a stable SHA-256 pseudonym, which still lets an operator who knows
    the principal confirm who requested the deletion.
    """
    if principal is None:
        return SYSTEM_ACTOR
    if "@" not in principal:
        return principal
    return "pseudonym:" + hashlib.sha256(principal.encode()).hexdigest()[:32]


class DeletedExperience(Record):
    """Content-free tombstone of a deleted experience.

    It keeps only what is needed to prove the deletion happened and to stop
    evidence recorded before the deletion from still counting. The id is the
    deleted experience id.

    Attributes:
        deleted_at: When the experience was deleted.
        reason: Reason code recorded with the deletion.
        actor: Pseudonymous reference to who requested it; see
            [deletion_actor][learnweave.experiences.deletion_actor].
        affected_patterns: Patterns re-evaluated because of the deletion.
        affected_pattern_versions: Version of each pattern that depended on
            the experience when it was deleted, as ``id@vN``. Analysis evidence
            of that and earlier versions stops counting.
        affected_artifacts: Knowledge reassessed because of the deletion.
        pending_patterns: Affected patterns not yet reassessed from the
            complete surviving history; see `PatternStatus.PENDING_REASSESSMENT`.
        resolved: Whether affected patterns and downstream knowledge have been
            reassessed; an unresolved tombstone is resumed by repeating the deletion.
    """

    KIND: ClassVar[str] = "deleted_experience"
    deleted_at: AwareDatetime
    reason: DeletionReason
    actor: Identifier
    affected_patterns: tuple[str, ...] = ()
    affected_pattern_versions: tuple[str, ...] = ()
    affected_artifacts: tuple[str, ...] = ()
    pending_patterns: tuple[str, ...] = ()
    resolved: bool = False

    @override
    def index_values(self) -> IndexValues:
        return index_of(unresolved_artifact=() if self.resolved else self.affected_artifacts)


class DeliveryState(StrEnum):
    """Delivery state of a durable event."""

    PENDING = "pending"
    DELIVERED = "delivered"


class DeletionEvent(Record):
    """Durable, content-free announcement that an experience was deleted.

    It is written in the same transaction as the deletion, so the deletion
    cannot commit without it (a transactional outbox). It is marked
    delivered only after the configured event sink acknowledged it by
    returning normally; until then every delivery attempt retries it, also
    after a process restart. Delivery is at least once: consumers deduplicate
    by the event's stable ``id``.

    Attributes:
        experience_id: The deleted experience.
        deleted_at: When the deletion committed.
        reason: Reason code recorded with the deletion.
        state: Whether the sink acknowledged the event.
        attempts: Delivery attempts so far.
        last_attempt_at: When delivery was last attempted.
        last_error: Error type of the last failed attempt; never its message,
            which could echo content.
        delivered_at: When the sink acknowledged the event.
    """

    KIND: ClassVar[str] = "deletion_event"
    experience_id: Identifier
    deleted_at: AwareDatetime
    reason: DeletionReason
    state: DeliveryState = DeliveryState.PENDING
    attempts: Annotated[int, Field(ge=0)] = 0
    last_attempt_at: AwareDatetime | None = None
    last_error: Label | None = None
    delivered_at: AwareDatetime | None = None

    @override
    def index_values(self) -> IndexValues:
        return index_of(state=self.state.value, experience=self.experience_id)

    def event(self) -> LearnWeaveEvent:
        """Return the ``experience.deleted`` event this record announces."""
        return LearnWeaveEvent(
            id=self.id,
            type="experience.deleted",
            scope=self.scope,
            subject_id=self.experience_id,
            occurred_at=self.deleted_at,
            data={"reason": self.reason.value},
        )


@dataclass(frozen=True, slots=True)
class Deletions:
    """What the deletions of one scope withdrew.

    Attributes:
        experiences: When each deleted experience was last deleted.
        pattern_versions: Newest version of each pattern that depended on a
            deleted experience when it was deleted.
    """

    experiences: dict[str, datetime] = field(default_factory=dict)
    pattern_versions: dict[str, int] = field(default_factory=dict)

    def withdraws(self, refs: Iterable[str], recorded_at: datetime) -> bool:
        """Return whether something recorded at ``recorded_at`` relies on a since-deleted experience.

        An experience re-ingested after its deletion is new data: only records
        made before the deletion lose their source.
        """
        deleted = self.experiences
        return any(ref in deleted and recorded_at <= deleted[ref] for ref in refs)

    def depended(self, pattern_id: str, version: int) -> bool:
        """Return whether ``version`` of a pattern or a later one depended on a deleted experience."""
        return version <= self.pattern_versions.get(pattern_id, 0)


async def deletions(store: Store, scope: Scope) -> Deletions:
    """Return the deletions of ``scope``."""
    result = Deletions()
    for tombstone in await store.find(DeletedExperience, scope):
        result.experiences[tombstone.id] = tombstone.deleted_at
        for ref in tombstone.affected_pattern_versions:
            pattern_id, _, version = ref.rpartition("@v")
            known = result.pattern_versions.get(pattern_id, 0)
            result.pattern_versions[pattern_id] = max(known, int(version))
    return result


class ExperienceView(FrozenModel):
    """An experience with its current observations and canonical outcome.

    Attributes:
        experience: The experience record.
        observations: Observations that have not been superseded.
        outcome: Canonical outcome, if any.
        corrected_by: Identifier of the experience correcting this one.
    """

    experience: Experience
    observations: tuple[Observation, ...] = ()
    outcome: Outcome | None = None
    corrected_by: str | None = None

    @property
    def is_current(self) -> bool:
        """Return whether no correction replaced this experience."""
        return self.corrected_by is None


__all__ = [
    "SYSTEM_ACTOR",
    "Category",
    "DeletedExperience",
    "DeletionReason",
    "EvaluationMethod",
    "Experience",
    "ExperienceCategory",
    "ExperienceInput",
    "ExperienceType",
    "ExperienceView",
    "Metric",
    "Observation",
    "ObservationBasis",
    "ObservationCategory",
    "ObservationInput",
    "Outcome",
    "OutcomeInput",
    "OutcomeStatus",
    "VerificationStatus",
    "deletion_actor",
]
