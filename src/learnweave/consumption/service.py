"""Knowledge Consumption: index synchronization and qualified retrieval through RetrievalLoom."""

from __future__ import annotations

import asyncio
import logging
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, ClassVar, override

from pydantic import AwareDatetime, Field

from learnweave.core.models import (
    Context,
    FrozenModel,
    Provenance,
    Request,
    RiskLevel,
    Scope,
    compared,
)
from learnweave.core.runtime import Action
from learnweave.errors import IntegrationError, OperationTimeoutError
from learnweave.knowledge.applicability import assess_applicability
from learnweave.knowledge.models import (
    Applicability,
    ApplicabilityAssessment,
    FreshnessAssessment,
    FreshnessState,
    KnowledgeArtifact,
)
from learnweave.knowledge.types import KnowledgeStatus, KnowledgeType
from learnweave.repositories.base import IndexValues, Record, Store, index_of
from learnweave.temporal.assessment import assess_freshness

if TYPE_CHECKING:
    from collections.abc import Awaitable
    from datetime import datetime

    from learnweave.core.runtime import Runtime
    from learnweave.integrations.retrievalloom import IndexHit, RetrievalLoomIndex
    from learnweave.knowledge.ledger import KnowledgeLedger

logger = logging.getLogger("learnweave")
_RISK_ORDER = (RiskLevel.LOW, RiskLevel.MEDIUM, RiskLevel.HIGH, RiskLevel.CRITICAL)


class IndexState(StrEnum):
    """Synchronization state of one artifact in the retrieval index."""

    SYNCED = "synced"
    REMOVED = "removed"
    FAILED = "failed"


class IndexEntry(Record):
    """What LearnWeave believes the retrieval index holds for one artifact.

    Attributes:
        artifact_id: Knowledge artifact.
        indexed_version: Version in the index; ``None`` when absent.
        desired_version: Version that should be in the index; ``None`` when
            the artifact must be absent.
        state: Synchronization state.
        generation: Index instance the state was recorded against.
        attempts: Consecutive failed attempts.
        last_error: Type of the last failure.
        updated_at: Last change.
    """

    KIND: ClassVar[str] = "index_entry"
    artifact_id: str
    indexed_version: int | None
    desired_version: int | None
    state: IndexState
    generation: str | None = None
    attempts: int = 0
    last_error: str | None = None
    updated_at: AwareDatetime

    @override
    def index_values(self) -> IndexValues:
        return index_of(state=self.state.value)


class ConsumerPolicy(FrozenModel):
    """Requirements a consumer places on knowledge it receives.

    Attributes:
        knowledge_types: Only these types; empty accepts all.
        min_confidence: Minimum claim confidence.
        min_evidence_strength: Minimum evidence strength.
        max_risk: Highest acceptable risk level.
        require_fresh: Exclude knowledge that is stale or due for review.
        allow_unknown_applicability: Include knowledge whose applicability
            cannot be determined from the provided context.
    """

    knowledge_types: frozenset[KnowledgeType] = frozenset()
    min_confidence: Annotated[float, Field(ge=0.0, le=1.0)] = 0.0
    min_evidence_strength: Annotated[float, Field(ge=0.0, le=1.0)] = 0.0
    max_risk: RiskLevel = RiskLevel.CRITICAL
    require_fresh: bool = False
    allow_unknown_applicability: bool = False


class RetrieveKnowledgeRequest(Request):
    """Retrieve qualified knowledge for a consumer.

    Attributes:
        scope: Scope to retrieve from.
        query: What the consumer needs.
        context: The consumer's situation, used to check applicability.
        top_k: Most items returned.
        policy: Consumer requirements.
        at: Time the knowledge must be valid at; defaults to now.
    """

    scope: Scope
    query: Annotated[str, Field(min_length=1, max_length=4_000)]
    context: Context = {}
    top_k: Annotated[int, Field(ge=1, le=200)] = 5
    policy: ConsumerPolicy = ConsumerPolicy()
    at: AwareDatetime | None = None


class RetrievalReference(FrozenModel):
    """Where RetrievalLoom found the knowledge; relevance, not truth."""

    source_uri: str
    relevance: float
    index_version: int


