"""Evidence recording and assessment."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Self

from pydantic import Field, model_validator

from learnweave.core.models import FrozenModel, Identifier, Request, Scope, Volatility, stable_id
from learnweave.core.runtime import Action
from learnweave.evidence.models import (
    ClaimConfidence,
    Evidence,
    EvidenceAssessment,
    EvidenceInput,
    ExcludedEvidence,
    ExclusionReason,
    assess_evidence,
    canonical_evidence,
    claim_confidence,
)
from learnweave.experiences.models import deleted_experiences, withdrawn
from learnweave.repositories.base import Store

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from learnweave.core.runtime import Runtime


class RecordEvidenceRequest(Request):
    """Record evidence about knowledge, candidates or patterns.

    Recording evidence about knowledge triggers an evidence-based
    reassessment of that knowledge.

    Attributes:
        scope: Scope of the subjects.
        evidence: Evidence to record.
    """

    scope: Scope
    evidence: Annotated[tuple[EvidenceInput, ...], Field(min_length=1, max_length=1_000)]

    @model_validator(mode="after")
    def _about_something(self) -> Self:
        if any(not item.subject_ids for item in self.evidence):
            raise ValueError("every evidence record needs at least one subject id")
        return self


class RecordEvidenceResult(FrozenModel):
    """Recorded evidence and the knowledge it triggered reassessment for."""

    evidence: tuple[Evidence, ...]
    reassessed: tuple[str, ...]


class AssessEvidenceRequest(Request):
    """Assess the evidence about one subject.

    Attributes:
        scope: Scope of the subject.
        subject_id: Artifact, candidate or pattern identifier.
        volatility: Volatility used for recency weighting.
    """

    scope: Scope
    subject_id: Identifier
    volatility: Volatility = Volatility.MODERATE


class EvidenceReport(FrozenModel):
    """Evidence about a subject with its assessment and claim confidence.

    Attributes:
        subject_id: Assessed subject.
        evidence: Exactly the evidence the assessment and confidence count:
            one record per piece of evidence, with its copies merged in (see
            `canonical_evidence`).
        assessment: Assessment of ``evidence``.
        confidence: Claim confidence derived from ``evidence``.
        excluded: Every other record about the subject and why it does not
            count: a duplicate, rejected, or withdrawn because it was recorded
            before an experience it refers to was deleted.
    """

    subject_id: str
    evidence: tuple[Evidence, ...]
    assessment: EvidenceAssessment
    confidence: ClaimConfidence
    excluded: tuple[ExcludedEvidence, ...] = ()


type EvidenceListener = Callable[[Scope, tuple[str, ...], str | None], Awaitable[tuple[str, ...]]]


class EvidenceService:
    """Evidence and Assessment domain."""

    def __init__(self, runtime: Runtime, on_recorded: EvidenceListener) -> None:
        self._runtime = runtime
        self._on_recorded = on_recorded

    async def record(self, request: RecordEvidenceRequest) -> RecordEvidenceResult:
        """Record evidence idempotently and reassess affected knowledge.

        The same evidence submitted twice receives the same identifier and is
        stored once.
        """
        runtime = self._runtime
        await runtime.authorize(request.principal, request.scope, Action.WRITE, "evidence.record")
        now = runtime.clock()
        records = []
        for item in request.evidence:
            evidence_id = stable_id("evd", request.scope.key, item.model_dump(mode="json"))
            existing = await runtime.store.get(Evidence, request.scope, evidence_id)
            records.append(existing or Evidence.from_input(evidence_id, request.scope, item, now))
        await runtime.store.commit([Store.insert(record) for record in records])
        subjects = tuple(sorted({subject for record in records for subject in record.subject_ids}))
        reassessed = await self._on_recorded(request.scope, subjects, request.principal)
        return RecordEvidenceResult(evidence=tuple(records), reassessed=reassessed)

    async def assess(self, request: AssessEvidenceRequest) -> EvidenceReport:
        """Return the evidence about a subject with its assessment."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "evidence.assess"
        )
        deleted = await deleted_experiences(self._runtime.store, request.scope)
        found = await self.for_subject(request.scope, request.subject_id)
        evidence = [e for e in found if not withdrawn(e.experience_refs, e.recorded_at, deleted)]
        half_life = self._runtime.config.temporal.profiles[request.volatility].half_life
        assessment = assess_evidence(evidence, now=self._runtime.clock(), half_life=half_life)
        canonical = canonical_evidence(evidence)
        gone = tuple(
            ExcludedEvidence(evidence_id=e.id, reason=ExclusionReason.WITHDRAWN)
            for e in found
            if e not in evidence
        )
        return EvidenceReport(
            subject_id=request.subject_id,
            evidence=canonical.counted,
            assessment=assessment,
            confidence=claim_confidence(evidence, assessment),
            excluded=gone + canonical.excluded,
        )

    async def for_subject(self, scope: Scope, subject_id: str) -> list[Evidence]:
        """Return every evidence record about a subject."""
        return await self._runtime.store.find(Evidence, scope, field="subject", value=subject_id)
