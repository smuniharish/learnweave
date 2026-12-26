"""The LearnWeave facade: namespaces, access policy, events and lifecycle."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import TYPE_CHECKING, override

import httpx
import pytest
from retrievalloom import EngineSetup, RetrievalEngine, RetrievalRequest
from retrievalloom import Scope as IndexScope

from learnweave import (
    AccessDeniedError,
    ClosedError,
    Components,
    ConfigurationError,
    Deployment,
    LearnWeave,
    LearnWeaveConfig,
    LifecycleState,
    StorageError,
)
from learnweave.config import StorageConfig
from learnweave.consumption import ReconcileIndexRequest, RetrieveKnowledgeRequest
from learnweave.core import (
    AccessCheck,
    Action,
    AllowAllPolicy,
    EventSink,
    LearnWeaveEvent,
    ScopedAccessPolicy,
)
from learnweave.experiences import InterpretExperienceRequest
from learnweave.integrations.llm import ChatCompletionsProvider
from learnweave.integrations.retrievalloom import RetrievalLoomIndex
from learnweave.knowledge import (
    Applicability,
    ApplicabilityRequest,
    CandidateState,
    GetKnowledgeRequest,
    KnowledgeAsOfRequest,
    KnowledgeHistoryRequest,
    KnowledgeStatus,
    ListKnowledgeRequest,
)
from learnweave.learning import ListCandidatesRequest, SynthesizeKnowledgeRequest
from learnweave.orchestration import (
    GetRunRequest,
    ListRunsRequest,
    RunKind,
    RunLearningRequest,
    RunStatus,
)
from learnweave.repositories import Durability, InMemoryRepository, SQLiteRepository
from tests.conftest import MODEL
from tests.support import SCOPE, ScriptedProvider, learn, provenance
from tests.test_assistant import ScriptedNLI
from tests.test_consumption import CLAIM, QUERY, propose_active

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from tests.conftest import Factory
    from tests.support import Clock


class DenyPrincipal(AllowAllPolicy):
    """Denies one principal, identifies others as humans, and records every check."""

    def __init__(self, denied: str) -> None:
        self.denied = denied
        self.checks: list[AccessCheck] = []

    @override
    async def allows(self, check: AccessCheck) -> bool:
        self.checks.append(check)
        return check.principal != self.denied


class RecordingSink(EventSink):
    def __init__(self) -> None:
        self.events: list[LearnWeaveEvent] = []

    @override
    async def publish(self, event: LearnWeaveEvent) -> None:
        self.events.append(event)


class TrackedRepository(InMemoryRepository):
    def __init__(self) -> None:
        super().__init__()
        self.closed = 0

    @override
    async def close(self) -> None:
        self.closed += 1


class FlakyRepository(InMemoryRepository):
    """Can fail initialization and hold a close until released."""

    def __init__(
        self, *, close_gate: asyncio.Event | None = None, fail_initialize: bool = False
    ) -> None:
        super().__init__()
        self.closing = asyncio.Event()
        self.close_gate = close_gate or asyncio.Event()
        if close_gate is None:
            self.close_gate.set()
        self.fail_initialize = fail_initialize

    @override
    async def initialize(self) -> None:
        await super().initialize()
        if self.fail_initialize:
            raise StorageError("disk not ready")

    @override
    async def close(self) -> None:
        self.closing.set()
        await self.close_gate.wait()
        await super().close()


class GatedRepository(InMemoryRepository):
    """Blocks initialization until released and can fail the first attempt."""

    def __init__(self, *, fail_first: bool = False) -> None:
        super().__init__()
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.initialized = 0
        self.closed = 0
        self.fail_first = fail_first

    @override
    async def initialize(self) -> None:
        self.entered.set()
        await self.release.wait()
        self.initialized += 1
        if self.fail_first and self.initialized == 1:
            raise StorageError("disk not ready")
        await super().initialize()

    @override
    async def close(self) -> None:
        self.closed += 1
        await super().close()


async def test_knowledge_namespace_reads_authoritative_state(lw: LearnWeave, clock: Clock) -> None:
    active = await propose_active(lw, clock)

    assert await lw.knowledge.get(GetKnowledgeRequest(scope=SCOPE, artifact_id=active.id)) == active
    history = await lw.knowledge.history(
        KnowledgeHistoryRequest(scope=SCOPE, artifact_id=active.id)
    )
    assert [item.version for item in history] == list(range(1, active.version + 1))
    as_of = await lw.knowledge.as_of(
        KnowledgeAsOfRequest(scope=SCOPE, artifact_id=active.id, recorded_at=clock())
    )
    assert as_of.version == active.version
    listed = await lw.knowledge.list(
        ListKnowledgeRequest(scope=SCOPE, statuses=frozenset({KnowledgeStatus.ACTIVE}))
    )
    assert listed == (active,)
    applicability = await lw.knowledge.applicability(
        ApplicabilityRequest(scope=SCOPE, artifact_id=active.id, context={"env": "prod"})
    )
    assert applicability.result is Applicability.APPLICABLE
    found = await lw.knowledge.retrieve(RetrieveKnowledgeRequest(scope=SCOPE, query=QUERY))
    assert [item.artifact.id for item in found.items] == [active.id]
    report = await lw.knowledge.reconcile_index(ReconcileIndexRequest(scope=SCOPE))
    assert report.failed == ()


async def test_learning_namespace_synthesizes_and_runs(lw: LearnWeave, clock: Clock) -> None:
    await learn(lw)

    synthesis = await lw.learning.synthesize(SynthesizeKnowledgeRequest(scope=SCOPE))
    assert synthesis.created == ()
    assert synthesis.unchanged != ()
    candidates = await lw.learning.candidates(ListCandidatesRequest(scope=SCOPE))
    assert candidates != ()
    assert (
        await lw.learning.candidates(
            ListCandidatesRequest(scope=SCOPE, states=frozenset({CandidateState.REJECTED}))
        )
        == ()
    )
    proposed = await propose_active(lw, clock)
    assert proposed.claim == CLAIM

    finished = await lw.learning.run(RunLearningRequest(scope=SCOPE, kind=RunKind.RECONCILE))
    assert finished.status is RunStatus.COMPLETED
    assert await lw.learning.get_run(GetRunRequest(scope=SCOPE, run_id=finished.id)) == finished
    runs = await lw.learning.runs(ListRunsRequest(scope=SCOPE))
    assert len(runs) == 2
    assert finished in runs


async def test_access_policy_is_checked_for_every_operation(make: Factory, clock: Clock) -> None:
    policy = DenyPrincipal("mallory")
    lw = await make(access_policy=policy)
    active = await propose_active(lw, clock)
    finished = await lw.learning.run(RunLearningRequest(scope=SCOPE, kind=RunKind.RECONCILE))
    denied: list[Callable[[], Awaitable[object]]] = [
        lambda: lw.knowledge.get(
            GetKnowledgeRequest(scope=SCOPE, artifact_id=active.id, principal="mallory")
        ),
        lambda: lw.knowledge.retrieve(
            RetrieveKnowledgeRequest(scope=SCOPE, query=QUERY, principal="mallory")
        ),
        lambda: lw.knowledge.reconcile_index(
            ReconcileIndexRequest(scope=SCOPE, principal="mallory")
        ),
        lambda: lw.learning.run(RunLearningRequest(scope=SCOPE, principal="mallory")),
        lambda: lw.learning.get_run(
            GetRunRequest(scope=SCOPE, run_id=finished.id, principal="mallory")
        ),
        lambda: lw.learning.runs(ListRunsRequest(scope=SCOPE, principal="mallory")),
    ]
    for operation in denied:
        policy.checks.clear()
        with pytest.raises(AccessDeniedError):
            await operation()
        (check,) = policy.checks
        assert (check.principal, check.scope) == ("mallory", SCOPE)

    runs = await lw.learning.runs(ListRunsRequest(scope=SCOPE, principal="alice"))
    assert [item.id for item in runs] == [finished.id]


async def test_access_policy_sees_the_operation_and_action(make: Factory) -> None:
    policy = DenyPrincipal("mallory")
    lw = await make(access_policy=policy)

    await lw.knowledge.reconcile_index(ReconcileIndexRequest(scope=SCOPE, principal="ops"))
    await lw.learning.run(RunLearningRequest(scope=SCOPE, kind=RunKind.RECONCILE, principal="ops"))

    operations = {check.operation: check.action for check in policy.checks}
    assert operations["knowledge.reconcile"] is Action.MAINTAIN
    assert operations["learning.run"] is Action.LEARN


async def test_event_sink_receives_committed_changes(make: Factory) -> None:
    sink = RecordingSink()
    lw = await make(event_sink=sink)

    finished = await lw.learning.run(RunLearningRequest(scope=SCOPE, kind=RunKind.RECONCILE))

    (event,) = [item for item in sink.events if item.type == "learning.run_finished"]
    assert (event.subject_id, event.scope) == (finished.id, SCOPE)
    assert finished.finished_at is not None
    assert event.data == {
        "status": "completed",
        "kind": "reconcile",
        "attempts": 1,
        "duration_seconds": (finished.finished_at - finished.started_at).total_seconds(),
    }


async def test_start_and_close_are_idempotent_and_closed_instances_stay_closed() -> None:
    repository = TrackedRepository()
    async with LearnWeave(components=Components(repository=repository)) as lw:
        await lw.start()
    await lw.close()
    assert repository.closed == 1
    with pytest.raises(ClosedError):
        await lw.start()


async def test_operations_require_successful_start_even_with_memory_storage() -> None:
    lw = LearnWeave()
    request = ListKnowledgeRequest(scope=SCOPE)
    with pytest.raises(ClosedError, match="has not started"):
        await lw.knowledge.list(request)
    async with lw:
        assert await lw.knowledge.list(request) == ()


async def test_closing_an_unstarted_instance_releases_only_what_it_created(
    provider: ScriptedProvider,
) -> None:
    repository = TrackedRepository()
    lw = LearnWeave(
        LearnWeaveConfig(model=MODEL),
        components=Components(repository=repository, model_provider=provider),
    )
    await lw.close()
    assert provider.closed
    assert repository.closed == 0


async def test_failed_engine_start_releases_the_engine_and_storage_and_can_be_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start, close = RetrievalLoomIndex.start, RetrievalLoomIndex.close
    attempts: list[str] = []

    async def half_started(self: RetrievalLoomIndex) -> None:
        await start(self)
        if not attempts:
            attempts.append("failed")
            raise RuntimeError("engine failed")

    async def counted(self: RetrievalLoomIndex) -> None:
        attempts.append("closed")
        await close(self)

    monkeypatch.setattr(RetrievalLoomIndex, "start", half_started)
    monkeypatch.setattr(RetrievalLoomIndex, "close", counted)
    repository = TrackedRepository()
    lw = LearnWeave(components=Components(repository=repository))
    first_generation = lw._index.generation

    with pytest.raises(RuntimeError, match="engine failed"):
        await lw.start()
    assert (attempts, repository.closed, lw.state) == (
        ["failed", "closed"],
        1,
        LifecycleState.NOT_STARTED,
    )

    await lw.start()
    assert lw.state is LifecycleState.STARTED
    assert lw._index.generation != first_generation
    await lw.close()
    assert (attempts, repository.closed, lw.state) == (
        ["failed", "closed", "closed"],
        2,
        LifecycleState.CLOSED,
    )


@pytest.mark.parametrize(
    "failing",
    [
        ("repository",),
        ("retrieval",),
        ("model",),
        ("model", "retrieval", "repository"),
    ],
)
async def test_failed_closes_are_retried_until_every_owned_resource_closes(
    failing: tuple[str, ...], provider: ScriptedProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    pending = set(failing)

    def flaky(name: str, close: Callable[[], Awaitable[None]]) -> Callable[[], Awaitable[None]]:
        async def attempt() -> None:
            calls.append(name)
            if name in pending:
                pending.discard(name)
                raise RuntimeError(f"{name} close failed")
            await close()

        return attempt

    repository = FlakyRepository()
    monkeypatch.setattr(repository, "close", flaky("repository", repository.close))
    monkeypatch.setattr(provider, "close", flaky("model", provider.close))
    monkeypatch.setattr(RetrievalLoomIndex, "close", flaky_index(calls, pending))
    lw = LearnWeave(
        LearnWeaveConfig(model=MODEL),
        components=Components(repository=repository, model_provider=provider),
    )
    await lw.start()

    with pytest.raises(RuntimeError, match=f"{failing[0]} close failed") as raised:
        await lw.close()
    assert calls == ["model", "retrieval", "repository"]
    assert lw.state is LifecycleState.CLEANUP_PENDING
    assert len(raised.value.__notes__) == len(failing)
    with pytest.raises(ClosedError):
        await lw.knowledge.list(ListKnowledgeRequest(scope=SCOPE))
    with pytest.raises(ClosedError):
        await lw.start()

    await lw.close()
    assert calls[3:] == [name for name in ("model", "retrieval", "repository") if name in failing]
    assert (lw.state, provider.closed, repository._closed) == (LifecycleState.CLOSED, True, True)
    await lw.close()
    assert len(calls) == 3 + len(failing)


def flaky_index(
    calls: list[str], pending: set[str]
) -> Callable[[RetrievalLoomIndex], Awaitable[None]]:
    close = RetrievalLoomIndex.close

    async def attempt(self: RetrievalLoomIndex) -> None:
        calls.append("retrieval")
        if "retrieval" in pending:
            pending.discard("retrieval")
            raise RuntimeError("retrieval close failed")
        await close(self)

    return attempt


async def test_cancelling_close_never_interrupts_a_release() -> None:
    repository = FlakyRepository(close_gate=asyncio.Event())
    lw = LearnWeave(components=Components(repository=repository))
    await lw.start()
    closing = asyncio.create_task(lw.close())
    await repository.closing.wait()
    closing.cancel()
    await asyncio.sleep(0)
    assert not closing.done()

    repository.close_gate.set()
    with pytest.raises(asyncio.CancelledError):
        await closing
    assert repository._closed
    assert lw.state is LifecycleState.CLOSED


async def test_a_close_that_cancels_itself_stays_pending(monkeypatch: pytest.MonkeyPatch) -> None:
    repository = FlakyRepository()
    close = repository.close
    attempts: list[str] = []

    async def cancelled() -> None:
        if not attempts:
            attempts.append("cancelled")
            raise asyncio.CancelledError
        await close()

    monkeypatch.setattr(repository, "close", cancelled)
    lw = LearnWeave(components=Components(repository=repository))
    await lw.start()
    with pytest.raises(asyncio.CancelledError):
        await lw.close()
    assert lw.state is LifecycleState.CLEANUP_PENDING

    await lw.close()
    assert (lw.state, repository._closed) == (LifecycleState.CLOSED, True)


async def test_cancelled_start_with_a_failed_release_is_retried_by_the_next_start(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    repository = GatedRepository()
    close = repository.close
    failures = [RuntimeError("still busy"), RuntimeError("still busy")]

    async def flaky() -> None:
        if failures:
            raise failures.pop(0)
        await close()

    monkeypatch.setattr(repository, "close", flaky)
    lw = LearnWeave(components=Components(repository=repository))
    starting = asyncio.create_task(lw.start())
    await repository.entered.wait()
    starting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await starting
    failure = next(r for r in caplog.records if r.name == "learnweave.api")
    assert (failure.resource, failure.error) == ("repository", "RuntimeError")  # type: ignore[attr-defined]
    assert lw.state is LifecycleState.CLEANUP_PENDING

    with pytest.raises(RuntimeError, match="still busy"):
        await lw.start()
    assert lw.state is LifecycleState.CLEANUP_PENDING

    repository.release.set()
    await lw.start()
    assert (lw.state, repository.closed) == (LifecycleState.STARTED, 1)
    await lw.close()


async def test_cancellation_during_a_failed_start_cleanup_is_not_lost() -> None:
    repository = FlakyRepository(close_gate=asyncio.Event(), fail_initialize=True)
    lw = LearnWeave(components=Components(repository=repository))
    starting = asyncio.create_task(lw.start())
    await repository.closing.wait()
    starting.cancel()
    await asyncio.sleep(0)
    repository.close_gate.set()

    with pytest.raises(asyncio.CancelledError) as raised:
        await starting
    assert isinstance(raised.value.__cause__, StorageError)
    assert (lw.state, repository._closed) == (LifecycleState.NOT_STARTED, True)


async def test_concurrent_start_and_close_leave_one_consistent_outcome() -> None:
    repository = TrackedRepository()
    lw = LearnWeave(components=Components(repository=repository))
    closing = asyncio.create_task(lw.close())
    results = await asyncio.gather(lw.start(), closing, lw.close(), return_exceptions=True)

    assert isinstance(results[0], ClosedError)
    assert results[1:] == [None, None]
    assert (lw.state, repository.closed) == (LifecycleState.CLOSED, 0)


async def test_closed_instances_reject_operations_that_do_not_touch_storage() -> None:
    lw = LearnWeave()
    await lw.start()
    request = InterpretExperienceRequest(
        scope=SCOPE, text="retry worked", provenance=provenance(), occurred_at=datetime.now(UTC)
    )
    assert (await lw.experiences.interpret(request)).draft is not None
    await lw.close()

    with pytest.raises(ClosedError):
        await lw.experiences.interpret(request)


async def test_owned_storage_and_http_clients_are_released(tmp_path: Path) -> None:
    repository = SQLiteRepository(tmp_path / "learnweave.db")
    lw = LearnWeave(LearnWeaveConfig(model=MODEL), components=Components(repository=repository))
    assistant = lw._assistant
    assert assistant is not None
    provider = assistant._provider
    assert isinstance(provider, ChatCompletionsProvider)
    async with lw:
        assert repository._connection is not None
    assert repository._connection is None
    assert provider._client.is_closed


async def test_caller_provided_engine_stays_open(clock: Clock) -> None:
    engine = RetrievalEngine(EngineSetup())
    await engine.initialize()
    try:
        async with LearnWeave(components=Components(retrieval_engine=engine, clock=clock)) as lw:
            await propose_active(lw, clock)
        scope = IndexScope(
            tenant_id=SCOPE.tenant_id,
            namespace=SCOPE.namespace,
            collection=lw.config.retrieval.collection,
        )
        result = await engine.retrieve(RetrievalRequest(query=QUERY, scope=scope, top_k=3))
        assert result.evidence != ()
    finally:
        await engine.close()


async def test_model_configuration_selects_the_assistant(provider: ScriptedProvider) -> None:
    with pytest.raises(ConfigurationError, match=r"requires config\.model"):
        LearnWeave(components=Components(model_provider=provider))
    with pytest.raises(ConfigurationError, match=r"entailment component requires config\.model"):
        LearnWeave(components=Components(claim_entailment=ScriptedNLI()))

    lw = LearnWeave(LearnWeaveConfig(model=MODEL))
    assistant = lw._assistant
    assert assistant is not None
    assert isinstance(assistant._provider, ChatCompletionsProvider)
    await lw.close()
    assert LearnWeave()._assistant is None


class EmptyRepository(InMemoryRepository):
    """A repository that is falsey, as an empty collection would be."""

    def __init__(self, durability: Durability = Durability.EPHEMERAL) -> None:
        super().__init__()
        self.closed = 0
        self._durability = durability

    def __len__(self) -> int:
        return 0

    @property
    @override
    def durability(self) -> Durability:
        return self._durability

    @override
    async def close(self) -> None:
        self.closed += 1
        await super().close()


class EmptyProvider(ScriptedProvider):
    def __bool__(self) -> bool:
        return False


class EmptyEngine(RetrievalEngine):
    def __len__(self) -> int:
        return 0


class EmptyClient(httpx.AsyncClient):
    def __bool__(self) -> bool:
        return False


async def test_falsey_components_are_used_as_supplied(clock: Clock, tmp_path: Path) -> None:
    repository, provider = EmptyRepository(), EmptyProvider()
    engine = EmptyEngine(EngineSetup())
    await engine.initialize()
    assert not repository
    assert not provider
    assert not engine
    config = LearnWeaveConfig(model=MODEL, storage=StorageConfig(path=tmp_path / "unused.db"))
    try:
        lw = LearnWeave(
            config,
            components=Components(
                repository=repository, model_provider=provider, retrieval_engine=engine, clock=clock
            ),
        )
        assistant = lw._assistant
        assert assistant is not None
        assert assistant._provider is provider
        assert lw._repository is repository
        assert lw._index._engine is engine
        async with lw:
            await propose_active(lw, clock)
        # The supplied repository holds the data and is closed once; nothing was created on disk.
        assert repository.closed == 1
        assert repository._records
        assert not (tmp_path / "unused.db").exists()
        scope = IndexScope(
            tenant_id=SCOPE.tenant_id,
            namespace=SCOPE.namespace,
            collection=lw.config.retrieval.collection,
        )
        result = await engine.retrieve(RetrievalRequest(query=QUERY, scope=scope, top_k=3))
        assert result.evidence != ()
    finally:
        await engine.close()


async def test_defaults_are_created_only_for_missing_components(tmp_path: Path) -> None:
    lw = LearnWeave(
        LearnWeaveConfig(model=MODEL, storage=StorageConfig(path=tmp_path / "lw.db")),
        components=Components(),
    )
    assert isinstance(lw._repository, SQLiteRepository)
    assert lw._index._owned
    assistant = lw._assistant
    assert assistant is not None
    assert isinstance(assistant._provider, ChatCompletionsProvider)
    await lw.close()
    assert isinstance(LearnWeave(components=None)._repository, InMemoryRepository)


async def test_a_falsey_http_client_is_used_and_left_open() -> None:
    client = EmptyClient()
    provider = ChatCompletionsProvider(MODEL, client=client)
    assert provider._client is client
    await provider.close()
    assert not client.is_closed
    await client.aclose()


def test_production_judges_a_falsey_repository_by_its_durability() -> None:
    production = LearnWeaveConfig(deployment=Deployment.PRODUCTION)
    policy = ScopedAccessPolicy([])
    with pytest.raises(ConfigurationError, match=r"Durability\.DURABLE"):
        LearnWeave(
            production, components=Components(access_policy=policy, repository=EmptyRepository())
        )
    durable = EmptyRepository(Durability.DURABLE)
    lw = LearnWeave(production, components=Components(access_policy=policy, repository=durable))
    assert lw._repository is durable


async def test_concurrent_starts_initialize_once() -> None:
    repository = GatedRepository()
    lw = LearnWeave(components=Components(repository=repository))
    starts = [asyncio.create_task(lw.start()) for _ in range(5)]
    await repository.entered.wait()
    assert not any(task.done() for task in starts)
    repository.release.set()
    await asyncio.gather(*starts)

    assert repository.initialized == 1
    assert await lw.knowledge.list(ListKnowledgeRequest(scope=SCOPE)) == ()
    await lw.close()


async def test_failed_start_releases_resources_and_can_be_retried() -> None:
    repository = GatedRepository(fail_first=True)
    repository.release.set()
    lw = LearnWeave(components=Components(repository=repository))

    with pytest.raises(StorageError, match="disk not ready"):
        await lw.start()
    assert repository.closed == 1

    await lw.start()
    assert await lw.knowledge.list(ListKnowledgeRequest(scope=SCOPE)) == ()
    await asyncio.gather(lw.close(), lw.close())
    assert repository.closed == 2


async def test_close_waits_for_a_start_in_progress() -> None:
    repository = GatedRepository()
    lw = LearnWeave(components=Components(repository=repository))
    starting = asyncio.create_task(lw.start())
    await repository.entered.wait()
    closing = asyncio.create_task(lw.close())
    await asyncio.sleep(0)
    assert not closing.done()

    repository.release.set()
    await starting
    await closing
    assert repository.closed == 1
    with pytest.raises(ClosedError):
        await lw.knowledge.list(ListKnowledgeRequest(scope=SCOPE))
    with pytest.raises(ClosedError):
        await lw.start()


async def test_cancelled_start_releases_resources() -> None:
    repository = GatedRepository()
    lw = LearnWeave(components=Components(repository=repository))
    starting = asyncio.create_task(lw.start())
    await repository.entered.wait()
    starting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await starting
    assert repository.closed == 1

    repository.release.set()
    async with lw:
        assert repository.initialized == 1
