"""Evidence recording and assessment."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Self

from pydantic import Field, model_validator

from learnweave.core.models import (
    FrozenModel,
    Identifier,
    Request,
    Scope,
    Volatility,
    fingerprint,
    stable_id,
)
from learnweave.core.runtime import Action
from learnweave.errors import ConflictError
from learnweave.evidence.models import (
    ClaimConfidence,
    Evidence,
    EvidenceAssessment,
    EvidenceInput,
    ExcludedEvidence,
    ExclusionReason,
    PendingEvidenceReview,
    assess_evidence,
    canonical_evidence,
    claim_confidence,
    withdrawn,
)
from learnweave.experiences.models import deletions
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
        ids: list[str] = []
        records: dict[str, Evidence] = {}
        pending: dict[str, Evidence] = {}
        for item in request.evidence:
            evidence_id = stable_id("evd", request.scope.key, item.model_dump(mode="json"))
            ids.append(evidence_id)
            if evidence_id in records:
                continue
            existing = await runtime.store.get(Evidence, request.scope, evidence_id)
            if existing is None:
                existing = pending[evidence_id] = Evidence.from_input(
                    evidence_id, request.scope, item, now
                )
            records[evidence_id] = existing
        while pending:
            try:
                await runtime.store.commit(
                    [
                        operation
                        for record in pending.values()
                        for operation in (
                            Store.insert(record),
                            Store.insert(
                                PendingEvidenceReview(
                                    id=record.id, scope=record.scope, subject_ids=record.subject_ids
                                )
                            ),
                        )
                    ]
                )
            except ConflictError:
                # An identical concurrent submission may have recorded its own timestamp.
                before = len(pending)
                for evidence_id in tuple(pending):
                    winner = await runtime.store.get(Evidence, request.scope, evidence_id)
                    if winner is None:
                        continue
                    generated = {"recorded_at", "content_fingerprint"}
                    stored = winner.model_dump(mode="json", exclude=generated)
                    submitted = pending[evidence_id].model_dump(mode="json", exclude=generated)
                    if fingerprint(stored) != fingerprint(submitted):
                        raise
                    records[evidence_id] = winner
                    del pending[evidence_id]
                if len(pending) == before:
                    raise
            else:
                break
        subjects = tuple(
            sorted({subject for record in records.values() for subject in record.subject_ids})
        )
        reassessed = await self._on_recorded(request.scope, subjects, request.principal)
        finished = [
            Store.delete(PendingEvidenceReview, request.scope, evidence_id)
            for evidence_id in records
            if await runtime.store.get(PendingEvidenceReview, request.scope, evidence_id)
            is not None
        ]
        if finished:
            await runtime.store.commit(finished)
        return RecordEvidenceResult(
            evidence=tuple(records[evidence_id] for evidence_id in ids), reassessed=reassessed
        )

    async def assess(self, request: AssessEvidenceRequest) -> EvidenceReport:
        """Return the evidence about a subject with its assessment."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "evidence.assess"
        )
        deleted = await deletions(self._runtime.store, request.scope)
        evidence, gone = [], []
        for record in await self.for_subject(request.scope, request.subject_id):
            if withdrawn(record, deleted):
                gone.append(
                    ExcludedEvidence(evidence_id=record.id, reason=ExclusionReason.WITHDRAWN)
                )
            else:
                evidence.append(record)
        half_life = self._runtime.config.temporal.profiles[request.volatility].half_life
        canonical = canonical_evidence(evidence)
        assessment = assess_evidence(canonical, now=self._runtime.clock(), half_life=half_life)
        return EvidenceReport(
            subject_id=request.subject_id,
            evidence=canonical.counted,
            assessment=assessment,
            confidence=claim_confidence(canonical, assessment),
            excluded=(*gone, *canonical.excluded),
        )

    async def for_subject(self, scope: Scope, subject_id: str) -> list[Evidence]:
        """Return every evidence record about a subject."""
        return await self._runtime.store.find(Evidence, scope, field="subject", value=subject_id)
