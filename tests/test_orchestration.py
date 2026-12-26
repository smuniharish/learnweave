"""Learning orchestration: run kinds, idempotency, failures, timeouts and cancellation."""

from __future__ import annotations

import asyncio
from datetime import timedelta, timezone
from typing import TYPE_CHECKING, Any

import pytest

from learnweave import (
    ConflictError,
    LearnWeaveConfig,
    NotFoundError,
    StorageError,
)
from learnweave.config import OperationLimits
from learnweave.consumption import ReconcileReport
from learnweave.core import Provenance, SourceKind
from learnweave.experiences import IngestExperiencesRequest
from learnweave.governance import ReviewQueueRequest
from learnweave.intelligence import ListPatternsRequest
from learnweave.knowledge import KnowledgeType
from learnweave.learning import ProposeKnowledgeRequest
from learnweave.orchestration import (
    GetRunRequest,
    LearningRun,
    ListRunsRequest,
    RunKind,
    RunLearningRequest,
    RunStatus,
    StageStatus,
)
from learnweave.orchestration.service import RunLease
from learnweave.repositories import InMemoryRepository, SQLiteRepository
from tests.support import (
    SCOPE,
    RacingRepository,
    active_procedure,
    pending_procedure,
    recovery_batch,
    verified_evidence,
)

if TYPE_CHECKING:
    from pathlib import Path

    from learnweave import LearnWeave
    from learnweave.core import Scope
    from tests.conftest import Factory
    from tests.support import Clock

STAGES = {
    RunKind.INCREMENTAL: ["discover", "reassess_patterns", "synthesize", "index"],
    RunKind.HISTORICAL: ["discover", "reassess_patterns", "synthesize", "index"],
    RunKind.REASSESSMENT: ["reassess", "index"],
    RunKind.TEMPORAL_REVIEW: ["temporal_review", "index"],
    RunKind.RECONCILE: ["index"],
}


async def run(lw: LearnWeave, kind: RunKind = RunKind.INCREMENTAL, **fields: Any) -> LearningRun:
    return await lw.learning.run(RunLearningRequest(scope=SCOPE, kind=kind, **fields))


def statuses(result: LearningRun) -> dict[str, StageStatus]:
    return {stage.name: stage.status for stage in result.stages}


def fail_with(error: Exception) -> Any:
    async def operation(*args: object, **kwargs: object) -> None:
        raise error

    return operation


async def hang(*args: object, **kwargs: object) -> None:
    await asyncio.sleep(60)


@pytest.mark.parametrize("kind", list(RunKind))
async def test_every_run_kind_completes_its_stages(
    lw: LearnWeave, clock: Clock, kind: RunKind
) -> None:
    await active_procedure(lw, clock)

    result = await run(lw, kind)

    assert result.status is RunStatus.COMPLETED
    assert [stage.name for stage in result.stages] == STAGES[kind]
    assert all(stage.status is StageStatus.COMPLETED for stage in result.stages)
    assert result.kind is kind
    assert result.finished_at == clock()
    assert result.attempts == 1


async def test_incremental_and_historical_runs_learn_from_experience(lw: LearnWeave) -> None:
    await pending_procedure(lw)

    result = await run(lw, RunKind.HISTORICAL, principal="scheduler")

    assert result.actor == "scheduler"
    assert result.stages[0].counts["unchanged"] > 0
    assert result.stages[2].counts["unchanged"] > 0


async def test_incomplete_discovery_does_not_publish_patterns_or_synthesize(make: Factory) -> None:
    repository = InMemoryRepository()
    batch = recovery_batch()
    capped = await make(
        LearnWeaveConfig(limits=OperationLimits(max_records_per_run=len(batch) - 1)),
        repository=repository,
    )
    await capped.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=batch))

    result = await run(capped, RunKind.HISTORICAL)

    assert result.status is RunStatus.PARTIAL
    assert statuses(result) == {
        "discover": StageStatus.FAILED,
        "reassess_patterns": StageStatus.SKIPPED,
        "synthesize": StageStatus.SKIPPED,
        "index": StageStatus.COMPLETED,
    }
    assert result.stages[0].counts["analysed_experiences"] == len(batch) - 1
    assert "max_records_per_run" in (result.stages[0].detail or "")
    assert await capped.patterns.list(ListPatternsRequest(scope=SCOPE)) == ()
    assert await capped.governance.review_queue(ReviewQueueRequest(scope=SCOPE)) == ()

    uncapped = await make(repository=repository)
    assert (await run(uncapped, RunKind.HISTORICAL)).status is RunStatus.COMPLETED
    assert await uncapped.governance.review_queue(ReviewQueueRequest(scope=SCOPE))