class QualifiedKnowledge(FrozenModel):
    """Knowledge that passed every authoritative check.

    Attributes:
        artifact: Authoritative current version.
        applicability: Applicability in the consumer context.
        freshness: Temporal state.
        retrieval: Retrieval reference.
        warnings: Caveats the consumer should consider.
    """

    artifact: KnowledgeArtifact
    applicability: ApplicabilityAssessment
    freshness: FreshnessAssessment
    retrieval: RetrievalReference
    warnings: tuple[str, ...] = ()

    @property
    def provenance(self) -> Provenance:
        """Return the provenance of the knowledge."""
        return self.artifact.provenance


class ExclusionReason(StrEnum):
    """Why a retrieved reference was not returned."""

    NOT_FOUND = "not_found"
    STALE_INDEX = "stale_index"
    NOT_ACTIVE = "not_active"
    SCOPE_MISMATCH = "scope_mismatch"
    REASSESSMENT_PENDING = "reassessment_pending"
    NOT_APPLICABLE = "not_applicable"
    UNKNOWN_APPLICABILITY = "unknown_applicability"
    TEMPORALLY_INVALID = "temporally_invalid"
    NOT_FRESH = "not_fresh"
    CONSUMER_POLICY = "consumer_policy"


class Exclusion(FrozenModel):
    """A retrieved reference that failed an authoritative check."""

    artifact_id: str
    reason: ExclusionReason
    detail: str


class RetrievedKnowledge(FrozenModel):
    """Result of a knowledge retrieval.

    Attributes:
        items: Qualified knowledge, most relevant first.
        excluded: References rejected by authoritative checks.
        warnings: Warnings about the retrieval itself.
        retrieval_status: RetrievalLoom's result status.
    """

    items: tuple[QualifiedKnowledge, ...]
    excluded: tuple[Exclusion, ...] = ()
    warnings: tuple[str, ...] = ()
    retrieval_status: str


class ReconcileIndexRequest(Request):
    """Bring the retrieval index in line with authoritative knowledge state.

    Attributes:
        scope: Scope to reconcile.
        verify: Re-index every active artifact even when RetrievalLoom
            already holds exactly the expected documents, to repair
            content changed outside LearnWeave.
    """

    scope: Scope
    verify: bool = False


class ReconciliationStatus(StrEnum):
    """Overall state of a reconciliation pass."""

    RECONCILED = "reconciled"
    """Every required entry is synchronized with the current index generation."""
    PARTIAL = "partial"
    """Some entries were synchronized and others failed; they are retried."""
    FAILED = "failed"
    """Nothing that needed synchronizing could be synchronized; retried later."""


class ReconcileReport(FrozenModel):
    """Result of reconciling the retrieval index.

    Attributes:
        indexed: Artifacts indexed or re-indexed.
        removed: Artifacts removed from the index.
        failed: Artifacts that could not be synchronized and will be retried.
        generation: Index generation the pass reconciled against.
        foreign: Documents unknown to LearnWeave, for example written
            directly to the collection or left behind by erased knowledge,
            that were purged from the index.
        generation: Index generation the pass reconciled against.
        expected_documents: Active artifacts the index should hold.
        index_documents: Active documents RetrievalLoom held after the pass;
            ``None`` when they were not checked or could not be read.
        exact: Whether the index was checked by listing document ids;
            ``False`` when only RetrievalLoom's document count was available,
            for example because the access policy does not grant listing.
        missing: Active artifacts still absent from the index after repair.
        unexpected: Documents still in the index after repair that should
            not be, for example written concurrently by another process.
    """

    indexed: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
    foreign: tuple[str, ...] = ()
    generation: str | None = None
    expected_documents: int | None = None
    index_documents: int | None = None
    exact: bool = False
    missing: tuple[str, ...] = ()
    unexpected: tuple[str, ...] = ()

    @property
    def verified(self) -> bool:
        """Return whether RetrievalLoom holds exactly the expected documents.

        With ``exact``, the listed ids equal the active artifacts. Otherwise
        only the counts were compared. Retrieval never returns documents it
        cannot resolve: every hit is checked against authoritative state.
        """
        return (
            self.index_documents is not None
            and self.index_documents == self.expected_documents
            and not self.missing
            and not self.unexpected
        )

    @property
    def status(self) -> ReconciliationStatus:
        """Return whether the pass fully, partially or not at all reconciled the scope."""
        if not self.failed:
            return ReconciliationStatus.RECONCILED
        if self.indexed or self.removed:
            return ReconciliationStatus.PARTIAL
        return ReconciliationStatus.FAILED


