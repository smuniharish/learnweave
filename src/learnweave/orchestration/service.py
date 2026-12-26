"""Learning Orchestration: bounded, idempotent, auditable learning runs.

A run is a fixed sequence of stages over one scope. Every stage commits its
own work, so a failure in a later stage, such as a retrieval index outage,
never undoes stored experience or knowledge. This is not a workflow engine.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import UTC, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, ClassVar, override

from pydantic import AwareDatetime, Field

from learnweave.core.models import (
    FrozenModel,
    Identifier,
    Request,
    Scope,
    fingerprint,
    new_id,
    stable_id,
)
from learnweave.core.runtime import Action
from learnweave.errors import ConflictError, LearnWeaveError, NotFoundError
from learnweave.intelligence.service import DiscoverPatternsRequest
from learnweave.learning.service import SynthesizeKnowledgeRequest
from learnweave.repositories.base import IndexValues, Record, Store, index_of
from learnweave.temporal.service import ReassessmentTrigger

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime

    from learnweave.consumption.service import ConsumptionService
    from learnweave.core.runtime import Runtime
    from learnweave.intelligence.service import PatternService
    from learnweave.knowledge.ledger import KnowledgeLedger
    from learnweave.learning.service import LearningService
    from learnweave.temporal.service import TemporalService

logger = logging.getLogger("learnweave")


class RunKind(StrEnum):
    """What a learning run does.

    Attributes:
        INCREMENTAL: Discover over a time window, reassess, synthesize, sync the index.
        HISTORICAL: Discover over all experiences, retiring unsupported patterns.
        REASSESSMENT: Reassess all governed knowledge against current evidence and policy.
        TEMPORAL_REVIEW: Reassess knowledge that is due, stale or expired.
        RECONCILE: Reconcile the retrieval index with authoritative state.
    """

    INCREMENTAL = "incremental"
    HISTORICAL = "historical"
    REASSESSMENT = "reassessment"
    TEMPORAL_REVIEW = "temporal_review"
    RECONCILE = "reconcile"


class RunStatus(StrEnum):
    """Processing state of a run."""

    RUNNING = "running"
    COMPLETED = "completed"
    PARTIAL = "partial"
    """Some stages failed; the work of completed stages is kept."""
    FAILED = "failed"
    CANCELLED = "cancelled"


class StageStatus(StrEnum):
    """Result of one stage."""

    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"


class StageResult(FrozenModel):
    """Outcome of one stage.

    Attributes:
        name: Stage name.
        status: Result.
        counts: Numbers of affected records by kind.
        detail: Short explanation, such as the error type of a failure.
    """

    name: str
    status: StageStatus
    counts: dict[str, int] = {}
    detail: str | None = None


class LearningRun(Record):
    """Auditable record of one learning run.

    Attributes:
        kind: What the run does.
        status: Processing state.
        stages: Stage results so far.
        idempotency_key: Key that makes repeated submissions return this run.
        request_fingerprint: Canonical hash of the request a key was first used
            with; reusing the key for a different request is a conflict.
        actor: Who started it.
        started_at: Start time.
        finished_at: End time.
        attempts: Number of times the run was started; above 1 after a resume.
        lease_expires_at: While running, when the current attempt is presumed
            dead and may be resumed; until then another caller gets the run back.
        revision: Number of changes.
    """

    KIND: ClassVar[str] = "learning_run"
    kind: RunKind
    status: RunStatus
    stages: tuple[StageResult, ...] = ()
    idempotency_key: str | None = None
    request_fingerprint: str | None = None
    actor: str
    started_at: AwareDatetime
    finished_at: AwareDatetime | None = None
    attempts: int = 1
    lease_expires_at: AwareDatetime | None = None
    revision: int = 1

    @override
    def index_values(self) -> IndexValues:
        return index_of(status=self.status.value, kind=self.kind.value)


class RunLease(Record):
    """Durable lease that admits one learning run per scope across instances.

    Attributes:
        holder: Random token of the attempt holding the lease.
        expires_at: When the lease lapses; released leases expire at release time.
    """

    KIND: ClassVar[str] = "learning_lease"
    holder: str
    expires_at: AwareDatetime


class RunLearningRequest(Request):
    """Start, or resume, a learning run.

    Attributes:
        scope: Scope to learn in.
        kind: What the run does.
        since: Window start for incremental discovery.
        until: Window end for incremental discovery.
        model_wording: Let the configured model reword synthesized claims.
        idempotency_key: Repeating a key with the same request returns the
            finished run, or resumes one that was interrupted. Reusing it for a
            different request raises `ConflictError`.
        actor: Who starts the run.
    """

    scope: Scope
    kind: RunKind = RunKind.INCREMENTAL
    since: AwareDatetime | None = None
    until: AwareDatetime | None = None
    model_wording: bool = False
    idempotency_key: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    actor: Identifier = "learnweave"


class GetRunRequest(Request):
    """Fetch one learning run."""

    scope: Scope
    run_id: Identifier


class ListRunsRequest(Request):
    """List learning runs, newest first."""

    scope: Scope
    status: RunStatus | None = None
    limit: Annotated[int, Field(ge=1, le=1_000)] = 50


_Stage = tuple[str, "Callable[[], Awaitable[dict[str, int] | StageResult]]", tuple[str, ...]]
_FINISHED = frozenset({RunStatus.COMPLETED, RunStatus.PARTIAL})
# Margin past the run timeout for the owner to record its result.
_LEASE_GRACE = timedelta(seconds=30)
_LEASE_ID = "scope"


class OrchestrationService:
    """Learning Orchestration domain."""

    def __init__(
        self,
        runtime: Runtime,
        ledger: KnowledgeLedger,
        patterns: PatternService,
        learning: LearningService,
        temporal: TemporalService,
        consumption: ConsumptionService,
    ) -> None:
        self._runtime = runtime
        self._ledger = ledger
        self._patterns = patterns
        self._learning = learning
        self._temporal = temporal
        self._consumption = consumption
        self._locks: dict[str, asyncio.Lock] = {}

    async def run(self, request: RunLearningRequest) -> LearningRun:
        """Run the stages of ``request.kind`` under the run timeout.

        Runs in the same scope are serialized on this instance, and across
        instances sharing the storage by a durable scope lease that expires
        shortly after the run timeout. Progress is saved after each stage.
        Cancellation is recorded and re-raised; a timeout ends the run as
        partial or failed.

        Raises:
            ConflictError: Another instance is running a learning run in the
                scope. Repeating an idempotency key returns that run instead.
        """
        runtime = self._runtime
        await runtime.authorize(request.principal, request.scope, Action.LEARN, "learning.run")
        lock = self._locks.setdefault(request.scope.key, asyncio.Lock())
        async with lock:
            lease = await self._acquire(request.scope)
            if lease is None:
                existing = await self._existing(request)
                if existing is not None:
                    return existing
                raise ConflictError("another learning run is in progress in this scope")
            try:
                return await self._execute(request)
            finally:
                await asyncio.shield(self._release(*lease))

    async def _execute(self, request: RunLearningRequest) -> LearningRun:
        runtime = self._runtime
        run, execute = await self._open(request)
        if not execute:
            return run
        stages: list[StageResult] = []
        try:
            async with asyncio.timeout(runtime.config.limits.run_timeout):
                for name, operation, needs in self._plan(request):
                    stages.append(await self._stage(name, operation, needs, stages))
                    checkpoint = run.evolve(stages=tuple(stages), revision=run.revision + 1)
                    await runtime.store.commit(
                        [Store.put(checkpoint, expected_revision=run.revision)]
                    )
                    run = checkpoint
            status = _status(stages)
        except TimeoutError:
            stages.append(
                StageResult(
                    name="timeout", status=StageStatus.FAILED, detail="run timeout exceeded"
                )
            )
            status = (
                RunStatus.PARTIAL
                if any(s.status is StageStatus.COMPLETED for s in stages)
                else RunStatus.FAILED
            )
        except asyncio.CancelledError:
            await asyncio.shield(self._finish(run, stages, RunStatus.CANCELLED))
            raise
        return await self._finish(run, stages, status)

    async def _acquire(self, scope: Scope) -> tuple[RunLease, int] | None:
        """Take the scope's run lease unless a live one is held; return it with its revision."""
        store = self._runtime.store
        found = await store.get_with_revision(RunLease, scope, _LEASE_ID)
        if found is not None and self._runtime.clock() < found[0].expires_at:
            return None
        revision = 0 if found is None else found[1]
        lease = RunLease(
            id=_LEASE_ID, scope=scope, holder=new_id("lease"), expires_at=self._lease()
        )
        try:
            await store.commit([Store.put(lease, expected_revision=revision)])
        except ConflictError:
            return None
        return lease, revision + 1

    async def _release(self, lease: RunLease, revision: int) -> None:
        # A failed release only delays the next run until the lease expires.
        with contextlib.suppress(LearnWeaveError):
            await self._runtime.store.commit(
                [
                    Store.put(
                        lease.evolve(expires_at=self._runtime.clock()), expected_revision=revision
                    )
                ]
            )

    async def _existing(self, request: RunLearningRequest) -> LearningRun | None:
        """Return the run an idempotency key already names, if any."""
        if request.idempotency_key is None:
            return None
        run_id = stable_id("run", request.scope.key, request.idempotency_key)
        run = await self._runtime.store.get(LearningRun, request.scope, run_id)
        if run is not None:
            _require_same(run, _identity(request, request.principal or request.actor))
        return run

    async def get(self, request: GetRunRequest) -> LearningRun:
        """Return one run."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "learning.get_run"
        )
        run = await self._runtime.store.get(LearningRun, request.scope, request.run_id)
        if run is None:
            raise NotFoundError("learning run not found")
        return run

    async def runs(self, request: ListRunsRequest) -> list[LearningRun]:
        """Return runs, newest first."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "learning.list_runs"
        )
        if request.status is None:
            runs = await self._runtime.store.find(LearningRun, request.scope)
        else:
            runs = await self._runtime.store.find(
                LearningRun, request.scope, field="status", value=request.status.value
            )
        runs.sort(key=lambda run: (run.started_at, run.id), reverse=True)
        return runs[: request.limit]

    async def _open(self, request: RunLearningRequest) -> tuple[LearningRun, bool]:
        """Return the run and whether this call should execute its stages."""
        store = self._runtime.store
        actor = request.principal or request.actor
        identity = None if request.idempotency_key is None else _identity(request, actor)
        if request.idempotency_key is not None:
            run_id = stable_id("run", request.scope.key, request.idempotency_key)
            found = await store.get_with_revision(LearningRun, request.scope, run_id)
            if found is not None:
                return await self._resume(*found, identity)
        else:
            run_id = new_id("run")
        run = LearningRun(
            id=run_id,
            scope=request.scope,
            kind=request.kind,
            status=RunStatus.RUNNING,
            idempotency_key=request.idempotency_key,
            request_fingerprint=identity,
            actor=actor,
            started_at=self._runtime.clock(),
            lease_expires_at=self._lease(),
        )
        try:
            await store.commit(
                [
                    Store.put(run, expected_revision=0),
                    self._runtime.audit(
                        request.scope,
                        subject_kind="learning_run",
                        subject_id=run.id,
                        action="run.started",
                        actor=actor,
                        details={"kind": request.kind.value},
                    ),
                ]
            )
        except ConflictError:
            # Another process started the same key first; never run it twice.
            found = await store.get_with_revision(LearningRun, request.scope, run_id)
            assert found is not None
            _require_same(found[0], identity)
            return found[0], False
        return run, True

    async def _resume(
        self, run: LearningRun, revision: int, identity: str | None
    ) -> tuple[LearningRun, bool]:
        _require_same(run, identity)
        if run.status in _FINISHED:
            return run, False
        live = run.lease_expires_at is not None and self._runtime.clock() < run.lease_expires_at
        if run.status is RunStatus.RUNNING and live:
            return run, False
        resumed = run.evolve(
            status=RunStatus.RUNNING,
            stages=(),
            attempts=run.attempts + 1,
            revision=revision + 1,
            finished_at=None,
            lease_expires_at=self._lease(),
        )
        try:
            await self._runtime.store.commit([Store.put(resumed, expected_revision=revision)])
        except ConflictError:
            # Another caller resumed it first.
            found = await self._runtime.store.get_with_revision(LearningRun, run.scope, run.id)
            assert found is not None
            return found[0], False
        return resumed, True

    def _lease(self) -> datetime:
        timeout = timedelta(seconds=self._runtime.config.limits.run_timeout)
        return self._runtime.clock() + timeout + _LEASE_GRACE

    async def _finish(
        self, run: LearningRun, stages: list[StageResult], status: RunStatus
    ) -> LearningRun:
        runtime = self._runtime
        # A timeout or cancellation may race a successful checkpoint commit.
        # Finalize only the current attempt, without trusting our last revision.
        latest = await runtime.store.get_with_revision(LearningRun, run.scope, run.id)
        if (
            latest is None
            or latest[0].attempts != run.attempts
            or latest[0].status is not RunStatus.RUNNING
        ):
            raise ConflictError("the learning run is no longer owned by this attempt")
        current, revision = latest
        finished = current.evolve(
            status=status,
            stages=tuple(stages),
            finished_at=runtime.clock(),
            lease_expires_at=None,
            revision=revision + 1,
        )
        await runtime.store.commit(
            [
                Store.put(finished, expected_revision=revision),
                runtime.audit(
                    run.scope,
                    subject_kind="learning_run",
                    subject_id=run.id,
                    action=f"run.{status.value}",
                    actor=run.actor,
                    details={stage.name: stage.status.value for stage in stages},
                ),
            ]
        )
        assert finished.finished_at is not None
        await runtime.emit(
            "learning.run_finished",
            run.scope,
            run.id,
            status=status.value,
            kind=run.kind.value,
            attempts=finished.attempts,
            duration_seconds=max(0.0, (finished.finished_at - run.started_at).total_seconds()),
        )
        return finished

    async def _stage(
        self,
        name: str,
        operation: Callable[[], Awaitable[dict[str, int] | StageResult]],
        needs: tuple[str, ...],
        done: list[StageResult],
    ) -> StageResult:
        blocked = [
            stage.name
            for stage in done
            if stage.name in needs and stage.status is not StageStatus.COMPLETED
        ]
        if blocked:
            return StageResult(
                name=name, status=StageStatus.SKIPPED, detail=f"requires {', '.join(blocked)}"
            )
        try:
            outcome = await operation()
        except LearnWeaveError as error:
            logger.warning(
                "learning stage failed", extra={"stage": name, "error": type(error).__name__}
            )
            return StageResult(name=name, status=StageStatus.FAILED, detail=type(error).__name__)
        if isinstance(outcome, StageResult):
            return outcome
        return StageResult(name=name, status=StageStatus.COMPLETED, counts=outcome)

    def _plan(self, request: RunLearningRequest) -> list[_Stage]:
        scope, actor = request.scope, request.principal or request.actor

        async def authorize(action: Action, operation: str) -> None:
            # Stages that call internal services check the run's principal here,
            # so a run never performs more than its caller may do directly.
            await self._runtime.authorize(request.principal, scope, action, operation)

        async def discover() -> dict[str, int] | StageResult:
            historical = request.kind is RunKind.HISTORICAL
            result = await self._patterns.discover(
                DiscoverPatternsRequest(
                    scope=scope,
                    since=None if historical else request.since,
                    until=None if historical else request.until,
                    retire_missing=historical,
                    principal=request.principal,
                )
            )
            counts = {
                "analysed_experiences": result.analysed_experiences,
                "created": len(result.created),
                "updated": len(result.updated),
                "unchanged": len(result.unchanged),
                "retired": len(result.retired),
            }
            if not result.complete:
                return StageResult(
                    name="discover",
                    status=StageStatus.FAILED,
                    counts=counts,
                    detail="range exceeds max_records_per_run; no patterns were changed",
                )
            return counts

        async def reassess_patterns() -> dict[str, int]:
            await authorize(Action.LEARN, "temporal.reassess")
            result = await self._temporal.on_patterns(scope, None, actor)
            return {"reassessed": len(result.reassessments), "changed": len(result.changed)}

        async def synthesize() -> dict[str, int]:
            result = await self._learning.synthesize(
                SynthesizeKnowledgeRequest(
                    scope=scope, model_wording=request.model_wording, principal=request.principal
                )
            )
            return {
                "created": len(result.created),
                "revised": len(result.revised),
                "unchanged": len(result.unchanged),
                "skipped": len(result.skipped),
            }

        async def reassess_all() -> dict[str, int]:
            # Each batch stores its progress, so a timed-out or interrupted run
            # leaves the sweep for the next reassessment run to continue.
            await authorize(Action.LEARN, "temporal.reassess")
            reassessed = changed = batches = 0
            while True:
                result = await self._temporal.sweep(
                    scope, ReassessmentTrigger.POLICY, "scheduled reassessment", actor=actor
                )
                batches += 1
                reassessed += len(result.reassessments)
                changed += len(result.changed)
                if result.complete:
                    return {"reassessed": reassessed, "changed": changed, "batches": batches}

        async def temporal_review() -> dict[str, int]:
            await authorize(Action.LEARN, "temporal.reassess")
            await authorize(Action.READ, "temporal.due")
            due = await self._temporal.due_batch(
                scope, limit=self._runtime.config.limits.max_reassessment_records
            )
            artifacts = [
                artifact
                for item in due
                if (artifact := await self._ledger.get(scope, item.artifact_id))
            ]
            result = await self._temporal.run(
                artifacts, ReassessmentTrigger.TIME, "scheduled temporal review", actor=actor
            )
            return {"due": len(due), "changed": len(result.changed)}

        async def index() -> dict[str, int] | StageResult:
            await authorize(Action.MAINTAIN, "knowledge.reconcile")
            report = await self._consumption.reconcile_scope(scope)
            counts = {
                "indexed": len(report.indexed),
                "removed": len(report.removed),
                "failed": len(report.failed),
            }
            if report.failed:
                return StageResult(
                    name="index",
                    status=StageStatus.FAILED,
                    counts=counts,
                    detail="index synchronization incomplete; reconciliation can retry",
                )
            return counts

        plans: dict[RunKind, list[_Stage]] = {
            RunKind.INCREMENTAL: [
                ("discover", discover, ()),
                ("reassess_patterns", reassess_patterns, ("discover",)),
                ("synthesize", synthesize, ("discover",)),
                ("index", index, ()),
            ],
            RunKind.REASSESSMENT: [
                ("reassess", reassess_all, ()),
                ("index", index, ()),
            ],
            RunKind.TEMPORAL_REVIEW: [
                ("temporal_review", temporal_review, ()),
                ("index", index, ()),
            ],
            RunKind.RECONCILE: [("index", index, ())],
        }
        plans[RunKind.HISTORICAL] = plans[RunKind.INCREMENTAL]
        return plans[request.kind]


def _identity(request: RunLearningRequest, actor: str) -> str:
    """Fingerprint everything that determines what a run does and on whose behalf."""
    return fingerprint(
        {
            "scope": request.scope.key,
            "kind": request.kind.value,
            "since": None if request.since is None else request.since.astimezone(UTC).isoformat(),
            "until": None if request.until is None else request.until.astimezone(UTC).isoformat(),
            "model_wording": request.model_wording,
            "actor": actor,
        }
    )


def _require_same(run: LearningRun, identity: str | None) -> None:
    if run.request_fingerprint != identity:
        raise ConflictError(
            f"idempotency key {run.idempotency_key!r} was already used for a different request"
        )


def _status(stages: list[StageResult]) -> RunStatus:
    if all(stage.status is not StageStatus.FAILED for stage in stages):
        return RunStatus.COMPLETED
    if any(stage.status is StageStatus.COMPLETED for stage in stages):
        return RunStatus.PARTIAL
    return RunStatus.FAILED
