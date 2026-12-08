"""The `LearnWeave` facade: one object that wires and owns every domain."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field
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
from learnweave.repositories.base import Store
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
    from skill_manager import SkillManager

    from learnweave.core.runtime import AccessPolicy, EventSink
    from learnweave.integrations.assistant import ModelAssistant
    from learnweave.integrations.llm import ModelProvider
    from learnweave.intelligence.detectors import PatternDetector
    from learnweave.repositories.base import Repository
    from learnweave.skills.gateway import SkillGateway


@dataclass(frozen=True, slots=True, kw_only=True)
class Components:
    """Optional replacements for the components LearnWeave would create.

    Attributes:
        repository: Authoritative storage. Defaults to SQLite at
            ``config.storage.path``, or memory when no path is configured.
            LearnWeave initializes and closes it.
        retrieval_engine: A configured RetrievalLoom engine. The caller owns
            its lifecycle. Defaults to an in-memory engine LearnWeave owns.
        skill_gateway: Skill lifecycle gateway. Defaults to the AGSkillManager
            adapter, created on first use when skills are enabled.
        skill_manager: A configured AGSkillManager `SkillManager` for the
            default adapter to use. The caller owns its lifecycle. Ignored when
            `skill_gateway` is supplied.
        model_provider: Model provider. Defaults to the chat-completions
            provider when ``config.model`` is set. Requires ``config.model``.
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
        runtime = Runtime(
            config=self.config,
            store=Store(self._repository),
            clock=parts.clock,
            caller=caller,
            access_policy=parts.access_policy,
            event_sink=parts.event_sink,
        )
        self._assistant = _assistant(self.config, parts.model_provider, caller, parts.clock)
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
        self._state = "new"
        self._lifecycle = asyncio.Lock()

    async def start(self) -> None:
        """Initialize storage and the retrieval engine.

        Safe to call concurrently and repeatedly: callers wait for one
        initialization and observe the same result. When initialization fails,
        everything opened so far is released and `start` may be retried.

        Raises:
            ClosedError: The instance was closed.
        """
        async with self._lifecycle:
            if self._state == "closed":
                raise ClosedError("this LearnWeave instance is closed")
            if self._state == "started":
                return
            try:
                await self._repository.initialize()
                await self._index.start()
            except BaseException:
                with contextlib.suppress(Exception):
                    await self._repository.close()
                raise
            self._state = "started"

    async def close(self) -> None:
        """Release every owned resource; safe to call more than once.

        Waits for an in-progress `start`. Operations still running are not
        cancelled; once storage is closed they fail with `ClosedError`, so
        finish or cancel your own tasks before closing.
        """
        async with self._lifecycle:
            if self._state == "closed":
                return
            started = self._state == "started"
            self._state = "closed"
            steps: list[Callable[[], Awaitable[None]]] = [self._skills.close]
            if started:
                steps.append(self._index.close)
            if self._assistant is not None:
                steps.append(self._assistant.close)
            if started:
                steps.append(self._repository.close)
            failure: BaseException | None = None
            for step in steps:
                try:
                    await step()
                except BaseException as error:
                    failure = failure or error
            if failure is not None:
                raise failure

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


def _require_production_ready(config: LearnWeaveConfig, parts: Components) -> None:
    problems: list[str] = []
    if isinstance(parts.access_policy, AllowAllPolicy):
        problems.append("an access policy that authorizes callers instead of AllowAllPolicy")
    if (parts.repository is None and config.storage.path is None) or isinstance(
        parts.repository, InMemoryRepository
    ):
        problems.append("durable storage: set storage.path or supply a durable repository")
    if problems:
        raise ConfigurationError("production deployments require " + " and ".join(problems))


def _assistant(
    config: LearnWeaveConfig,
    provider: ModelProvider | None,
    caller: ExternalCaller,
    clock: Callable[[], datetime],
) -> ModelAssistant | None:
    if config.model is None:
        if provider is not None:
            raise ConfigurationError("a model provider requires config.model")
        return None
    from learnweave.integrations.assistant import ModelAssistant
    from learnweave.integrations.llm import ChatCompletionsProvider

    return ModelAssistant(
        provider or ChatCompletionsProvider(config.model), config.model, caller, clock
    )
