"""The LearnWeave facade: namespaces, access policy, events and lifecycle."""

from __future__ import annotations

from typing import TYPE_CHECKING, override

import pytest
from retrievalloom import EngineSetup, RetrievalEngine, RetrievalRequest
from retrievalloom import Scope as IndexScope

from learnweave import (
    AccessDeniedError,
    ClosedError,
    Components,
    ConfigurationError,
    LearnWeave,
    LearnWeaveConfig,
)
from learnweave.consumption import ReconcileIndexRequest, RetrieveKnowledgeRequest
from learnweave.core import AccessCheck, AccessPolicy, Action, EventSink, LearnWeaveEvent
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
from learnweave.repositories import InMemoryRepository
from tests.conftest import MODEL
from tests.support import SCOPE, FakeGateway, ScriptedProvider, learn
from tests.test_consumption import CLAIM, QUERY, propose_active

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from tests.conftest import Factory
    from tests.support import Clock


class DenyPrincipal(AccessPolicy):
    """Denies one principal and records every check."""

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
    await lw.learning.run(RunLearningRequest(scope=SCOPE, kind=RunKind.SKILLS, principal="ops"))

    operations = {check.operation: check.action for check in policy.checks}
    assert operations["knowledge.reconcile"] is Action.MAINTAIN
    assert operations["learning.run"] is Action.LEARN


async def test_event_sink_receives_committed_changes(make: Factory) -> None:
    sink = RecordingSink()
    lw = await make(event_sink=sink)

    finished = await lw.learning.run(RunLearningRequest(scope=SCOPE, kind=RunKind.RECONCILE))

    (event,) = [item for item in sink.events if item.type == "learning.run_finished"]
    assert (event.subject_id, event.scope) == (finished.id, SCOPE)
    assert event.data == {"status": "completed", "kind": "reconcile"}


async def test_start_and_close_are_idempotent_and_closed_instances_stay_closed() -> None:
    repository = TrackedRepository()
    async with LearnWeave(components=Components(repository=repository)) as lw:
        await lw.start()
    await lw.close()
    assert repository.closed == 1
    with pytest.raises(ClosedError):
        await lw.start()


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


async def test_failed_engine_start_closes_storage(monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(self: RetrievalLoomIndex) -> None:
        raise RuntimeError("engine failed")

    monkeypatch.setattr(RetrievalLoomIndex, "start", broken)
    repository = TrackedRepository()
    lw = LearnWeave(components=Components(repository=repository))

    with pytest.raises(RuntimeError, match="engine failed"):
        await lw.start()

    assert repository.closed == 1
    await lw.close()
    assert repository.closed == 1


async def test_failed_engine_close_still_closes_storage(monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(self: RetrievalLoomIndex) -> None:
        raise RuntimeError("engine failed")

    repository = TrackedRepository()
    lw = LearnWeave(components=Components(repository=repository))
    await lw.start()
    close = RetrievalLoomIndex.close
    monkeypatch.setattr(RetrievalLoomIndex, "close", broken)

    with pytest.raises(RuntimeError, match="engine failed"):
        await lw.close()

    assert repository.closed == 1
    await close(lw._index)


async def test_caller_provided_engine_stays_open(clock: Clock) -> None:
    engine = RetrievalEngine(EngineSetup())
    await engine.initialize()
    try:
        async with LearnWeave(
            components=Components(retrieval_engine=engine, clock=clock, skill_gateway=FakeGateway())
        ) as lw:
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

    lw = LearnWeave(LearnWeaveConfig(model=MODEL))
    assistant = lw._assistant
    assert assistant is not None
    assert isinstance(assistant._provider, ChatCompletionsProvider)
    await lw.close()
    assert LearnWeave()._assistant is None
