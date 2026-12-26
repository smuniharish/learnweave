"""Requests and results of the experience domain."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Self

from pydantic import AwareDatetime, Field, model_validator

from learnweave.core.models import (
    FrozenModel,
    Identifier,
    ModelProvenance,
    Provenance,
    ProvenanceOrigin,
    Request,
    Scope,
    Text,
)
from learnweave.experiences.models import (
    DeletionReason,
    DeliveryState,
    ExperienceInput,
    ExperienceType,
    ObservationInput,
    OutcomeInput,
    VerificationStatus,
)

Batch = Annotated[tuple[ExperienceInput, ...], Field(min_length=1, max_length=10_000)]


class IngestExperiencesRequest(Request):
    """Ingest one or more experiences into a scope.

    Attributes:
        scope: Target scope; mandatory.
        experiences: Experiences to ingest.
    """

    scope: Scope
    experiences: Batch


class IngestStatus(StrEnum):
    """Result of ingesting one experience."""

    CREATED = "created"
    DUPLICATE = "duplicate"
    CONFLICT = "conflict"


class IngestedExperience(FrozenModel):
    """Result for one submitted experience.

    Attributes:
        position: Index in the request.
        experience_id: Identifier assigned to the experience.
        status: Whether it was created, already present, or conflicted with
            a different experience under the same external id.
    """

    position: int
    experience_id: str
    status: IngestStatus


class IngestExperiencesResult(FrozenModel):
    """Result of an ingestion request."""

    items: tuple[IngestedExperience, ...]

    @property
    def created(self) -> int:
        """Return how many experiences were newly created."""
        return sum(item.status is IngestStatus.CREATED for item in self.items)


class CorrectExperienceRequest(Request):
    """Record a correction of an experience without altering the original.

    Attributes:
        scope: Scope of the experience.
        experience_id: Experience being corrected.
        replacement: Corrected experience content.
        reason: Why the correction is made.
    """

    scope: Scope
    experience_id: Identifier
    replacement: ExperienceInput
    reason: Text


class GetExperienceRequest(Request):
    """Fetch one experience with its observations and canonical outcome."""

    scope: Scope
    experience_id: Identifier


class ListExperiencesRequest(Request):
    """List current experiences, newest first.

    Attributes:
        scope: Scope to list.
        types: Only these types; empty selects all.
        category: Only experiences with this category.
        since: Only experiences that occurred at or after this time.
        until: Only experiences that occurred before this time.
        include_corrected: Include experiences replaced by corrections.
        limit: Most experiences returned.
    """

    scope: Scope
    types: frozenset[ExperienceType] = frozenset()
    category: str | None = None
    since: AwareDatetime | None = None
    until: AwareDatetime | None = None
    include_corrected: bool = False
    limit: Annotated[int, Field(ge=1, le=10_000)] = 100


class RecordObservationRequest(Request):
    """Add an observation to an existing experience."""

    scope: Scope
    experience_id: Identifier
    observation: ObservationInput


class VerifyObservationRequest(Request):
    """Change the verification state of an observation.

    The change is recorded as a new observation superseding the old one.
    Models cannot verify observations and agents cannot mark them verified.
    A human verifier must be the authenticated human principal of the request.

    Attributes:
        scope: Scope of the observation.
        observation_id: Observation to update.
        verification: New state.
        verifier: Who checked it; must not be model-derived.
        reason: Justification.
    """

    scope: Scope
    observation_id: Identifier
    verification: VerificationStatus
    verifier: Provenance
    reason: Text

    @model_validator(mode="after")
    def _verifier_is_not_a_model(self) -> Self:
        if self.verifier.model_derived:
            raise ValueError("a model cannot change verification status")
        if (
            self.verifier.origin is ProvenanceOrigin.AGENT_GENERATED
            and self.verification is VerificationStatus.VERIFIED
        ):
            raise ValueError("an agent cannot verify observations")
        return self


class RecordOutcomeRequest(Request):
    """Record the outcome of an experience.

    Each experience has one canonical outcome. Replacing it requires
    ``supersedes`` and a reason, and preserves the previous outcome.

    Attributes:
        scope: Scope of the experience.
        experience_id: Experience the outcome belongs to.
        outcome: The outcome.
        supersedes: Outcome being corrected.
        reason: Why the outcome is corrected.
    """

    scope: Scope
    experience_id: Identifier
    outcome: OutcomeInput
    supersedes: Identifier | None = None
    reason: Text | None = None

    @model_validator(mode="after")
    def _correction_has_reason(self) -> Self:
        if self.supersedes is not None and self.reason is None:
            raise ValueError("an outcome correction requires a reason")
        return self


class InterpretExperienceRequest(Request):
    """Interpret unstructured text into an experience draft.

    The draft is returned for inspection and is not ingested. Extracted
    observations are always unverified and marked as inferred.

    Attributes:
        scope: Target scope.
        text: Untrusted unstructured description.
        provenance: Source of the text.
        occurred_at: When it happened.
    """

    scope: Scope
    text: Annotated[str, Field(min_length=1, max_length=100_000)]
    provenance: Provenance
    occurred_at: AwareDatetime


class ExperienceInterpretation(FrozenModel):
    """Draft produced from unstructured text.

    Attributes:
        draft: Proposed experience, ready for review and ingestion.
        model_assisted: Whether a model produced the draft.
        fallback_reason: Why deterministic interpretation was used instead.
        model: Model step that produced the draft; also recorded in
            ``draft.provenance.model``.
        rejected: Model step whose output failed validation, if any.
    """

    draft: ExperienceInput
    model_assisted: bool
    fallback_reason: str | None = None
    model: ModelProvenance | None = None
    rejected: ModelProvenance | None = None


class ExternalReference(FrozenModel):
    """An experience identified the way its producer ingested it.

    Attributes:
        source_id: The producer's `Provenance.source_id`.
        external_id: The producer's `ExperienceInput.external_id`.
    """

    source_id: Identifier
    external_id: Identifier


class DeleteExperiencesRequest(Request):
    """Delete experiences for retention or privacy reasons.

    Observations and outcomes are deleted with them. Patterns derived from
    them are recomputed from the surviving experiences, or retired, in the
    same transaction; knowledge derived from them is withdrawn for review.
    Repeating a request is safe and completes any interrupted reassessment.

    Experiences can be named by LearnWeave identifier, by the producer's
    source and external identifier, or both. The result reports every
    experience by its LearnWeave identifier.

    Attributes:
        scope: Scope of the experiences.
        experience_ids: Experiences to delete, by LearnWeave identifier.
        external_refs: Experiences to delete, by producer identifiers.
        reason: Reason code recorded with the deletion. Only the code is
            kept; free-text justifications are not accepted, so deletion
            records cannot retain erased content.
    """

    scope: Scope
    experience_ids: Annotated[frozenset[Identifier], Field(max_length=10_000)] = frozenset()
    external_refs: Annotated[frozenset[ExternalReference], Field(max_length=10_000)] = frozenset()
    reason: DeletionReason

    @model_validator(mode="after")
    def _names_experiences(self) -> Self:
        count = len(self.experience_ids) + len(self.external_refs)
        if not 1 <= count <= 10_000:
            raise ValueError("name between 1 and 10000 experiences to delete")
        return self


class DeletionImpact(FrozenModel):
    """Result of a deletion and its effect on derived patterns and knowledge.

    Attributes:
        deleted: Experiences deleted by this request.
        not_found: Requested experiences that never existed in the scope.
        already_deleted: Requested experiences an earlier request deleted.
        affected_patterns: Patterns derived from deleted experiences.
        revised_patterns: Patterns that received a new version computed from
            the surviving experiences.
        retired_patterns: Patterns retired because the surviving experiences
            no longer support them.
        affected_artifacts: Knowledge flagged for reassessment.
        pending_patterns: Affected patterns left pending reassessment because
            more than ``max_reassessment_records`` experiences survive; repeat
            the deletion with a higher bound to complete it.
        events_pending: ``experience.deleted`` events of this request that the
            event sink has not acknowledged yet; retry them with
            ``deliver_deletion_events``.
        index_erasure_pending: Affected knowledge whose earlier versions could
            not be erased from the retrieval index. The deletion stays
            unresolved, the knowledge is withheld from retrieval, and
            repeating the deletion retries the erasure.
    """

    deleted: tuple[str, ...]
    not_found: tuple[str, ...]
    affected_patterns: tuple[str, ...]
    affected_artifacts: tuple[str, ...]
    already_deleted: tuple[str, ...] = ()
    revised_patterns: tuple[str, ...] = ()
    retired_patterns: tuple[str, ...] = ()
    pending_patterns: tuple[str, ...] = ()
    events_pending: tuple[str, ...] = ()
    index_erasure_pending: tuple[str, ...] = ()


class VerifyErasureRequest(Request):
    """Check what remains of a deleted experience.

    Attributes:
        scope: Scope of the experience.
        experience_id: Deleted experience, by LearnWeave identifier.
    """

    scope: Scope
    experience_id: Identifier


_UNVERIFIED = (
    "backups and replicas of the storage",
    "copies a model provider retained from prompts",
    "consumers of experience.deleted events",
    "documents written to RetrievalLoom outside LearnWeave",
)


class ErasureReport(FrozenModel):
    """What LearnWeave can verify about the erasure of one deleted experience.

    Attributes:
        experience_id: The deleted experience.
        tombstone: Whether a deletion was recorded for it.
        source_records: Experience, observation and outcome records still stored.
        resolved: Whether derived patterns and knowledge were fully reassessed
            and their earlier versions erased from the retrieval index.
        index_residue: Inactive derived knowledge the retrieval index still
            held; the check erased it.
        index_unverified: Whether the retrieval index could not be checked.
        retained_evidence: Evidence that keeps the experience identifier, but
            no experience content, so it no longer counts.
        events_pending: ``experience.deleted`` events not yet acknowledged.
        unverified: Copies outside what LearnWeave stores and can check.
    """

    experience_id: str
    tombstone: bool
    source_records: int
    resolved: bool
    index_residue: tuple[str, ...] = ()
    index_unverified: bool = False
    retained_evidence: tuple[str, ...] = ()
    events_pending: tuple[str, ...] = ()
    unverified: tuple[str, ...] = _UNVERIFIED

    @property
    def complete(self) -> bool:
        """Return whether every copy LearnWeave can check is gone or settled."""
        return (
            self.tombstone
            and self.source_records == 0
            and self.resolved
            and not self.index_residue
            and not self.index_unverified
            and not self.events_pending
        )


class DeletionEventsRequest(Request):
    """List durable ``experience.deleted`` events for monitoring delivery.

    Attributes:
        scope: Scope of the events.
        state: Only events in this delivery state; ``None`` returns all.
        limit: Maximum number of events returned, oldest deletion first.
    """

    scope: Scope
    state: DeliveryState | None = DeliveryState.PENDING
    limit: Annotated[int, Field(ge=1, le=10_000)] = 100


class DeliverDeletionEventsRequest(Request):
    """Retry delivery of pending ``experience.deleted`` events.

    Attributes:
        scope: Scope of the events.
        limit: Maximum number of pending events attempted, oldest first.
    """

    scope: Scope
    limit: Annotated[int, Field(ge=1, le=10_000)] = 100


class DeliveryReport(FrozenModel):
    """Result of a delivery attempt.

    Attributes:
        delivered: Events the sink acknowledged.
        failed: Events whose delivery or acknowledgement failed; they stay
            pending and are retried by the next attempt.
    """

    delivered: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