async def test_temporal_review_reassesses_due_knowledge(lw: LearnWeave, clock: Clock) -> None:
    await active_procedure(lw, clock)
    clock.advance(days=400)

    result = await run(lw, RunKind.TEMPORAL_REVIEW)

    assert result.status is RunStatus.COMPLETED
    assert result.stages[0].counts["due"] == 1


async def test_failed_stage_skips_dependent_stages_and_keeps_other_work(
    lw: LearnWeave, monkeypatch: pytest.MonkeyPatch
) -> None:
    await pending_procedure(lw)
    monkeypatch.setattr(lw.patterns._patterns, "discover", fail_with(StorageError("disk full")))

    result = await run(lw)

    assert result.status is RunStatus.PARTIAL
    assert statuses(result) == {
        "discover": StageStatus.FAILED,
        "reassess_patterns": StageStatus.SKIPPED,
        "synthesize": StageStatus.SKIPPED,
        "index": StageStatus.COMPLETED,
    }
    assert result.stages[0].detail == "StorageError"
    assert result.stages[1].detail == "requires discover"


async def test_failed_index_stage_does_not_undo_stored_knowledge(
    lw: LearnWeave, monkeypatch: pytest.MonkeyPatch
) -> None:
    pending = await pending_procedure(lw)
    error = StorageError("index unavailable")
    monkeypatch.setattr(lw.knowledge._consumption, "reconcile_scope", fail_with(error))

    result = await run(lw)

    assert result.status is RunStatus.PARTIAL
    assert statuses(result)["index"] is StageStatus.FAILED
    queue = await lw.governance.review_queue(ReviewQueueRequest(scope=SCOPE))
    assert pending.id in {artifact.id for artifact in queue}


