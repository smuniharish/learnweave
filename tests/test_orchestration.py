"""Learning orchestration: run kinds, idempotency, failures, timeouts and cancellation."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest

from learnweave import LearnWeaveConfig, NotFoundError, SkillIntegrationError, StorageError
from learnweave.config import OperationLimits, SkillsConfig
from learnweave.governance import ReviewQueueRequest
from learnweave.knowledge import KnowledgeStatus
from learnweave.orchestration import (
    GetRunRequest,
    ListRunsRequest,
    RunKind,
    RunLearningRequest,
    RunStatus,
    StageStatus,
)
from tests.support import SCOPE, active_procedure, current, pending_procedure

if TYPE_CHECKING:
    from learnweave import LearnWeave
    from learnweave.orchestration import LearningRun
    from tests.conftest import Factory
    from tests.support import Clock, FakeGateway

STAGES = {
    RunKind.INCREMENTAL: ["discover", "reassess_patterns", "synthesize", "index", "skills"],
    RunKind.HISTORICAL: ["discover", "reassess_patterns", "synthesize", "index", "skills"],
    RunKind.REASSESSMENT: ["reassess", "index", "skills"],
    RunKind.TEMPORAL_REVIEW: ["temporal_review", "index"],
    RunKind.SKILLS: ["skills", "reconcile_skills"],
    RunKind.RECONCILE: ["index", "reconcile_skills"],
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


async def test_temporal_review_reassesses_due_knowledge(lw: LearnWeave, clock: Clock) -> None:
    await active_procedure(lw, clock)
    clock.advance(days=400)

    result = await run(lw, RunKind.TEMPORAL_REVIEW)

    assert result.status is RunStatus.COMPLETED
    assert result.stages[0].counts["due"] == 1


async def test_reconcile_skips_skill_reconciliation_when_skills_are_disabled(
    make: Factory,
) -> None:
    lw = await make(LearnWeaveConfig(skills=SkillsConfig(enabled=False)))

    result = await run(lw, RunKind.RECONCILE)

    assert result.status is RunStatus.COMPLETED
    assert result.stages[1].counts == {}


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
        "skills": StageStatus.COMPLETED,
    }
    assert result.stages[0].detail == "StorageError"
    assert result.stages[1].detail == "requires discover"


async def test_failed_skill_stage_does_not_undo_stored_knowledge(
    lw: LearnWeave, monkeypatch: pytest.MonkeyPatch
) -> None:
    pending = await pending_procedure(lw)
    error = SkillIntegrationError("agskillmanager", "unavailable")
    monkeypatch.setattr(lw._skills, "auto_promote", fail_with(error))

    result = await run(lw)

    assert result.status is RunStatus.PARTIAL
    assert statuses(result)["skills"] is StageStatus.FAILED
    queue = await lw.governance.review_queue(ReviewQueueRequest(scope=SCOPE))
    assert pending.id in {artifact.id for artifact in queue}


async def test_failed_skill_manager_calls_keep_active_knowledge(
    make: Factory, clock: Clock, gateway: FakeGateway
) -> None:
    skills = SkillsConfig(auto_promote=True, require_proposal_approval=False)
    lw = await make(LearnWeaveConfig(skills=skills))
    active = await active_procedure(lw, clock)
    gateway.fail("register", *[SkillIntegrationError("agskillmanager", "down")] * 20)

    result = await run(lw, RunKind.SKILLS)

    assert result.status is RunStatus.COMPLETED
    assert result.stages[0].counts["failed"] == 1
    assert (await current(lw, active.id)).status is KnowledgeStatus.ACTIVE


async def test_run_where_every_stage_fails_is_failed_and_resumable(
    lw: LearnWeave, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(lw.knowledge._consumption, "reconcile_scope", fail_with(StorageError("down")))
        patch.setattr(lw._skills, "reconcile", fail_with(StorageError("down")))
        failed = await run(lw, RunKind.RECONCILE, idempotency_key="nightly")
    assert failed.status is RunStatus.FAILED
    assert set(statuses(failed).values()) == {StageStatus.FAILED}

    resumed = await run(lw, RunKind.RECONCILE, idempotency_key="nightly")

    assert resumed.id == failed.id
    assert resumed.status is RunStatus.COMPLETED
    assert resumed.attempts == 2
    replay = await run(lw, RunKind.RECONCILE, idempotency_key="nightly")
    assert replay == resumed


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
    monkeypatch.setattr(lw._skills, "reconcile", hang)

    result = await run(lw, RunKind.RECONCILE)

    assert result.status is RunStatus.PARTIAL
    assert statuses(result) == {"index": StageStatus.COMPLETED, "timeout": StageStatus.FAILED}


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
        patch.setattr(lw._skills, "reconcile", fail_with(StorageError("down")))
        second = await run(lw, RunKind.RECONCILE)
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