class ConsumptionService:
    """Knowledge Consumption domain."""

    def __init__(
        self, runtime: Runtime, ledger: KnowledgeLedger, index: RetrievalLoomIndex
    ) -> None:
        self._runtime = runtime
        self._ledger = ledger
        self._index = index
        # Scope key -> index generation it was last fully reconciled against.
        self._reconciled: dict[str, str] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def on_change(
        self, previous: KnowledgeArtifact | None, current: KnowledgeArtifact
    ) -> None:
        """Synchronize one changed artifact with the index."""
        was_indexed = previous is not None and previous.status is KnowledgeStatus.ACTIVE
        if current.status is KnowledgeStatus.ACTIVE or was_indexed:
            await self._sync_latest(current.scope, {current.id})

    async def reconcile(self, request: ReconcileIndexRequest) -> ReconcileReport:
        """Index every active artifact at its current version and remove everything else."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.MAINTAIN, "knowledge.reconcile"
        )
        return await self.reconcile_scope(request.scope, verify=request.verify)

    async def reconcile_scope(self, scope: Scope, *, verify: bool = False) -> ReconcileReport:
        """Reconcile one scope; used by maintenance and lazily before retrieval.

        The scope counts as reconciled only when every required entry was
        synchronized with the current index generation; otherwise the next
        retrieval reconciles again and retries the failed entries, which
        are also persisted as failed so a restarted process retries them.

        After synchronizing, the ids RetrievalLoom lists as active are
        compared with the active artifacts. Missing artifacts are indexed
        again, inactive knowledge is removed and documents LearnWeave does
        not know are purged; ``verify`` re-indexes every active artifact.
        When listing is unavailable, only the document count is compared,
        and a difference re-indexes every active artifact.
        """
        lock = self._locks.setdefault(scope.key, asyncio.Lock())
        async with lock:
            store = self._runtime.store
            artifacts = {artifact.id: artifact for artifact in await self._ledger.find(scope)}
            entries = {entry.artifact_id: entry for entry in await store.find(IndexEntry, scope)}
            generation = self._index.generation
            stale = [
                artifact
                for artifact in artifacts.values()
                if _desired(artifact) != _indexed(entries.get(artifact.id), generation)
                or (
                    entries.get(artifact.id) is not None
                    and entries[artifact.id].state is IndexState.FAILED
                )
            ]
            orphans = [
                entry.artifact_id
                for entry in entries.values()
                if entry.artifact_id not in artifacts
                and (entry.indexed_version is not None or entry.state is IndexState.FAILED)
            ]
            report = await self._sync(scope, stale, orphans=orphans)
            active = [a for a in artifacts.values() if _desired(a) is not None]
            if report.status is ReconciliationStatus.RECONCILED:
                listed = await self._list(scope)
                if listed is not None:
                    report = await self._repair(scope, report, active, listed, verify=verify)
                    if report.status is ReconciliationStatus.RECONCILED:
                        self._reconciled[scope.key] = generation
                    return report.model_copy(
                        update={"generation": generation, "expected_documents": len(active)}
                    )
                count = await self._count(scope)
                if verify or (count is not None and count != len(active)):
                    repair = await self._sync(scope, active)
                    report = report.model_copy(
                        update={
                            "indexed": tuple(sorted({*report.indexed, *repair.indexed})),
                            "failed": repair.failed,
                        }
                    )
                    count = await self._count(scope)
                report = report.model_copy(update={"index_documents": count})
            if report.status is ReconciliationStatus.RECONCILED:
                self._reconciled[scope.key] = generation
            return report.model_copy(
                update={"generation": generation, "expected_documents": len(active)}
            )

    async def erase(self, scope: Scope, artifact_ids: list[str]) -> tuple[str, ...]:
        """Erase every indexed version of artifacts, then re-index those still active.

        Used when source experiences are deleted: earlier versions of
        derived knowledge are purged from RetrievalLoom, not only marked
        deleted, and current active versions are indexed again.

        Returns:
            Artifacts whose erasure failed; repeating the call retries them.
        """
        if not artifact_ids:
            return ()
        lock = self._locks.setdefault(scope.key, asyncio.Lock())
        async with lock:
            error = await self._attempt(self._index.purge(scope, artifact_ids))
            if error is not None:
                self._reconciled.pop(scope.key, None)
                return tuple(sorted(artifact_ids))
            artifacts, gone = [], []
            for aid in sorted(artifact_ids):
                artifact = await self._ledger.get(scope, aid)
                if artifact is not None and _desired(artifact) is not None:
                    artifacts.append(artifact)
                else:
                    gone.append(aid)
            # Purged documents are already absent; removal only records that state.
            await self._sync(scope, artifacts, orphans=gone)
            return ()

    async def residue(self, scope: Scope, artifact_ids: list[str]) -> tuple[str, ...] | None:
        """Erase and return inactive artifacts that RetrievalLoom still stored.

        A probe for erasure verification: a purge reports which documents it
        found, so purging inactive knowledge shows whether any of it
        remained, and removes it. Active artifacts are not probed, since
        their current version is meant to be indexed.

        Returns:
            Inactive artifacts that were still stored, or ``None`` when
            RetrievalLoom could not be reached.
        """
        inactive = []
        for aid in sorted(artifact_ids):
            artifact = await self._ledger.get(scope, aid)
            if artifact is None or _desired(artifact) is None:
                inactive.append(aid)
        if not inactive:
            return ()
        try:
            return await self._index.purge(scope, inactive)
        except (IntegrationError, OperationTimeoutError):
            return None

    async def _repair(
        self,
        scope: Scope,
        report: ReconcileReport,
        active: list[KnowledgeArtifact],
        listed: frozenset[str],
        *,
        verify: bool,
    ) -> ReconcileReport:
        """Repair the differences between listed documents and active artifacts."""
        expected = {artifact.id for artifact in active}
        targets = (expected | listed) if verify else (expected ^ listed)
        known, foreign = [], []
        for aid in sorted(targets):
            # Re-read so a change committed since the pass started is not undone.
            artifact = await self._ledger.get(scope, aid)
            if artifact is None:
                foreign.append(aid)
            else:
                known.append(artifact)
        repair = await self._sync(scope, known) if known else ReconcileReport()
        failed = list(repair.failed)
        purged: tuple[str, ...] = ()
        if foreign:
            error = await self._attempt(self._index.purge(scope, foreign))
            if error is None:
                purged = tuple(foreign)
            else:
                failed.extend(foreign)
        report = report.model_copy(
            update={
                "indexed": tuple(sorted({*report.indexed, *repair.indexed})),
                "removed": tuple(sorted({*report.removed, *repair.removed})),
                "failed": tuple(sorted(failed)),
                "foreign": purged,
            }
        )
        if failed:
            self._reconciled.pop(scope.key, None)
        after = await self._list(scope)
        if after is None:
            return report
        return report.model_copy(
            update={
                "exact": True,
                "index_documents": len(after),
                "missing": tuple(sorted(expected - after)),
                "unexpected": tuple(sorted(after - expected)),
            }
        )

    async def _list(self, scope: Scope) -> frozenset[str] | None:
        try:
            return await self._index.active_ids(scope)
        except (IntegrationError, OperationTimeoutError) as failure:
            logger.warning(
                "retrieval index listing unavailable", extra={"error": type(failure).__name__}
            )
            return None

    async def _count(self, scope: Scope) -> int | None:
        try:
            return await self._index.active_count(scope)
        except (IntegrationError, OperationTimeoutError) as failure:
            logger.warning(
                "retrieval index status unavailable", extra={"error": type(failure).__name__}
            )
            return None

    async def retrieve(self, request: RetrieveKnowledgeRequest) -> RetrievedKnowledge:
        """Retrieve through RetrievalLoom and return only authoritatively qualified knowledge."""
        runtime = self._runtime
        await runtime.authorize(request.principal, request.scope, Action.READ, "knowledge.retrieve")
        warnings: list[str] = []
        if self._reconciled.get(request.scope.key) != self._index.generation:
            report = await self.reconcile_scope(request.scope)
            if report.failed:
                warnings.append(
                    f"{len(report.failed)} artifacts could not be synchronized with the index"
                )
        config = runtime.config.retrieval
        top_k = min(request.top_k * config.candidate_multiplier, config.max_top_k)
        outcome = await self._index.search(
            request.scope,
            request.query,
            top_k=top_k,
            knowledge_types=request.policy.knowledge_types,
        )
        warnings.extend(outcome.warnings)
        at = request.at or runtime.clock()
        items: list[QualifiedKnowledge] = []
        excluded: list[Exclusion] = []
        resync: set[str] = set()
        missing: set[str] = set()
        for hit in outcome.hits:
            if len(items) >= request.top_k:
                break
            artifact = await self._ledger.get(request.scope, hit.artifact_id)
            if artifact is None:
                resync.add(hit.artifact_id)
                excluded.append(
                    _exclude(hit.artifact_id, ExclusionReason.NOT_FOUND, "no authoritative record")
                )
                continue
            # Custom repositories may not partition by scope; never trust that they do.
            if artifact.scope != request.scope:
                excluded.append(
                    _exclude(artifact.id, ExclusionReason.SCOPE_MISMATCH, "different scope")
                )
                continue
            if artifact.status is not KnowledgeStatus.ACTIVE:
                resync.add(artifact.id)
                excluded.append(
                    _exclude(
                        artifact.id,
                        ExclusionReason.NOT_ACTIVE,
                        f"knowledge is {artifact.status.value}",
                    )
                )
                continue
            if hit.version != artifact.version:
                resync.add(artifact.id)
                excluded.append(
                    _exclude(
                        artifact.id,
                        ExclusionReason.STALE_INDEX,
                        f"index holds version {hit.version}, authoritative version is {artifact.version}",
                    )
                )
                continue
            if blocker := await self._ledger.source_blocker(artifact):
                excluded.append(
                    _exclude(
                        artifact.id,
                        ExclusionReason.REASSESSMENT_PENDING,
                        blocker,
                    )
                )
                continue
            qualified = self._qualify(artifact, hit, request, at, excluded, missing)
            if qualified is not None:
                items.append(qualified)
        if missing:
            warnings.append(
                "knowledge was excluded because the context lacks "
                + ", ".join(sorted(missing))
                + "; supply it, or set allow_unknown_applicability in the consumer policy"
            )
        if resync:
            await self._sync_latest(request.scope, resync)
        return RetrievedKnowledge(
            items=tuple(items),
            excluded=tuple(excluded),
            warnings=tuple(warnings),
            retrieval_status=outcome.status,
        )

    def _qualify(
        self,
        artifact: KnowledgeArtifact,
        hit: IndexHit,
        request: RetrieveKnowledgeRequest,
        at: datetime,
        excluded: list[Exclusion],
        missing: set[str],
    ) -> QualifiedKnowledge | None:
        policy = request.policy
        applicability = assess_applicability(artifact.conditions, request.context)
        if applicability.result is Applicability.NOT_APPLICABLE:
            excluded.append(
                _exclude(
                    artifact.id, ExclusionReason.NOT_APPLICABLE, "; ".join(applicability.violated)
                )
            )
            return None
        if applicability.result is Applicability.UNKNOWN and not policy.allow_unknown_applicability:
            missing.update(
                c.attribute for c in artifact.conditions if c.attribute not in request.context
            )
            excluded.append(
                _exclude(
                    artifact.id,
                    ExclusionReason.UNKNOWN_APPLICABILITY,
                    "context does not show whether " + "; ".join(applicability.unknown),
                )
            )
            return None
        freshness = assess_freshness(self._runtime.config.temporal, artifact, at=at)
        if not freshness.usable:
            excluded.append(
                _exclude(artifact.id, ExclusionReason.TEMPORALLY_INVALID, freshness.state.value)
            )
            return None
        if policy.require_fresh and (
            freshness.state is not FreshnessState.FRESH or freshness.review_due
        ):
            excluded.append(_exclude(artifact.id, ExclusionReason.NOT_FRESH, freshness.state.value))
            return None
        failures = []
        if policy.knowledge_types and artifact.knowledge_type not in policy.knowledge_types:
            failures.append(f"type {artifact.knowledge_type.value} not requested")
        if artifact.confidence.value < policy.min_confidence:
            value, floor = compared(artifact.confidence.value, policy.min_confidence)
            failures.append(f"confidence {value} below {floor}")
        if artifact.evidence.strength < policy.min_evidence_strength:
            value, floor = compared(artifact.evidence.strength, policy.min_evidence_strength)
            failures.append(f"evidence strength {value} below {floor}")
        if _RISK_ORDER.index(artifact.risk) > _RISK_ORDER.index(policy.max_risk):
            failures.append(f"risk {artifact.risk.value} above {policy.max_risk.value}")
        if failures:
            excluded.append(
                _exclude(artifact.id, ExclusionReason.CONSUMER_POLICY, "; ".join(failures))
            )
            return None
        warnings = list(freshness.reasons)
        if applicability.result is Applicability.UNKNOWN:
            warnings.append("applicability unknown: " + "; ".join(applicability.unknown))
        if artifact.contradicts:
            warnings.append(
                f"contradicted by {len(artifact.contradicts)} other knowledge artifacts"
            )
        if artifact.evidence.contradicting:
            warnings.append(
                f"{artifact.evidence.contradicting} contradicting evidence records exist"
            )
        return QualifiedKnowledge(
            artifact=artifact,
            applicability=applicability,
            freshness=freshness,
            retrieval=RetrievalReference(
                source_uri=hit.source_uri, relevance=hit.score, index_version=hit.index_version
            ),
            warnings=tuple(warnings),
        )

    async def _sync_latest(self, scope: Scope, artifact_ids: set[str]) -> None:
        """Serialize local index writes and resolve notifications against current state."""
        lock = self._locks.setdefault(scope.key, asyncio.Lock())
        async with lock:
            artifacts, orphans = [], []
            for aid in sorted(artifact_ids):
                artifact = await self._ledger.get(scope, aid)
                if artifact is None:
                    orphans.append(aid)
                else:
                    artifacts.append(artifact)
            await self._sync(scope, artifacts, orphans=orphans)

    async def _sync(
        self, scope: Scope, artifacts: list[KnowledgeArtifact], *, orphans: list[str] | None = None
    ) -> ReconcileReport:
        desired = {artifact.id: _desired(artifact) for artifact in artifacts}
        desired |= dict.fromkeys(orphans or [], None)
        add = [artifact for artifact in artifacts if desired[artifact.id] is not None]
        drop = sorted(artifact_id for artifact_id, version in desired.items() if version is None)
        errors: dict[str, str | None] = {}
        if add:
            error = await self._attempt(self._index.upsert(scope, add))
            errors |= dict.fromkeys((artifact.id for artifact in add), error)
        if drop:
            error = await self._attempt(self._index.remove(scope, drop))
            errors |= dict.fromkeys(drop, error)
        store = self._runtime.store
        now = self._runtime.clock()
        operations = []
        for artifact_id, error in errors.items():
            found = await store.get_with_revision(IndexEntry, scope, artifact_id)
            entry, revision = found if found is not None else (None, 0)
            version = desired[artifact_id]
            if error is None:
                new = IndexEntry(
                    id=artifact_id,
                    scope=scope,
                    artifact_id=artifact_id,
                    indexed_version=version,
                    desired_version=version,
                    state=IndexState.SYNCED if version is not None else IndexState.REMOVED,
                    generation=self._index.generation,
                    updated_at=now,
                )
            else:
                new = IndexEntry(
                    id=artifact_id,
                    scope=scope,
                    artifact_id=artifact_id,
                    indexed_version=None if entry is None else entry.indexed_version,
                    desired_version=version,
                    state=IndexState.FAILED,
                    generation=None if entry is None else entry.generation,
                    attempts=(0 if entry is None else entry.attempts) + 1,
                    last_error=error,
                    updated_at=now,
                )
            operations.append(Store.put(new, expected_revision=revision))
        await store.commit(operations)
        if any(error is not None for error in errors.values()):
            # A later retrieval must reconcile again and retry the failures.
            self._reconciled.pop(scope.key, None)
        return ReconcileReport(
            indexed=tuple(
                aid for aid, error in errors.items() if error is None and desired[aid] is not None
            ),
            removed=tuple(
                aid for aid, error in errors.items() if error is None and desired[aid] is None
            ),
            failed=tuple(aid for aid, error in errors.items() if error is not None),
        )

    async def _attempt(self, call: Awaitable[object]) -> str | None:
        try:
            await call
        except (IntegrationError, OperationTimeoutError) as failure:
            logger.warning(
                "retrieval index synchronization failed", extra={"error": type(failure).__name__}
            )
            return type(failure).__name__
        return None


def _desired(artifact: KnowledgeArtifact) -> int | None:
    return artifact.version if artifact.status is KnowledgeStatus.ACTIVE else None


def _indexed(entry: IndexEntry | None, generation: str) -> int | None:
    if entry is None or entry.generation != generation:
        return None
    return entry.indexed_version


def _exclude(artifact_id: str, reason: ExclusionReason, detail: str) -> Exclusion:
    return Exclusion(artifact_id=artifact_id, reason=reason, detail=detail)


__all__ = [
    "ConsumerPolicy",
    "ConsumptionService",
    "Exclusion",
    "ExclusionReason",
    "IndexEntry",
    "IndexState",
    "QualifiedKnowledge",
    "ReconcileIndexRequest",
    "ReconcileReport",
    "ReconciliationStatus",
    "RetrieveKnowledgeRequest",
    "RetrievedKnowledge",
]