async def test_reported_index_failures_make_the_run_partial(
    lw: LearnWeave, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def incomplete(*args: object) -> ReconcileReport:
        return ReconcileReport(indexed=("first",), failed=("second",))

    monkeypatch.setattr(lw.knowledge._consumption, "reconcile_scope", incomplete)
    result = await run(lw)

    assert result.status is RunStatus.PARTIAL
    assert result.stages[-1].status is StageStatus.FAILED
    assert result.stages[-1].counts == {"indexed": 1, "removed": 0, "failed": 1}


async def test_running_workflow_persists_stage_progress(
    make: Factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "progress.db"
    worker = await make(repository=SQLiteRepository(path))
    observer = await make(repository=SQLiteRepository(path))
    reached_index = asyncio.Event()
    release_index = asyncio.Event()
    reconcile = worker.knowledge._consumption.reconcile_scope

    async def delayed(scope: Scope) -> ReconcileReport:
        reached_index.set()
        await release_index.wait()
        return await reconcile(scope)

    monkeypatch.setattr(worker.knowledge._consumption, "reconcile_scope", delayed)
    async with asyncio.TaskGroup() as tasks:
        task = tasks.create_task(run(worker, idempotency_key="progress"))
        try:
            await asyncio.wait_for(reached_index.wait(), timeout=30)
            (progress,) = await observer.learning.runs(ListRunsRequest(scope=SCOPE))
            assert progress.status is RunStatus.RUNNING
            assert [stage.name for stage in progress.stages] == STAGES[RunKind.INCREMENTAL][:-1]
        finally:
            release_index.set()
    assert task.result().status is RunStatus.COMPLETED


@pytest.mark.parametrize("kind", [RunKind.REASSESSMENT, RunKind.TEMPORAL_REVIEW])
async def test_scheduled_reassessment_covers_population_beyond_the_batch_bound(
    make: Factory,
    kind: RunKind,
    clock: Clock,
) -> None:
    repository = InMemoryRepository()
    initial = await make(repository=repository)
    pending = await pending_procedure(initial)
    other = await initial.learning.propose(
        ProposeKnowledgeRequest(
            scope=SCOPE,
            claim="Warm the fallback cache before retrying deployment",
            subject="fallback deployment",
            explanation="confirmed in independent recovery trials",
            knowledge_type=KnowledgeType.PROCEDURAL,
            provenance=Provenance(source_id="operator", source_kind=SourceKind.HUMAN),
            evidence=verified_evidence(pending.id, clock()).evidence,
        )
    )
    assert other.id != pending.id
    capped = await make(
        LearnWeaveConfig(limits=OperationLimits(max_reassessment_records=1)),
        repository=repository,
    )

    result = await run(capped, kind)

    assert result.status is RunStatus.COMPLETED
    if kind is RunKind.REASSESSMENT:
        counts = result.stages[0].counts
        assert (counts["reassessed"], counts["batches"]) == (2, 2)


async def test_run_is_refused_while_another_instance_holds_the_scope_lease(
    make: Factory,
) -> None:
    repository = InMemoryRepository()
    first = await make(repository=repository)
    second = await make(repository=repository)
    lease = await first.learning._orchestration._acquire(SCOPE)
    assert lease is not None

    with pytest.raises(ConflictError, match="another learning run"):
        await run(second, RunKind.RECONCILE)

    await first.learning._orchestration._release(*lease)
    assert (await run(second, RunKind.RECONCILE)).status is RunStatus.COMPLETED


async def test_run_where_every_stage_fails_is_failed_and_resumable(
    lw: LearnWeave, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(lw.knowledge._consumption, "reconcile_scope", fail_with(StorageError("down")))
        failed = await run(lw, RunKind.RECONCILE, idempotency_key="nightly")
    assert failed.status is RunStatus.FAILED
    assert set(statuses(failed).values()) == {StageStatus.FAILED}

    resumed = await run(lw, RunKind.RECONCILE, idempotency_key="nightly")

    assert resumed.id == failed.id
    assert resumed.status is RunStatus.COMPLETED
    assert resumed.attempts == 2
    replay = await run(lw, RunKind.RECONCILE, idempotency_key="nightly")
    assert replay == resumed


async def test_an_idempotency_key_replays_only_the_same_request(
    lw: LearnWeave, clock: Clock
) -> None:
    since = clock() - timedelta(days=1)
    first = await run(lw, idempotency_key="window", since=since, until=clock())
    elsewhere = timezone(timedelta(hours=5, minutes=30))
    again = await run(
        lw,
        idempotency_key="window",
        since=since.astimezone(elsewhere),
        until=clock().astimezone(elsewhere),
    )
    assert again == first
    assert first.request_fingerprint is not None


@pytest.mark.parametrize(
    "change",
    [
        {"kind": RunKind.HISTORICAL},
        {"since": "earlier"},
        {"until": "later"},
        {"model_wording": True},
        {"actor": "someone-else"},
        {"principal": "operator"},
    ],
    ids=["kind", "since", "until", "model_wording", "actor", "principal"],
)
async def test_reusing_an_idempotency_key_for_a_different_request_conflicts(
    lw: LearnWeave, clock: Clock, change: dict[str, Any]
) -> None:
    base: dict[str, Any] = {
        "kind": RunKind.INCREMENTAL,
        "since": clock() - timedelta(days=1),
        "until": clock(),
    }
    first = await run(lw, idempotency_key="nightly", **base)
    if change.get("since") == "earlier":
        change = {"since": base["since"] - timedelta(hours=1)}
    if change.get("until") == "later":
        change = {"until": base["until"] + timedelta(hours=1)}

    with pytest.raises(ConflictError, match="'nightly' was already used for a different request"):
        await run(lw, idempotency_key="nightly", **{**base, **change})
    assert await lw.learning.runs(ListRunsRequest(scope=SCOPE)) == [first]


async def test_a_different_request_cannot_resume_an_interrupted_run(
    lw: LearnWeave, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(lw.knowledge._consumption, "reconcile_scope", fail_with(StorageError("down")))
        failed = await run(lw, RunKind.RECONCILE, idempotency_key="retry")
    assert failed.status is RunStatus.FAILED
    with pytest.raises(ConflictError):
        await run(lw, RunKind.TEMPORAL_REVIEW, idempotency_key="retry")
    resumed = await run(lw, RunKind.RECONCILE, idempotency_key="retry")
    assert (resumed.status, resumed.attempts) == (RunStatus.COMPLETED, 2)


async def test_concurrent_same_key_runs_execute_once(
    make: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = InMemoryRepository()
    first, second = await make(repository=repository), await make(repository=repository)
    release, entered = asyncio.Event(), asyncio.Event()
    calls = 0

    async def slow_reconcile(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        entered.set()
        await release.wait()
        return await reconcile(*args, **kwargs)

    reconcile = first.knowledge._consumption.reconcile_scope
    monkeypatch.setattr(first.knowledge._consumption, "reconcile_scope", slow_reconcile)
    monkeypatch.setattr(second.knowledge._consumption, "reconcile_scope", slow_reconcile)

    owner = asyncio.create_task(run(first, RunKind.RECONCILE, idempotency_key="once"))
    await entered.wait()
    other = await run(second, RunKind.RECONCILE, idempotency_key="once")
    assert other.status is RunStatus.RUNNING
    release.set()
    finished = await owner

    assert calls == 1
    assert other.id == finished.id
    assert finished.status is RunStatus.COMPLETED
    assert finished.attempts == 1
    assert await run(second, RunKind.RECONCILE, idempotency_key="once") == finished


async def test_a_run_abandoned_by_a_crashed_owner_resumes_after_its_lease(
    make: Factory, clock: Clock
) -> None:
    repository = InMemoryRepository()
    crashed = await make(repository=repository)
    service = crashed.learning._orchestration
    opened, execute = await service._open(
        RunLearningRequest(scope=SCOPE, kind=RunKind.RECONCILE, idempotency_key="orphan")
    )
    assert execute
    assert opened.lease_expires_at is not None
    survivor = await make(repository=repository)

    waiting = await run(survivor, RunKind.RECONCILE, idempotency_key="orphan")
    assert (waiting.status, waiting.attempts) == (RunStatus.RUNNING, 1)

    clock.advance(seconds=601 + 30)
    resumed = await run(survivor, RunKind.RECONCILE, idempotency_key="orphan")
    assert (resumed.status, resumed.attempts) == (RunStatus.COMPLETED, 2)
    assert resumed.lease_expires_at is None


@pytest.mark.parametrize("same", [True, False], ids=["same-request", "different-request"])
async def test_a_run_started_first_by_another_process_is_not_run_again(
    make: Factory, same: bool
) -> None:
    repository = RacingRepository()
    lw, other = await make(repository=repository), await make(repository=repository)
    won: list[LearningRun] = []

    async def competitor() -> None:
        kind = RunKind.RECONCILE if same else RunKind.TEMPORAL_REVIEW
        # Bypass the scope lease to reach the idempotency race it normally prevents.
        request = RunLearningRequest(scope=SCOPE, kind=kind, idempotency_key="race")
        won.append(await other.learning._orchestration._execute(request))

    repository.race = (LearningRun.KIND, competitor)
    if same:
        assert await run(lw, RunKind.RECONCILE, idempotency_key="race") == won[0]
    else:
        with pytest.raises(ConflictError, match="different request"):
            await run(lw, RunKind.RECONCILE, idempotency_key="race")
    assert won[0].attempts == 1
    assert await lw.learning.runs(ListRunsRequest(scope=SCOPE)) == won


async def test_a_run_resumed_first_by_another_process_is_not_run_again(
    make: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = RacingRepository()
    lw, other = await make(repository=repository), await make(repository=repository)
    with monkeypatch.context() as patch:
        patch.setattr(lw.knowledge._consumption, "reconcile_scope", fail_with(StorageError("down")))
        failed = await run(lw, RunKind.RECONCILE, idempotency_key="retry")
    assert failed.status is RunStatus.FAILED
    won: list[LearningRun] = []

    async def competitor() -> None:
        request = RunLearningRequest(scope=SCOPE, kind=RunKind.RECONCILE, idempotency_key="retry")
        won.append(await other.learning._orchestration._execute(request))

    repository.race = (LearningRun.KIND, competitor)
    resumed = await run(lw, RunKind.RECONCILE, idempotency_key="retry")
    assert resumed == won[0]
    assert (resumed.status, resumed.attempts) == (RunStatus.COMPLETED, 2)


async def test_timeout_before_any_stage_completes_fails_the_run(
    make: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    lw = await make(LearnWeaveConfig(limits=OperationLimits(run_timeout=0.05)))
    monkeypatch.setattr(lw.patterns._patterns, "discover", hang)

    result = await run(lw)

    assert result.status is RunStatus.FAILED
    (stage,) = result.stages
    assert (stage.name, stage.status, stage.detail) == (
        "timeout",
        StageStatus.FAILED,
        "run timeout exceeded",
    )


async def test_timeout_after_a_completed_stage_is_partial(
    make: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    lw = await make(LearnWeaveConfig(limits=OperationLimits(run_timeout=0.2)))
    monkeypatch.setattr(lw.knowledge._consumption, "reconcile_scope", hang)

    result = await run(lw, RunKind.TEMPORAL_REVIEW)

    assert result.status is RunStatus.PARTIAL
    assert statuses(result) == {
        "temporal_review": StageStatus.COMPLETED,
        "timeout": StageStatus.FAILED,
    }


async def test_cancellation_is_recorded_then_reraised_and_the_run_resumes(
    lw: LearnWeave, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()

    async def blocked(*args: object, **kwargs: object) -> None:
        started.set()
        await asyncio.sleep(60)

    with monkeypatch.context() as patch:
        patch.setattr(lw.patterns._patterns, "discover", blocked)
        task = asyncio.create_task(run(lw, idempotency_key="cancel-me"))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    (cancelled,) = await lw.learning.runs(ListRunsRequest(scope=SCOPE))
    assert cancelled.status is RunStatus.CANCELLED
    assert cancelled.finished_at is not None

    resumed = await run(lw, idempotency_key="cancel-me")
    assert resumed.id == cancelled.id
    assert resumed.status is RunStatus.COMPLETED
    assert resumed.attempts == 2


async def test_runs_are_listed_newest_first_and_fetched_by_id(
    lw: LearnWeave, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = await run(lw, RunKind.RECONCILE)
    clock.advance(minutes=1)
    with monkeypatch.context() as patch:
        patch.setattr(lw.knowledge._consumption, "reconcile_scope", fail_with(StorageError("down")))
        second = await run(lw, RunKind.TEMPORAL_REVIEW)
    assert second.status is RunStatus.PARTIAL

    listed = await lw.learning.runs(ListRunsRequest(scope=SCOPE))
    assert [item.id for item in listed] == [second.id, first.id]
    limited = await lw.learning.runs(ListRunsRequest(scope=SCOPE, limit=1))
    assert [item.id for item in limited] == [second.id]
    completed = await lw.learning.runs(ListRunsRequest(scope=SCOPE, status=RunStatus.COMPLETED))
    assert [item.id for item in completed] == [first.id]

    assert await lw.learning.get_run(GetRunRequest(scope=SCOPE, run_id=first.id)) == first
    with pytest.raises(NotFoundError):
        await lw.learning.get_run(GetRunRequest(scope=SCOPE, run_id="run_missing"))


async def test_a_keyed_run_is_refused_while_an_unrelated_run_holds_the_scope(
    make: Factory,
) -> None:
    repository = InMemoryRepository()
    first, second = await make(repository=repository), await make(repository=repository)
    assert await first.learning._orchestration._acquire(SCOPE) is not None

    with pytest.raises(ConflictError, match="another learning run"):
        await run(second, RunKind.RECONCILE, idempotency_key="nightly")


async def test_a_run_loses_the_scope_lease_to_a_concurrent_acquirer(make: Factory) -> None:
    repository = RacingRepository()
    lw, other = await make(repository=repository), await make(repository=repository)

    async def competitor() -> None:
        assert await other.learning._orchestration._acquire(SCOPE) is not None

    repository.race = (RunLease.KIND, competitor)
    with pytest.raises(ConflictError, match="another learning run"):
        await run(lw, RunKind.RECONCILE)


async def test_an_attempt_that_outlived_its_lease_cannot_overwrite_the_resumed_run(
    make: Factory, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = InMemoryRepository()
    slow, survivor = await make(repository=repository), await make(repository=repository)
    release, entered = asyncio.Event(), asyncio.Event()
    reconcile = slow.knowledge._consumption.reconcile_scope

    async def stalled(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        await release.wait()
        return await reconcile(*args, **kwargs)

    monkeypatch.setattr(slow.knowledge._consumption, "reconcile_scope", stalled)
    stale = asyncio.create_task(run(slow, RunKind.RECONCILE, idempotency_key="late"))
    await entered.wait()
    clock.advance(seconds=601 + 30)
    resumed = await run(survivor, RunKind.RECONCILE, idempotency_key="late")
    assert (resumed.status, resumed.attempts) == (RunStatus.COMPLETED, 2)
    stale.cancel()

    with pytest.raises(ConflictError, match="no longer owned"):
        await stale
    assert await run(survivor, RunKind.RECONCILE, idempotency_key="late") == resumed
