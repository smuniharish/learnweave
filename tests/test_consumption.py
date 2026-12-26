"""Knowledge consumption: index synchronization and authoritative qualification."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from retrievalloom import DocumentIdPage, EngineSetup, ListDocumentIdsRequest, RetrievalEngine

from learnweave import LearnWeaveConfig
from learnweave.config import OperationLimits, RetryPolicy, StorageConfig
from learnweave.consumption import (
    ConsumerPolicy,
    ExclusionReason,
    ReconcileIndexRequest,
    ReconciliationStatus,
    RetrieveKnowledgeRequest,
)
from learnweave.consumption.service import IndexEntry, IndexState
from learnweave.core import Condition, Provenance, RiskLevel, SourceKind
from learnweave.errors import StorageError
from learnweave.evidence import (
    EvidenceInput,
    EvidenceRelation,
    EvidenceType,
    RecordEvidenceRequest,
    Statistic,
)
from learnweave.experiences import VerificationStatus
from learnweave.governance import (
    ChangeLifecycleRequest,
    LifecycleAction,
    SupersedeKnowledgeRequest,
)
from learnweave.knowledge import Applicability, FreshnessState, KnowledgeStatus, KnowledgeType
from learnweave.learning import ProposeKnowledgeRequest
from learnweave.repositories import InMemoryRepository, SQLiteRepository
from learnweave.repositories.base import Store
from tests.support import OTHER_SCOPE, SCOPE, approve, current

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from learnweave import LearnWeave, Scope
    from learnweave.consumption import RetrievedKnowledge
    from learnweave.knowledge import KnowledgeArtifact
    from tests.conftest import Factory
    from tests.support import Clock

FAST = LearnWeaveConfig(limits=OperationLimits(retry=RetryPolicy(max_attempts=1)))
CLAIM = "Warm the deployment cache before rolling out the payments service"
QUERY = "warm deployment cache payments"


@pytest.fixture
async def engine() -> AsyncIterator[RetrievalEngine]:
    """A caller-owned RetrievalLoom engine."""
    engine = RetrievalEngine(EngineSetup())
    await engine.initialize()
    yield engine
    await engine.close()


def break_engine(monkeypatch: pytest.MonkeyPatch, engine: RetrievalEngine, operation: str) -> None:
    """Make one engine operation fail with a foreign error."""

    async def fail(request: object) -> None:
        raise RuntimeError("index unavailable")

    monkeypatch.setattr(engine, operation, fail)


async def propose_active(
    lw: LearnWeave,
    clock: Clock,
    claim: str = CLAIM,
    *,
    scope: Scope = SCOPE,
    **fields: Any,
) -> KnowledgeArtifact:
    """Propose evidence-backed knowledge and approve it into the active state."""
    evidence = tuple(
        EvidenceInput(
            type=EvidenceType.EXPERIMENT,
            subject_ids=("deploys",),
            summary=f"{claim}: trial {index}",
            provenance=Provenance(source_id=f"suite-{index}", source_kind=SourceKind.AUTOMATION),
            source_credibility=0.9,
            verification=VerificationStatus.VERIFIED,
            observed_at=clock(),
            reproducible=True,
            statistic=Statistic(sample_size=40, successes=39),
        )
        for index in range(3)
    )
    fields.setdefault("knowledge_type", KnowledgeType.PROCEDURAL)
    proposed = await lw.learning.propose(
        ProposeKnowledgeRequest(
            scope=scope,
            claim=claim,
            subject="deploys",
            explanation="repeated controlled trials",
            evidence=evidence,
            provenance=Provenance(source_id="alice", source_kind=SourceKind.HUMAN),
            **fields,
        )
    )
    active = await approve(lw, proposed)
    assert active.status is KnowledgeStatus.ACTIVE
    return active


async def retrieve(lw: LearnWeave, query: str = QUERY, **fields: Any) -> RetrievedKnowledge:
    fields.setdefault("scope", SCOPE)
    return await lw.knowledge.retrieve(RetrieveKnowledgeRequest(query=query, **fields))


def reasons(result: RetrievedKnowledge) -> dict[str, ExclusionReason]:
    return {item.artifact_id: item.reason for item in result.excluded}


async def test_active_knowledge_is_qualified_with_provenance(lw: LearnWeave, clock: Clock) -> None:
    active = await propose_active(
        lw,
        clock,
        conditions=(Condition(attribute="env", value="prod"),),
        representation={"steps": ["warm cache", "deploy"]},
    )

    found = await retrieve(lw, context={"env": "prod"})

    (item,) = found.items
    assert item.artifact == active
    assert item.provenance == active.provenance
    assert item.applicability.result is Applicability.APPLICABLE
    assert item.freshness.state is FreshnessState.FRESH
    assert item.retrieval.source_uri.endswith(f"{active.id}?version={active.version}")
    assert item.warnings == ()
    assert found.excluded == ()
    assert found.retrieval_status == "complete"


async def test_reconcile_of_synchronized_index_changes_nothing(
    lw: LearnWeave, clock: Clock
) -> None:
    await propose_active(lw, clock)
    report = await lw.knowledge.reconcile_index(ReconcileIndexRequest(scope=SCOPE))
    assert (report.indexed, report.removed, report.failed) == ((), (), ())


async def test_index_holding_an_old_version_is_excluded_and_resynchronized(
    lw: LearnWeave, clock: Clock
) -> None:
    active = await propose_active(lw, clock)
    await retrieve(lw)
    await lw._index.upsert(SCOPE, [active.evolve(version=active.version - 1)])

    stale = await retrieve(lw)
    assert stale.items == ()
    assert reasons(stale) == {active.id: ExclusionReason.STALE_INDEX}

    repaired = await retrieve(lw)
    assert [item.artifact.version for item in repaired.items] == [active.version]


@pytest.mark.parametrize("action", [LifecycleAction.REVOKE, LifecycleAction.SUSPEND])
async def test_withdrawn_knowledge_left_in_the_index_is_never_resurrected(
    make: Factory,
    engine: RetrievalEngine,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    action: LifecycleAction,
) -> None:
    lw = await make(FAST, retrieval_engine=engine)
    active = await propose_active(lw, clock)
    await retrieve(lw)
    with monkeypatch.context() as patch:
        break_engine(patch, engine, "delete")
        await lw.governance.change(
            ChangeLifecycleRequest(
                scope=SCOPE, artifact_id=active.id, action=action, actor="sre", reason="unsafe"
            )
        )
        # The removal retry also fails, so the stale hit must be excluded, not served.
        first = await retrieve(lw)
    assert first.items == ()
    assert reasons(first) == {active.id: ExclusionReason.NOT_ACTIVE}

    # Once the engine recovers, the next retrieval retries reconciliation automatically.
    second = await retrieve(lw)
    assert second.items == ()
    assert second.excluded == ()


async def test_superseded_knowledge_in_the_index_is_excluded(
    make: Factory, engine: RetrievalEngine, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    lw = await make(FAST, retrieval_engine=engine)
    old = await propose_active(lw, clock)
    replacement = await propose_active(lw, clock, "Prewarm caches in canary first")
    await retrieve(lw)
    with monkeypatch.context() as patch:
        break_engine(patch, engine, "delete")
        await lw.governance.supersede(
            SupersedeKnowledgeRequest(
                scope=SCOPE,
                artifact_id=old.id,
                replacement_id=replacement.id,
                actor="sre",
                reason="canary first",
            )
        )
        found = await retrieve(lw)

    assert reasons(found) == {old.id: ExclusionReason.NOT_ACTIVE}
    assert "superseded" in found.excluded[0].detail
    assert (await retrieve(lw)).excluded == ()


async def test_expired_knowledge_is_temporally_invalid(lw: LearnWeave, clock: Clock) -> None:
    active = await propose_active(lw, clock, expires_at=clock() + timedelta(days=1))
    assert (await retrieve(lw)).items != ()

    found = await retrieve(lw, at=clock() + timedelta(days=2))
    assert found.items == ()
    assert reasons(found) == {active.id: ExclusionReason.TEMPORALLY_INVALID}
    assert found.excluded[0].detail == FreshnessState.EXPIRED.value


async def test_orphaned_index_document_is_excluded_and_removed(
    lw: LearnWeave, clock: Clock
) -> None:
    active = await propose_active(lw, clock)
    await retrieve(lw)
    await lw._index.upsert(SCOPE, [active.evolve(id="kn_ghost")])

    found = await retrieve(lw)
    assert [item.artifact.id for item in found.items] == [active.id]
    assert reasons(found) == {"kn_ghost": ExclusionReason.NOT_FOUND}

    again = await retrieve(lw)
    assert again.excluded == ()


async def test_reconcile_removes_index_entries_without_knowledge(
    make: Factory, clock: Clock
) -> None:
    repository = InMemoryRepository()
    lw = await make(repository=repository)
    active = await propose_active(lw, clock)
    await lw._index.upsert(SCOPE, [active.evolve(id="kn_ghost")])
    ghost = IndexEntry(
        id="kn_ghost",
        scope=SCOPE,
        artifact_id="kn_ghost",
        indexed_version=1,
        desired_version=1,
        state=IndexState.SYNCED,
        updated_at=clock(),
    )
    await Store(repository).commit([Store.put(ghost, expected_revision=0)])

    report = await lw.knowledge.reconcile_index(ReconcileIndexRequest(scope=SCOPE))

    assert (report.indexed, report.removed) == ((), ("kn_ghost",))
    found = await retrieve(lw)
    assert found.excluded == ()


async def test_failed_synchronization_is_retried_by_reconcile(
    make: Factory, engine: RetrievalEngine, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    lw = await make(FAST, retrieval_engine=engine)
    await retrieve(lw)
    with monkeypatch.context() as patch:
        break_engine(patch, engine, "ingest")
        active = await propose_active(lw, clock)
        assert (await retrieve(lw)).items == ()
        report = await lw.knowledge.reconcile_index(ReconcileIndexRequest(scope=SCOPE))
        assert report.failed == (active.id,)

    report = await lw.knowledge.reconcile_index(ReconcileIndexRequest(scope=SCOPE))
    assert report.indexed == (active.id,)
    assert [item.artifact.id for item in (await retrieve(lw)).items] == [active.id]


async def test_first_retrieval_warns_when_synchronization_fails(
    make: Factory, engine: RetrievalEngine, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    lw = await make(FAST, retrieval_engine=engine)
    break_engine(monkeypatch, engine, "ingest")
    await propose_active(lw, clock)

    found = await retrieve(lw)

    assert found.items == ()
    assert "1 artifacts could not be synchronized with the index" in found.warnings


async def test_retrieval_after_failed_reconciliation_retries_automatically(
    make: Factory, engine: RetrievalEngine, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    lw = await make(FAST, retrieval_engine=engine)
    with monkeypatch.context() as patch:
        break_engine(patch, engine, "ingest")
        active = await propose_active(lw, clock)
        assert (await retrieve(lw)).items == ()
        # Repeated failure keeps the scope unreconciled rather than giving up.
        again = await retrieve(lw)
        assert "1 artifacts could not be synchronized with the index" in again.warnings

    recovered = await retrieve(lw)
    assert [item.artifact.id for item in recovered.items] == [active.id]
    assert not any("could not be synchronized" in warning for warning in recovered.warnings)
    entry = await lw._store.get(IndexEntry, SCOPE, active.id)
    assert entry is not None
    assert entry.state is IndexState.SYNCED


async def test_partial_reconciliation_retries_only_what_failed(
    make: Factory, engine: RetrievalEngine, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    lw = await make(FAST, retrieval_engine=engine)
    ingested: list[int] = []
    ingest = engine.ingest

    async def counting(request: Any) -> Any:
        ingested.append(len(request.documents))
        return await ingest(request)

    monkeypatch.setattr(engine, "ingest", counting)
    await lw._store.commit(
        [
            Store.put(
                IndexEntry(
                    id="kn_gone",
                    scope=SCOPE,
                    artifact_id="kn_gone",
                    indexed_version=1,
                    desired_version=1,
                    state=IndexState.SYNCED,
                    generation=lw._index.generation,
                    updated_at=clock(),
                ),
                expected_revision=0,
            )
        ]
    )
    with monkeypatch.context() as patch:
        break_engine(patch, engine, "ingest")
        active = await propose_active(lw, clock)
    with monkeypatch.context() as patch:
        break_engine(patch, engine, "delete")
        report = await lw.knowledge.reconcile_index(ReconcileIndexRequest(scope=SCOPE))
        assert report.status is ReconciliationStatus.PARTIAL
        assert report.indexed == (active.id,)
        assert report.failed == ("kn_gone",)
        assert report.generation == lw._index.generation
        failed = await lw.knowledge.reconcile_index(ReconcileIndexRequest(scope=SCOPE))
        assert failed.status is ReconciliationStatus.FAILED
        assert failed.indexed == ()

    done = await lw.knowledge.reconcile_index(ReconcileIndexRequest(scope=SCOPE))
    assert done.status is ReconciliationStatus.RECONCILED
    assert done.removed == ("kn_gone",)
    assert done.indexed == ()
    # The active artifact was ingested once and never re-ingested by the retries.
    assert ingested == [1]
    assert [item.artifact.id for item in (await retrieve(lw)).items] == [active.id]


async def test_changed_index_generation_triggers_reconciliation(
    lw: LearnWeave, clock: Clock
) -> None:
    active = await propose_active(lw, clock)
    await retrieve(lw)
    lw._index.generation = "idx_replaced"

    found = await retrieve(lw)

    assert [item.artifact.id for item in found.items] == [active.id]
    entry = await lw._store.get(IndexEntry, SCOPE, active.id)
    assert entry is not None
    assert entry.generation == "idx_replaced"


async def test_failed_synchronization_is_retried_after_restart(
    make: Factory, engine: RetrievalEngine, clock: Clock, tmp_path: Any
) -> None:
    config = LearnWeaveConfig(
        storage=StorageConfig(path=tmp_path / "learnweave.db"),
        limits=OperationLimits(retry=RetryPolicy(max_attempts=1)),
    )
    first = await make(config, retrieval_engine=engine)
    with pytest.MonkeyPatch.context() as patch:
        break_engine(patch, engine, "ingest")
        active = await propose_active(first, clock)
        revoked = await propose_active(first, clock, "Restart workers after cache warming")
        await first.governance.change(
            ChangeLifecycleRequest(
                scope=SCOPE,
                artifact_id=revoked.id,
                action=LifecycleAction.REVOKE,
                actor="sre",
                reason="wrong",
            )
        )
    await first.close()

    second = await make(config, retrieval_engine=engine)
    found = await retrieve(second, query="cache warming workers payments deployment")
    # The failed entry is retried; the revoked artifact is never reintroduced.
    assert [item.artifact.id for item in found.items] == [active.id]
    assert found.excluded == ()


async def test_failed_removal_of_never_indexed_knowledge_is_retried(
    make: Factory, engine: RetrievalEngine, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    lw = await make(FAST, retrieval_engine=engine)
    await retrieve(lw)
    with monkeypatch.context() as patch:
        break_engine(patch, engine, "ingest")
        break_engine(patch, engine, "delete")
        active = await propose_active(lw, clock)
        await lw.governance.change(
            ChangeLifecycleRequest(
                scope=SCOPE,
                artifact_id=active.id,
                action=LifecycleAction.REVOKE,
                actor="sre",
                reason="wrong",
            )
        )

    report = await lw.knowledge.reconcile_index(ReconcileIndexRequest(scope=SCOPE))
    assert report.removed == (active.id,)
    report = await lw.knowledge.reconcile_index(ReconcileIndexRequest(scope=SCOPE))
    assert report.removed == ()


async def test_restart_reverifies_the_index_and_keeps_caller_engine_open(
    make: Factory, engine: RetrievalEngine, clock: Clock, tmp_path: Any
) -> None:
    config = LearnWeaveConfig(storage=StorageConfig(path=tmp_path / "learnweave.db"))
    first = await make(config, retrieval_engine=engine)
    active = await propose_active(first, clock)
    await first.close()

    second = await make(config, retrieval_engine=engine)
    report = await second.knowledge.reconcile_index(ReconcileIndexRequest(scope=SCOPE))
    assert report.indexed == (active.id,)
    assert [item.artifact.id for item in (await retrieve(second)).items] == [active.id]


async def test_other_tenants_knowledge_is_never_returned(lw: LearnWeave, clock: Clock) -> None:
    mine = await propose_active(lw, clock)
    theirs = await propose_active(lw, clock, scope=OTHER_SCOPE)
    assert mine.id != theirs.id

    found = await retrieve(lw)
    assert [item.artifact.id for item in found.items] == [mine.id]
    other = await retrieve(lw, scope=OTHER_SCOPE)
    assert [item.artifact.id for item in other.items] == [theirs.id]


async def test_applicability_decides_inclusion(lw: LearnWeave, clock: Clock) -> None:
    active = await propose_active(lw, clock, conditions=(Condition(attribute="env", value="prod"),))

    wrong = await retrieve(lw, context={"env": "dev"})
    assert reasons(wrong) == {active.id: ExclusionReason.NOT_APPLICABLE}
    assert wrong.excluded[0].detail == "env == prod"

    unknown = await retrieve(lw)
    assert reasons(unknown) == {active.id: ExclusionReason.UNKNOWN_APPLICABILITY}
    assert unknown.warnings == (
        "knowledge was excluded because the context lacks env; supply it, or set "
        "allow_unknown_applicability in the consumer policy",
    )

    allowed = await retrieve(lw, policy=ConsumerPolicy(allow_unknown_applicability=True))
    (item,) = allowed.items
    assert item.warnings == ("applicability unknown: env == prod",)
    assert allowed.warnings == ()


async def test_consumer_policy_thresholds_exclude_knowledge(lw: LearnWeave, clock: Clock) -> None:
    active = await propose_active(lw, clock)
    policy = ConsumerPolicy(min_confidence=0.99, min_evidence_strength=0.99, max_risk=RiskLevel.LOW)

    found = await retrieve(lw, policy=policy)

    assert reasons(found) == {active.id: ExclusionReason.CONSUMER_POLICY}
    detail = found.excluded[0].detail
    assert "confidence" in detail
    assert "evidence strength" in detail
    assert "risk medium above low" in detail


async def test_type_filter_does_not_trust_index_metadata(lw: LearnWeave, clock: Clock) -> None:
    active = await propose_active(lw, clock)
    await retrieve(lw)
    await lw._index.upsert(SCOPE, [active.evolve(knowledge_type=KnowledgeType.DECLARATIVE)])
    policy = ConsumerPolicy(knowledge_types=frozenset({KnowledgeType.DECLARATIVE}))

    found = await retrieve(lw, policy=policy)

    assert reasons(found) == {active.id: ExclusionReason.CONSUMER_POLICY}
    assert found.excluded[0].detail == "type procedural not requested"


async def test_types_requested_from_the_index(lw: LearnWeave, clock: Clock) -> None:
    active = await propose_active(lw, clock)
    wanted = ConsumerPolicy(knowledge_types=frozenset({KnowledgeType.PROCEDURAL}))
    other = ConsumerPolicy(knowledge_types=frozenset({KnowledgeType.FAILURE}))

    assert [item.artifact.id for item in (await retrieve(lw, policy=wanted)).items] == [active.id]
    assert (await retrieve(lw, policy=other)).items == ()


async def test_knowledge_due_for_review_is_returned_with_a_warning_unless_fresh_is_required(
    lw: LearnWeave, clock: Clock
) -> None:
    active = await propose_active(lw, clock)
    clock.advance(days=40)

    found = await retrieve(lw)
    (item,) = found.items
    assert item.freshness.state is FreshnessState.REVIEW_DUE
    assert item.warnings == ("scheduled review is due",)

    strict = await retrieve(lw, policy=ConsumerPolicy(require_fresh=True))
    assert reasons(strict) == {active.id: ExclusionReason.NOT_FRESH}


async def test_top_k_limits_qualified_items(lw: LearnWeave, clock: Clock) -> None:
    await propose_active(lw, clock)
    await propose_active(lw, clock, "Warm the deployment cache for the payments gateway")

    assert len((await retrieve(lw)).items) == 2
    assert len((await retrieve(lw, top_k=1)).items) == 1


async def test_contradictions_are_reported_as_warnings(lw: LearnWeave, clock: Clock) -> None:
    active = await propose_active(lw, clock)
    await lw.evidence.record(
        RecordEvidenceRequest(
            scope=SCOPE,
            evidence=(
                EvidenceInput(
                    type=EvidenceType.OBSERVATION,
                    relation=EvidenceRelation.CONTRADICTS,
                    subject_ids=(active.id,),
                    summary="one rollout failed despite a warm cache",
                    provenance=Provenance(source_id="oncall", source_kind=SourceKind.HUMAN),
                    observed_at=clock(),
                ),
            ),
        )
    )
    updated = await current(lw, active.id)
    assert updated.status is KnowledgeStatus.ACTIVE
    ledger = lw.knowledge._consumption._ledger
    await ledger.write(
        updated.evolve(contradicts=("kn_other",)), updated, action="test.contradiction", actor="t"
    )

    (item,) = (await retrieve(lw)).items

    assert item.warnings == (
        "contradicted by 1 other knowledge artifacts",
        "1 contradicting evidence records exist",
    )


async def test_interrupted_evidence_reassessment_blocks_retrieval_after_restart(
    make: Factory, tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "evidence.db"
    lw = await make(repository=SQLiteRepository(path))
    active = await propose_active(lw, clock)
    request = RecordEvidenceRequest(
        scope=SCOPE,
        evidence=(
            EvidenceInput(
                type=EvidenceType.OBSERVATION,
                relation=EvidenceRelation.CONTRADICTS,
                subject_ids=(active.id,),
                summary="warming the cache caused a production outage",
                provenance=Provenance(source_id="oncall", source_kind=SourceKind.HUMAN),
                observed_at=clock(),
                severity=RiskLevel.CRITICAL,
            ),
        ),
    )

    async def interrupted(*args: object) -> None:
        raise StorageError("reassessment unavailable")

    monkeypatch.setattr(lw.evidence._evidence, "_on_recorded", interrupted)
    with pytest.raises(StorageError, match="reassessment unavailable"):
        await lw.evidence.record(request)
    await lw.close()

    restarted = await make(repository=SQLiteRepository(path))
    assert (await current(restarted, active.id)).status is KnowledgeStatus.ACTIVE
    blocked = await retrieve(restarted)
    assert not blocked.items
    assert reasons(blocked) == {active.id: ExclusionReason.REASSESSMENT_PENDING}

    assert (await restarted.evidence.record(request)).reassessed == (active.id,)
    suspended = await current(restarted, active.id)
    assert suspended.status is KnowledgeStatus.SUSPENDED
    assert suspended.evidence.critical_contradictions == 1
    assert not (await retrieve(restarted)).items


async def test_records_from_another_scope_are_never_returned(
    lw: LearnWeave, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    active = await propose_active(lw, clock)
    ledger = lw.knowledge._consumption._ledger
    foreign = active.evolve(scope=OTHER_SCOPE)

    async def leaky_get(scope: object, artifact_id: str) -> object:
        return foreign

    monkeypatch.setattr(ledger, "get", leaky_get)

    found = await retrieve(lw)

    assert found.items == ()
    assert reasons(found) == {active.id: ExclusionReason.SCOPE_MISMATCH}


async def test_reconcile_restores_a_document_deleted_directly_in_retrievalloom(
    make: Factory, engine: RetrievalEngine, clock: Clock
) -> None:
    lw = await make(FAST, retrieval_engine=engine)
    active = await propose_active(lw, clock)
    await lw.knowledge.reconcile_index(ReconcileIndexRequest(scope=SCOPE))
    await lw._index.remove(SCOPE, [active.id])
    assert (await retrieve(lw)).items == ()

    report = await lw.knowledge.reconcile_index(ReconcileIndexRequest(scope=SCOPE))

    assert report.indexed == (active.id,)
    assert (report.expected_documents, report.index_documents, report.verified) == (1, 1, True)
    assert [item.artifact.id for item in (await retrieve(lw)).items] == [active.id]


async def test_reconcile_purges_documents_written_outside_learnweave(
    lw: LearnWeave, clock: Clock
) -> None:
    active = await propose_active(lw, clock)
    await lw._index.upsert(SCOPE, [active.evolve(id="kn_foreign")])

    report = await lw.knowledge.reconcile_index(ReconcileIndexRequest(scope=SCOPE, verify=True))

    assert report.status is ReconciliationStatus.RECONCILED
    assert (report.foreign, report.indexed) == (("kn_foreign",), (active.id,))
    assert (report.exact, report.index_documents, report.verified) == (True, 1, True)
    assert await lw._index.purge(SCOPE, ["kn_foreign"]) == ()


async def test_reconcile_removes_inactive_knowledge_left_in_the_index(
    lw: LearnWeave, clock: Clock
) -> None:
    active = await propose_active(lw, clock)
    stale = await propose_active(lw, clock, claim="Pin the build cache before deploying.")
    await lw.knowledge.reconcile_index(ReconcileIndexRequest(scope=SCOPE))
    await lw.governance.change(
        ChangeLifecycleRequest(
            scope=SCOPE,
            artifact_id=stale.id,
            action=LifecycleAction.SUSPEND,
            actor="governor",
            reason="suspend requested",
        )
    )
    await lw._index.upsert(SCOPE, [stale])

    report = await lw.knowledge.reconcile_index(ReconcileIndexRequest(scope=SCOPE))

    assert (report.removed, report.foreign, report.verified) == ((stale.id,), (), True)
    assert await lw._index.active_ids(SCOPE) == {active.id}


async def test_reconcile_retries_foreign_documents_that_cannot_be_purged(
    make: Factory, engine: RetrievalEngine, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    lw = await make(FAST, retrieval_engine=engine)
    active = await propose_active(lw, clock)
    await lw.knowledge.reconcile_index(ReconcileIndexRequest(scope=SCOPE))
    await lw._index.upsert(SCOPE, [active.evolve(id="kn_foreign")])
    break_engine(monkeypatch, engine, "purge")

    report = await lw.knowledge.reconcile_index(ReconcileIndexRequest(scope=SCOPE))

    assert report.status is ReconciliationStatus.FAILED
    assert (report.failed, report.foreign, report.unexpected) == (
        ("kn_foreign",),
        (),
        ("kn_foreign",),
    )
    assert report.verified is False
    assert SCOPE.key not in lw.knowledge._consumption._reconciled


async def test_reconcile_falls_back_to_counts_when_listing_is_unavailable(
    make: Factory, engine: RetrievalEngine, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    lw = await make(FAST, retrieval_engine=engine)
    active = await propose_active(lw, clock)
    await lw._index.upsert(SCOPE, [active.evolve(id="kn_foreign")])
    break_engine(monkeypatch, engine, "list_ids")

    report = await lw.knowledge.reconcile_index(ReconcileIndexRequest(scope=SCOPE))

    assert report.status is ReconciliationStatus.RECONCILED
    assert (report.exact, report.foreign, report.index_documents, report.verified) == (
        False,
        (),
        2,
        False,
    )


async def test_reconcile_is_unverified_when_the_index_cannot_be_read_after_repair(
    make: Factory, engine: RetrievalEngine, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    lw = await make(FAST, retrieval_engine=engine)
    active = await propose_active(lw, clock)
    await lw.knowledge.reconcile_index(ReconcileIndexRequest(scope=SCOPE))
    list_ids = engine.list_ids
    calls = 0

    async def once(request: ListDocumentIdsRequest) -> DocumentIdPage:
        nonlocal calls
        calls += 1
        if calls > 1:
            raise RuntimeError("index unavailable")
        return await list_ids(request)

    monkeypatch.setattr(engine, "list_ids", once)

    report = await lw.knowledge.reconcile_index(ReconcileIndexRequest(scope=SCOPE, verify=True))

    assert report.status is ReconciliationStatus.RECONCILED
    assert report.indexed == (active.id,)
    assert (report.exact, report.index_documents, report.verified) == (False, None, False)


async def test_reconcile_without_index_status_is_unverified(
    make: Factory, engine: RetrievalEngine, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    lw = await make(FAST, retrieval_engine=engine)
    await propose_active(lw, clock)
    break_engine(monkeypatch, engine, "list_ids")
    break_engine(monkeypatch, engine, "status")

    report = await lw.knowledge.reconcile_index(ReconcileIndexRequest(scope=SCOPE))

    assert report.status is ReconciliationStatus.RECONCILED
    assert (report.index_documents, report.verified) == (None, False)


async def test_erasure_probe_skips_knowledge_that_is_still_active(
    lw: LearnWeave, clock: Clock
) -> None:
    active = await propose_active(lw, clock)

    assert await lw.knowledge._consumption.residue(SCOPE, [active.id]) == ()
