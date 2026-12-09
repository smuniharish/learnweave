"""The `LearnWeave` facade: one object that wires and owns every domain."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Self

from learnweave.config import Deployment, LearnWeaveConfig
from learnweave.consumption.service import ConsumptionService
from learnweave.core.models import utc_now
from learnweave.core.resilience import ExternalCaller
from learnweave.core.runtime import AllowAllPolicy, Runtime
from learnweave.errors import ClosedError, ConfigurationError
from learnweave.evaluation.service import EvaluationService
from learnweave.evidence.service import EvidenceService
from learnweave.experiences.service import ExperienceService
from learnweave.governance.policy import Assessor
from learnweave.governance.service import GovernanceService
from learnweave.integrations.retrievalloom import RetrievalLoomIndex
from learnweave.intelligence.detectors import DEFAULT_DETECTORS
from learnweave.intelligence.service import PatternService, PatternWriter
from learnweave.knowledge.ledger import KnowledgeLedger
from learnweave.knowledge.service import KnowledgeService
from learnweave.learning.service import LearningService
from learnweave.namespaces import (
    EvaluationNamespace,
    EvidenceNamespace,
    ExperienceNamespace,
    GovernanceNamespace,
    KnowledgeNamespace,
    LearningNamespace,
    PatternNamespace,
    SkillNamespace,
    TemporalNamespace,
)
from learnweave.orchestration.service import OrchestrationService
from learnweave.repositories.base import Durability, Store
from learnweave.repositories.memory import InMemoryRepository
from learnweave.repositories.sqlite import SQLiteRepository
from learnweave.skills.service import SkillService
from learnweave.temporal.retention import RetentionService
from learnweave.temporal.service import TemporalService

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence
    from datetime import datetime
    from types import TracebackType

    from retrievalloom import RetrievalEngine
    from retrievalloom.contracts.models import NLIABC
    from skill_manager import SkillManager

    from learnweave.core.runtime import AccessPolicy, EventSink
    from learnweave.integrations.assistant import ModelAssistant
    from learnweave.integrations.llm import ModelProvider
    from learnweave.intelligence.detectors import PatternDetector
    from learnweave.repositories.base import Repository
    from learnweave.skills.gateway import SkillGateway


class LifecycleState(StrEnum):
    """Where a `LearnWeave` instance is in its lifecycle."""

    NOT_STARTED = "not_started"
    """Not started yet, or a failed start released everything it opened."""
    STARTING = "starting"
    """`start` is initializing owned resources."""
    STARTED = "started"
    """Every owned resource is initialized."""
    CLOSING = "closing"
    """`close` is releasing owned resources; new operations are rejected."""
    CLEANUP_PENDING = "cleanup_pending"
    """Releasing at least one owned resource failed; calling `close` (or
    `start`, after a failed start) retries only what is still open."""
    CLOSED = "closed"
    """Every owned resource is released; operations raise `ClosedError`."""


logger = logging.getLogger(__name__)


@dataclass(slots=True)
class _Resource:
    name: str
    close: Callable[[], Awaitable[None]]
    is_open: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class Components:
    """Optional replacements for the components LearnWeave would create.

    Ownership decides which component LearnWeave closes: LearnWeave closes
    what it owns, exactly once, and never closes what the caller owns.

    Attributes:
        repository: Authoritative storage. Defaults to SQLite at
            ``config.storage.path``, or memory when no path is configured.
            LearnWeave owns it: `start` initializes it and `close` closes it.
            Production deployments require `Durability.DURABLE`.
        retrieval_engine: A configured RetrievalLoom engine. The caller owns
            its lifecycle. Defaults to an in-memory engine LearnWeave owns.
        skill_gateway: Skill lifecycle gateway. Defaults to the AGSkillManager
            adapter, created on first use when skills are enabled. LearnWeave
            starts it on first use and closes it.
        skill_manager: A configured AGSkillManager `SkillManager` for the
            default adapter to use. The caller owns its lifecycle. Ignored when
            `skill_gateway` is supplied.
        model_provider: Model provider. Defaults to the chat-completions
            provider when ``config.model`` is set. Requires ``config.model``.
            LearnWeave closes it; a provider closes only clients it created.
        claim_entailment: A RetrievalLoom NLI component (`NLIABC`). When set,
            a model-reworded claim is used only if it and the detected claim
            entail each other with at least
            ``config.model.min_claim_entailment`` confidence. Requires
            ``config.model``. The caller owns and initializes it.
        clock: Returns the current aware time.
        access_policy: Decides whether a principal may perform an operation.
            Defaults to `AllowAllPolicy`, which production deployments reject.
        event_sink: Receives domain events.
        detectors: Pattern detectors; names must be unique.
    """

    repository: Repository | None = None
    retrieval_engine: RetrievalEngine | None = None
    skill_gateway: SkillGateway | None = None
    skill_manager: SkillManager | None = None
    model_provider: ModelProvider | None = None
    claim_entailment: NLIABC | None = None
    clock: Callable[[], datetime] = utc_now
    access_policy: AccessPolicy = field(default_factory=AllowAllPolicy)
    event_sink: EventSink | None = None
    detectors: Sequence[PatternDetector] = DEFAULT_DETECTORS


class LearnWeave:
    """Experience learning with evidence, governance and temporal validity.

    Use as an async context manager::

        async with LearnWeave(LearnWeaveConfig()) as learnweave:
            await learnweave.experiences.ingest(request)

    Args:
        config: Validated configuration. Defaults to in-memory storage.
        components: Optional replacements for created components.

    Raises:
        ConfigurationError: A model provider was supplied without ``config.model``,
            or a production deployment lacks durable storage or uses
            `AllowAllPolicy`.
    """

    def __init__(
        self, config: LearnWeaveConfig | None = None, *, components: Components | None = None
    ) -> None:
        self.config = config or LearnWeaveConfig()
        parts = components or Components()
        if self.config.deployment is Deployment.PRODUCTION:
            _require_production_ready(self.config, parts)
        self._repository = parts.repository or (
            SQLiteRepository(self.config.storage.path)
            if self.config.storage.path
            else InMemoryRepository()
        )
        caller = ExternalCaller(self.config.limits)
        self._store = Store(self._repository)
        runtime = Runtime(
            config=self.config,
            store=self._store,
            clock=parts.clock,
            caller=caller,
            access_policy=parts.access_policy,
            event_sink=parts.event_sink,
        )
        self._assistant = _assistant(self.config, parts, caller)
        ledger = KnowledgeLedger(runtime)
        assessor = Assessor(runtime)
        self._index = RetrievalLoomIndex(
            caller, self.config.retrieval.collection, parts.retrieval_engine
        )

        temporal = TemporalService(runtime, ledger, assessor)
        retention = RetentionService(
            runtime, ledger, temporal, PatternWriter(runtime, parts.detectors)
        )
        experiences = ExperienceService(runtime, self._assistant, retention)
        patterns = PatternService(runtime, experiences, self._assistant, parts.detectors)
        evaluation = EvaluationService(runtime, ledger, temporal)
        self._skills = SkillService(
            runtime,
            ledger,
            evaluation,
            self._assistant,
            gateway=parts.skill_gateway,
            manager=parts.skill_manager,
        )
        consumption = ConsumptionService(runtime, ledger, self._index)
        learning = LearningService(runtime, ledger, assessor, self._assistant)
        orchestration = OrchestrationService(
            runtime, ledger, patterns, learning, temporal, consumption, self._skills
        )
        ledger.subscribe(consumption.on_change)
        ledger.subscribe(self._skills.on_change)

        self.experiences = ExperienceNamespace(experiences)
        """Experiences, observations and outcomes."""
        self.evidence = EvidenceNamespace(EvidenceService(runtime, temporal.on_evidence))
        """Evidence recording and assessment."""
        self.patterns = PatternNamespace(patterns)
        """Pattern discovery and pattern lifecycle."""
        self.learning = LearningNamespace(learning, orchestration)
        """Synthesis and learning runs."""
        self.knowledge = KnowledgeNamespace(KnowledgeService(runtime, ledger), consumption)
        """Authoritative knowledge and governed retrieval."""
        self.governance = GovernanceNamespace(
            GovernanceService(runtime, ledger, assessor, self._assistant)
        )
        """Review, lifecycle, supersession and audit."""
        self.temporal = TemporalNamespace(temporal)
        """Freshness, review schedules and reassessment."""
        self.evaluation = EvaluationNamespace(evaluation)
        """Usage, effectiveness and learning health."""
        self.skills = SkillNamespace(self._skills)
        """Skill opportunities, proposals and AGSkillManager synchronization."""
        self._state = LifecycleState.NOT_STARTED
        self._close_requested = False
        self._lifecycle = asyncio.Lock()
        # Startup opens in list order; release runs in reverse. Closing follows
        # `_resources`: skills, model, retrieval, then storage last.
        self._startup = [
            _Resource("repository", self._repository.close),
            _Resource("retrieval", self._index.close),
        ]
        self._openers = [self._repository.initialize, self._index.start]
        self._resources = [_Resource("skills", self._skills.close, is_open=True)]
        if self._assistant is not None:
            self._resources.append(_Resource("model", self._assistant.close, is_open=True))
        self._resources += reversed(self._startup)

    @property
    def state(self) -> LifecycleState:
        """The current lifecycle state."""
        return self._state

    async def start(self) -> None:
        """Initialize storage and the retrieval engine.

        Safe to call concurrently and repeatedly: callers wait for one
        initialization and observe the same result. When initialization fails
        or is cancelled, everything it opened is released, without
        interruption, before the original error propagates; `start` may then
        be retried. If that release itself fails, the state is
        `LifecycleState.CLEANUP_PENDING` and the next `start` retries it first.

        Raises:
            ClosedError: `close` was called.
        """
        async with self._lifecycle:
            if self._close_requested:
                raise ClosedError("this LearnWeave instance is closed")
            if self._state is LifecycleState.STARTED:
                return
            self._state = LifecycleState.STARTING
            leftover = [resource for resource in reversed(self._startup) if resource.is_open]
            failures, interrupted = await _release(leftover)
            if failures or interrupted:
                self._state = LifecycleState.CLEANUP_PENDING
                _raise(failures, interrupted)
            try:
                for resource, opener in zip(self._startup, self._openers, strict=True):
                    # Marked first, so a partial or cancelled open is still released.
                    resource.is_open = True
                    await opener()
            except BaseException as error:
                opened = [resource for resource in reversed(self._startup) if resource.is_open]
                failures, interrupted = await _release(opened)
                self._state = (
                    LifecycleState.CLEANUP_PENDING if failures else LifecycleState.NOT_STARTED
                )
                _note(error, failures)
                if interrupted and not isinstance(error, asyncio.CancelledError):
                    raise asyncio.CancelledError from error
                raise
            self._state = LifecycleState.STARTED

    async def close(self) -> None:
        """Release every owned resource; safe to call more than once.

        Waits for an in-progress `start`, then rejects new operations with
        `ClosedError`. Operations already running are not cancelled; once
        storage is closed they fail with `ClosedError`, so finish or cancel
        your own tasks first.

        Every owned resource is attempted even when another fails, and
        cancellation never interrupts a release midway: it is re-raised once
        every release has been attempted. When a release fails the state is
        `LifecycleState.CLEANUP_PENDING`, the first failure is raised with the
        others as notes, and calling `close` again retries only the resources
        still open.
        """
        async with self._lifecycle:
            if self._state is LifecycleState.CLOSED:
                return
            self._close_requested = True
            self._state = LifecycleState.CLOSING
            self._store.seal()
            failures, interrupted = await _release(
                [resource for resource in self._resources if resource.is_open]
            )
            self._state = LifecycleState.CLEANUP_PENDING if failures else LifecycleState.CLOSED
            _raise(failures, interrupted)

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.close()


async def _release(resources: Sequence[_Resource]) -> tuple[list[BaseException], bool]:
    """Close each resource in order, shielded from cancellation.

    Returns the failures and whether the caller was cancelled meanwhile.
    Resources that closed are marked closed; failed ones stay open for a retry.
    """
    failures: list[BaseException] = []
    interrupted = False
    for resource in resources:
        task = asyncio.ensure_future(resource.close())
        while True:
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                if not task.done():
                    interrupted = True
                    continue
            except Exception:  # noqa: S110 - read from the task below
                pass
            break
        error = asyncio.CancelledError() if task.cancelled() else task.exception()
        if error is None:
            resource.is_open = False
        else:
            logger.warning(
                "closing a LearnWeave resource failed; close() will retry it",
                extra={"resource": resource.name, "error": type(error).__name__},
            )
            error.add_note(f"while closing the LearnWeave {resource.name} resource")
            failures.append(error)
    return failures, interrupted


def _note(error: BaseException, failures: Sequence[BaseException]) -> None:
    for failure in failures:
        error.add_note(f"cleanup also failed: {type(failure).__name__}; {failure.__notes__[-1]}")


def _raise(failures: list[BaseException], interrupted: bool) -> None:
    if interrupted:
        cancelled = asyncio.CancelledError()
        _note(cancelled, failures)
        raise cancelled
    if failures:
        first, *rest = failures
        _note(first, rest)
        raise first


def _require_production_ready(config: LearnWeaveConfig, parts: Components) -> None:
    problems: list[str] = []
    if isinstance(parts.access_policy, AllowAllPolicy):
        problems.append("an access policy that authorizes callers instead of AllowAllPolicy")
    if parts.repository is None:
        durable = config.storage.path is not None
    else:
        # Unknown durability fails closed: implementing Repository promises nothing.
        durable = parts.repository.durability is Durability.DURABLE
    if not durable:
        problems.append(
            "durable storage: set storage.path or supply a repository whose "
            "durability is Durability.DURABLE"
        )
    if problems:
        raise ConfigurationError("production deployments require " + " and ".join(problems))


def _assistant(
    config: LearnWeaveConfig, parts: Components, caller: ExternalCaller
) -> ModelAssistant | None:
    if config.model is None:
        if parts.model_provider is not None:
            raise ConfigurationError("a model provider requires config.model")
        if parts.claim_entailment is not None:
            raise ConfigurationError("a claim entailment component requires config.model")
        return None
    from learnweave.integrations.assistant import ModelAssistant
    from learnweave.integrations.llm import ChatCompletionsProvider

    return ModelAssistant(
        parts.model_provider or ChatCompletionsProvider(config.model),
        config.model,
        caller,
        parts.clock,
        entailment=parts.claim_entailment,
    )
