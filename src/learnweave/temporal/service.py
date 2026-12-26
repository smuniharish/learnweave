"""Temporal Intelligence and Reassessment."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, ClassVar, override

from pydantic import AwareDatetime, Field

from learnweave.core.models import (
    Context,
    FrozenModel,
    Identifier,
    Request,
    RiskLevel,
    Scope,
    Text,
    new_id,
)
from learnweave.core.runtime import Action
from learnweave.errors import InvalidRequestError
from learnweave.governance.policy import routed_status
from learnweave.intelligence.models import Pattern, PatternStatus
from learnweave.knowledge.models import FreshnessAssessment, FreshnessState, KnowledgeArtifact
from learnweave.knowledge.types import KnowledgeStatus
from learnweave.repositories.base import IndexValues, Record, Store, index_of
from learnweave.temporal.assessment import assess_freshness, schedule

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Iterable
    from datetime import datetime

    from learnweave.core.runtime import Runtime
    from learnweave.evidence.models import EvidenceAssessment
    from learnweave.governance.policy import Assessor
    from learnweave.knowledge.ledger import KnowledgeLedger


class ReassessmentTrigger(StrEnum):
    """Why knowledge is reassessed."""

    TIME = "time"
    EVIDENCE = "evidence"
    CHANGE = "change"
    DRIFT = "drift"
    USAGE = "usage"
    POLICY = "policy"
    EXTERNAL_EVENT = "external_event"
    HUMAN = "human"


class ReassessmentDecision(StrEnum):
    """What a reassessment concluded."""

    CONFIRMED = "confirmed"
    """Newer evidence still meets policy; validation is renewed."""
    EVIDENCE_UPDATED = "evidence_updated"
    """The evidence assessment changed but still meets policy; validation is not renewed."""
    UNCHANGED = "unchanged"
    REVIEW_DUE = "review_due"
    """A review is due but nothing indicates the knowledge is wrong; it stays usable."""
    REVIEW_REQUIRED = "review_required"
    """The knowledge was withdrawn from use until a person reviews it."""
    REROUTED = "rerouted"
    """Knowledge not yet validated moved within the review workflow."""
    SUSPENDED = "suspended"
    EXPIRED = "expired"
    SKIPPED = "skipped"


class Reassessment(Record):
    """Immutable record of one reassessment of one artifact.

    Attributes:
        artifact_id: Knowledge reassessed.
        trigger: Why it was reassessed.
        decision: What was concluded.
        from_version: Version before.
        to_version: Version after; equal to ``from_version`` when unchanged.
        from_status: Status before.
        to_status: Status after.
        freshness: Temporal assessment at the time.
        reasons: Explanations.
        actor: Who or what triggered it.
        at: When it happened.
    """

    KIND: ClassVar[str] = "reassessment"
    artifact_id: str
    trigger: ReassessmentTrigger
    decision: ReassessmentDecision
    from_version: int
    to_version: int
    from_status: KnowledgeStatus
    to_status: KnowledgeStatus
    freshness: FreshnessAssessment
    reasons: tuple[str, ...]
    actor: str
    at: AwareDatetime

    @override
    def index_values(self) -> IndexValues:
        return index_of(artifact=self.artifact_id)


class ReassessmentSweep(Record):
    """Durable progress of a reassessment of every governed artifact of a scope.

    A sweep visits artifacts in descending identifier order, one batch of at
    most ``max_reassessment_records`` per call, and stores where it stopped,
    so an interrupted or oversized sweep continues instead of starting over.
    The record is deleted once the sweep has visited every artifact.

    Attributes:
        trigger: Trigger of the sweep; its value is the record id.
        below: Identifier of the last artifact visited; the next batch starts below it.
        started_at: When the sweep started.
        batches: Batches completed so far.
        reassessed: Reassessments performed so far.
    """

    KIND: ClassVar[str] = "reassessment_sweep"
    trigger: ReassessmentTrigger
    below: str
    started_at: AwareDatetime
    batches: int
    reassessed: int


class FreshnessRequest(Request):
    """Assess the temporal state of knowledge.

    Attributes:
        scope: Scope of the knowledge.
        artifact_id: Knowledge to assess.
        at: Point in time; defaults to now.
    """

    scope: Scope
    artifact_id: Identifier
    at: AwareDatetime | None = None


class ReassessKnowledgeRequest(Request):
    """Reassess knowledge after a trigger.

    Attributes:
        scope: Scope of the knowledge.
        trigger: Why knowledge is reassessed.
        reason: Human-readable justification.
        artifact_ids: Knowledge to reassess; empty selects every artifact the
            trigger concerns, which for ``CHANGE`` means artifacts depending
            on a changed attribute and otherwise every governed artifact.
        changes: New values of environment attributes, such as
            ``{"tool_version": "2.0"}``, for change-based reassessment.
        require_review: Withdraw usable knowledge until a person reviews it.
    """

    scope: Scope
    trigger: ReassessmentTrigger
    reason: Text
    artifact_ids: Annotated[frozenset[Identifier], Field(max_length=10_000)] = frozenset()
    changes: Context = {}
    require_review: bool = False


class ReassessmentResult(FrozenModel):
    """Reassessments performed by one request.

    Attributes:
        reassessments: Reassessments performed.
        complete: ``False`` when a reassessment of every governed artifact
            exceeded ``max_reassessment_records``: one batch was reassessed and
            the progress was stored, so repeating the request, from any process
            sharing the storage, continues with the next batch.
    """

    reassessments: tuple[Reassessment, ...]
    complete: bool = True

    @property
    def changed(self) -> tuple[str, ...]:
        """Return artifacts that received a new version."""
        return tuple(r.artifact_id for r in self.reassessments if r.to_version != r.from_version)


class DueReviewsRequest(Request):
    """List knowledge that is due for review, stale, expired or outside its validity."""

    scope: Scope
    at: AwareDatetime | None = None
    limit: Annotated[int, Field(ge=1, le=10_000)] = 200


class DueReview(FrozenModel):
    """Knowledge that needs temporal attention."""

    artifact_id: str
    version: int
    status: KnowledgeStatus
    freshness: FreshnessAssessment


class ReassessmentHistoryRequest(Request):
    """Fetch the reassessment history of knowledge."""

    scope: Scope
    artifact_id: Identifier


_USABLE = frozenset({KnowledgeStatus.ACTIVE, KnowledgeStatus.VALIDATED})
_IN_REVIEW = frozenset({KnowledgeStatus.ASSESSED, KnowledgeStatus.PENDING_REVIEW})
_OUT_OF_BOUNDS = frozenset({FreshnessState.EXPIRED, FreshnessState.NO_LONGER_VALID})
_SEVERE = frozenset({RiskLevel.HIGH, RiskLevel.CRITICAL})


class TemporalService:
    """Temporal Intelligence domain: freshness, schedules and reassessment."""

    def __init__(self, runtime: Runtime, ledger: KnowledgeLedger, assessor: Assessor) -> None:
        self._runtime = runtime
        self._ledger = ledger
        self._assessor = assessor

    async def freshness(self, request: FreshnessRequest) -> FreshnessAssessment:
        """Return the temporal state of the current version of knowledge."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "temporal.freshness"
        )
        artifact = await self._ledger.require(request.scope, request.artifact_id)
        return assess_freshness(
            self._runtime.config.temporal, artifact, at=request.at or self._runtime.clock()
        )

    async def due(self, request: DueReviewsRequest) -> tuple[DueReview, ...]:
        """Return governed knowledge that needs temporal attention, most urgent first."""
        await self._runtime.authorize(request.principal, request.scope, Action.READ, "temporal.due")
        return await self.due_batch(request.scope, limit=request.limit, at=request.at)

    async def due_batch(
        self, scope: Scope, *, limit: int, at: datetime | None = None
    ) -> tuple[DueReview, ...]:
        """Return up to ``limit`` due records for an already authorized caller."""
        at = at or self._runtime.clock()
        found: list[DueReview] = []
        async for page in self.pages(scope):
            for artifact in page:
                if artifact.status not in _USABLE | {KnowledgeStatus.SUSPENDED}:
                    continue
                freshness = assess_freshness(self._runtime.config.temporal, artifact, at=at)
                if freshness.state is not FreshnessState.FRESH or freshness.review_due:
                    found.append(
                        DueReview(
                            artifact_id=artifact.id,
                            version=artifact.version,
                            status=artifact.status,
                            freshness=freshness,
                        )
                    )
            # Memory follows ``limit`` rather than the number of artifacts.
            found.sort(key=lambda item: (item.freshness.decay_weight, item.artifact_id))
            del found[limit:]
        return tuple(found)

    async def history(self, request: ReassessmentHistoryRequest) -> tuple[Reassessment, ...]:
        """Return the reassessments of knowledge, oldest first."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "temporal.history"
        )
        records = await self._runtime.store.find(
            Reassessment, request.scope, field="artifact", value=request.artifact_id
        )
        return tuple(sorted(records, key=lambda record: (record.at, record.id)))

    async def reassess(self, request: ReassessKnowledgeRequest) -> ReassessmentResult:
        """Reassess knowledge; changes create new versions and never erase history."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.LEARN, "temporal.reassess"
        )
        bound = self._runtime.config.limits.max_reassessment_records
        if request.artifact_ids:
            self._check_bound(len(request.artifact_ids))
            artifacts = [
                await self._ledger.require(request.scope, aid)
                for aid in sorted(request.artifact_ids)
            ]
        elif request.trigger is ReassessmentTrigger.CHANGE:
            affected = {}
            for attribute in sorted(request.changes):
                for artifact in await self._ledger.find(
                    request.scope, field="dependency", value=attribute, limit=bound + 1
                ):
                    affected[artifact.id] = artifact
                    self._check_bound(len(affected))
            artifacts = list(affected.values())
        else:
            return await self.sweep(
                request.scope,
                request.trigger,
                request.reason,
                actor=request.principal or "learnweave",
                require_review=request.require_review,
            )
        return await self.run(
            artifacts,
            request.trigger,
            request.reason,
            actor=request.principal or "learnweave",
            changes=request.changes,
            require_review=request.require_review,
        )

    async def pages(
        self, scope: Scope, *, below: str | None = None, size: int | None = None
    ) -> AsyncGenerator[list[KnowledgeArtifact]]:
        """Yield every artifact of a scope below ``below``, in descending id pages.

        Pages hold at most ``size`` artifacts, ``max_reassessment_records`` by
        default, so memory follows the page size rather than the scope size.
        """
        size = size or self._runtime.config.limits.max_reassessment_records
        while True:
            page = await self._runtime.store.page(
                KnowledgeArtifact,
                scope,
                field="key",
                limit=size,
                below=None if below is None else (below, below),
            )
            if page:
                yield page
            if len(page) < size:
                return
            below = page[-1].id

    async def sweep(
        self,
        scope: Scope,
        trigger: ReassessmentTrigger,
        reason: str,
        *,
        actor: str,
        require_review: bool = False,
    ) -> ReassessmentResult:
        """Reassess the next batch of every governed artifact, continuing a stored sweep.

        Progress is stored after each batch, so a sweep larger than
        ``max_reassessment_records``, or interrupted by a crash or timeout,
        continues on the next call from any process sharing the storage. A
        crash after a batch and before its progress was stored repeats that
        batch, which records its reassessments again.

        Raises:
            ConflictError: Another caller advanced the same sweep concurrently.
        """
        store = self._runtime.store
        bound = self._runtime.config.limits.max_reassessment_records
        found = await store.get_with_revision(ReassessmentSweep, scope, trigger.value)
        progress, revision = found if found is not None else (None, 0)
        batch = await store.page(
            KnowledgeArtifact,
            scope,
            field="key",
            limit=bound + 1,
            below=None if progress is None else (progress.below, progress.below),
        )
        more = len(batch) > bound
        del batch[bound:]
        result = await self.run(batch, trigger, reason, actor=actor, require_review=require_review)
        if more:
            done = len(result.reassessments)
            advanced = ReassessmentSweep(
                id=trigger.value,
                scope=scope,
                trigger=trigger,
                below=batch[-1].id,
                started_at=self._runtime.clock() if progress is None else progress.started_at,
                batches=1 if progress is None else progress.batches + 1,
                reassessed=done if progress is None else progress.reassessed + done,
            )
            await store.commit([Store.put(advanced, expected_revision=revision)])
        elif progress is not None:
            await store.commit([Store.delete(ReassessmentSweep, scope, trigger.value)])
        return result.model_copy(update={"complete": not more})

    def _check_bound(self, size: int) -> None:
        bound = self._runtime.config.limits.max_reassessment_records
        if size > bound:
            raise InvalidRequestError(
                f"reassessment exceeds max_reassessment_records ({bound}); "
                "raise the limit or reassess explicit artifact batches"
            )

    async def run(
        self,
        artifacts: Iterable[KnowledgeArtifact],
        trigger: ReassessmentTrigger,
        reason: str,
        *,
        actor: str,
        changes: Context | None = None,
        require_review: bool = False,
    ) -> ReassessmentResult:
        """Reassess the given artifacts; used by request handlers and orchestration."""
        unique = {artifact.id: artifact for artifact in artifacts}
        records = []
        for artifact_id in sorted(unique):
            current = await self._ledger.get(unique[artifact_id].scope, artifact_id)
            if current is not None:
                records.append(
                    await self._reassess(
                        current,
                        trigger,
                        reason,
                        actor,
                        changes or {},
                        require_review=require_review,
                    )
                )
        return ReassessmentResult(reassessments=tuple(records))

    async def on_evidence(
        self, scope: Scope, subjects: tuple[str, ...], principal: str | None
    ) -> tuple[str, ...]:
        """Reassess knowledge affected by newly recorded evidence."""
        artifacts = await self.linked(scope, subjects)
        result = await self.run(
            artifacts,
            ReassessmentTrigger.EVIDENCE,
            "new evidence was recorded",
            actor=principal or "learnweave",
        )
        return tuple(record.artifact_id for record in result.reassessments)

    async def on_patterns(
        self, scope: Scope, pattern_ids: Iterable[str] | None, actor: str
    ) -> ReassessmentResult:
        """Reassess knowledge whose patterns lost support, including after a replay."""
        if pattern_ids is None:
            pattern_ids = {
                ref.split("@", 1)[0]
                async for page in self.pages(scope)
                for artifact in page
                if artifact.status in _USABLE
                for ref in artifact.source_pattern_ids
            }
        records: list[Reassessment] = []
        for pattern_id in sorted(set(pattern_ids)):
            pattern = await self._runtime.store.get(Pattern, scope, pattern_id)
            if pattern is None or pattern.status is PatternStatus.ELIGIBLE_FOR_SYNTHESIS:
                continue
            linked = [
                artifact
                for artifact in await self._ledger.find(scope, field="pattern", value=pattern_id)
                if artifact.status in _USABLE
            ]
            if not pattern.stability.stable:
                trigger, reason = (
                    ReassessmentTrigger.DRIFT,
                    f"source pattern drifted ({pattern.status_reason})",
                )
            else:
                trigger, reason = (
                    ReassessmentTrigger.EVIDENCE,
                    f"source pattern is {pattern.status.value}: {pattern.status_reason}",
                )
            result = await self.run(linked, trigger, reason, actor=actor, require_review=True)
            records.extend(result.reassessments)
        return ReassessmentResult(reassessments=tuple(records))

    async def linked(self, scope: Scope, subjects: Iterable[str]) -> list[KnowledgeArtifact]:
        """Return the bounded set of knowledge linked to the supplied subjects."""
        found: dict[str, KnowledgeArtifact] = {}
        bound = self._runtime.config.limits.max_reassessment_records
        for subject in subjects:
            if (artifact := await self._ledger.get(scope, subject)) is not None:
                found[artifact.id] = artifact
                self._check_bound(len(found))
            for field in ("pattern", "evidence"):
                for artifact in await self._ledger.find(
                    scope, field=field, value=subject, limit=bound + 1
                ):
                    found[artifact.id] = artifact
                    self._check_bound(len(found))
        return list(found.values())

    async def _reassess(
        self,
        current: KnowledgeArtifact,
        trigger: ReassessmentTrigger,
        reason: str,
        actor: str,
        changes: Context,
        *,
        require_review: bool,
    ) -> Reassessment:
        now = self._runtime.clock()
        config = self._runtime.config.temporal
        freshness = assess_freshness(config, current, at=now)
        reasons = [reason, *freshness.reasons]

        def record(decision: ReassessmentDecision, after: KnowledgeArtifact) -> Reassessment:
            return Reassessment(
                id=new_id("rea"),
                scope=current.scope,
                artifact_id=current.id,
                trigger=trigger,
                decision=decision,
                from_version=current.version,
                to_version=after.version,
                from_status=current.status,
                to_status=after.status,
                freshness=freshness,
                reasons=tuple(reasons),
                actor=actor,
                at=now,
            )

        async def write(
            decision: ReassessmentDecision, status: KnowledgeStatus, **changes_: object
        ) -> Reassessment:
            text = "; ".join(reasons)
            # The record is computed before the write so it can be committed atomically with the new version.
            after = current.evolve(
                status=status, status_reason=text, version=current.version + 1, **changes_
            )
            reassessment = record(decision, after)
            await self._ledger.write(
                after,
                current,
                action=f"knowledge.reassessed.{decision.value}",
                actor=actor,
                reason=text,
                extra=[Store.insert(reassessment)],
            )
            return reassessment

        async def keep(decision: ReassessmentDecision) -> Reassessment:
            reassessment = record(decision, current)
            await self._runtime.store.commit([Store.insert(reassessment)])
            return reassessment

        if current.status.is_terminal or current.status is KnowledgeStatus.CANDIDATE:
            reasons.append(f"knowledge is {current.status.value}")
            return await keep(ReassessmentDecision.SKIPPED)
        if freshness.state in _OUT_OF_BOUNDS and current.status not in _IN_REVIEW:
            return await write(ReassessmentDecision.EXPIRED, KnowledgeStatus.RETIRED)
        check = await self._assessor.check_artifact(current)
        evidence = {"evidence": check.assessment, "confidence": check.confidence}
        evidence_changed = _composition(check.assessment) != _composition(current.evidence)
        if check.critical_contradiction and current.status in _USABLE:
            reasons.append("critical contradicting evidence")
            return await write(
                ReassessmentDecision.SUSPENDED, KnowledgeStatus.SUSPENDED, **evidence
            )
        changed = sorted(
            attribute
            for attribute, value in changes.items()
            if attribute in current.dependencies and current.dependencies[attribute] != value
        )
        if changed:
            reasons.extend(
                f"{attribute} changed from {current.dependencies[attribute]!r} to {changes[attribute]!r}"
                for attribute in changed
            )
        if current.status in _IN_REVIEW:
            status, routed = routed_status(check)
            if status is KnowledgeStatus.VALIDATED:
                status = KnowledgeStatus.PENDING_REVIEW if changed or require_review else status
            if status is not current.status:
                reasons.append(routed)
                return await write(ReassessmentDecision.REROUTED, status, **evidence)
            if evidence_changed:
                reasons.append("the evidence changed; the review sees the current assessment")
                return await write(ReassessmentDecision.EVIDENCE_UPDATED, status, **evidence)
            return await keep(ReassessmentDecision.UNCHANGED)
        if current.status is KnowledgeStatus.SUSPENDED:
            reasons.append(
                "evidence meets policy; a governor may reactivate it"
                if check.met and not check.critical_contradiction
                else "remains suspended"
            )
            if evidence_changed:
                return await write(
                    ReassessmentDecision.EVIDENCE_UPDATED, KnowledgeStatus.SUSPENDED, **evidence
                )
            return await keep(ReassessmentDecision.UNCHANGED)
        newest = check.assessment.newest_evidence_at
        before = current.evidence
        newer_evidence = check.assessment.supporting > before.supporting or (
            newest is not None
            and (before.newest_evidence_at is None or newest > before.newest_evidence_at)
        )
        if not check.met:
            reasons.extend(check.failures)
        if (
            not check.met
            or changed
            or require_review
            or (trigger is ReassessmentTrigger.CHANGE and not current.dependencies and changes)
        ):
            return await write(
                ReassessmentDecision.REVIEW_REQUIRED, KnowledgeStatus.PENDING_REVIEW, **evidence
            )
        if newer_evidence:
            reasons.append("newer evidence confirms the knowledge")
            return await write(
                ReassessmentDecision.CONFIRMED,
                current.status,
                temporal=schedule(config, current, now=now),
                **evidence,
            )
        if evidence_changed:
            reasons.append("the evidence assessment changed and still meets policy")
            return await write(ReassessmentDecision.EVIDENCE_UPDATED, current.status, **evidence)
        if freshness.review_due or freshness.state is FreshnessState.STALE:
            if current.risk in _SEVERE:
                reasons.append("high-risk knowledge without recent confirmation requires review")
                return await write(
                    ReassessmentDecision.REVIEW_REQUIRED, KnowledgeStatus.PENDING_REVIEW, **evidence
                )
            reasons.append(
                "no recent confirmation; stale does not mean false, so it stays usable with a warning"
            )
            return await keep(ReassessmentDecision.REVIEW_DUE)
        return await keep(ReassessmentDecision.UNCHANGED)


def _composition(assessment: EvidenceAssessment) -> tuple[object, ...]:
    """Return what an assessment is based on, without its time-dependent recency weighting."""
    return (
        assessment.supporting,
        assessment.contradicting,
        assessment.duplicates_ignored,
        assessment.independent_sources,
        assessment.sample_size,
        assessment.verified_share,
        assessment.critical_contradictions,
        assessment.newest_evidence_at,
    )
