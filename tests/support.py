"""Shared builders and fakes for LearnWeave tests."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, override

from learnweave import LearnWeave, Scope
from learnweave.core import Provenance, SourceKind
from learnweave.errors import ModelIntegrationError
from learnweave.evidence import EvidenceInput, EvidenceType, RecordEvidenceRequest, Statistic
from learnweave.experiences import (
    ExperienceInput,
    ExperienceType,
    IngestExperiencesRequest,
    OutcomeInput,
    OutcomeStatus,
    VerificationStatus,
)
from learnweave.governance import ReviewDecision, ReviewKnowledgeRequest, ReviewQueueRequest
from learnweave.integrations.llm import ModelProvider, ModelRequest, ModelResponse
from learnweave.knowledge import GetKnowledgeRequest, KnowledgeType
from learnweave.orchestration import RunLearningRequest
from learnweave.repositories import InMemoryRepository
from learnweave.skills import SkillGateway, SkillState

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from learnweave.knowledge import KnowledgeArtifact
    from learnweave.repositories.base import Operation
    from learnweave.skills import SkillPromotionProposal

START = datetime(2026, 1, 5, 8, 0, tzinfo=UTC)
SCOPE = Scope(tenant_id="acme", namespace="ops")
OTHER_SCOPE = Scope(tenant_id="globex", namespace="ops")
GOOD_STEPS = (
    "wait for 2 seconds",
    "retry the request with exponential backoff",
    "verify the health endpoint",
)
BAD_STEPS = ("restart the client", "retry immediately")
RECOVERY_CONTEXT = {"error_code": 503, "service": "payments-api"}


class RacingRepository(InMemoryRepository):
    """Lets a competitor commit first, just before the next commit writing ``kind``."""

    def __init__(self) -> None:
        super().__init__()
        self.race: tuple[str, Callable[[], Awaitable[object]]] | None = None

    @override
    async def commit(self, operations: Sequence[Operation]) -> None:
        if self.race is not None and any(op.kind == self.race[0] for op in operations):
            competitor, self.race = self.race[1], None
            await competitor()
        await super().commit(operations)


class Clock:
    """Controllable aware clock."""

    def __init__(self, now: datetime = START + timedelta(days=2)) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> datetime:
        self.now += timedelta(**delta)
        return self.now


def provenance(source: str = "agent-1", kind: SourceKind = SourceKind.AGENT) -> Provenance:
    return Provenance(source_id=source, source_kind=kind)


def recovery(
    index: int,
    *,
    steps: tuple[str, ...] = GOOD_STEPS,
    ok: bool = True,
    at: datetime | None = None,
    context: dict[str, Any] | None = None,
    sources: int = 3,
) -> ExperienceInput:
    """One HTTP 503 recovery attempt."""
    return ExperienceInput(
        type=ExperienceType.RECOVERY,
        categories=frozenset({"recovery"}),
        description=f"Recovered from HTTP 503 on the payments API (run {index})",
        occurred_at=at or START + timedelta(hours=index),
        context=RECOVERY_CONTEXT if context is None else context,
        provenance=provenance(f"agent-{index % sources}"),
        external_id=f"run-{index}",
        steps=steps,
        outcome=OutcomeInput(
            status=OutcomeStatus.SUCCESS if ok else OutcomeStatus.FAILURE,
            evaluator="http-monitor",
            provenance=provenance("http-monitor", SourceKind.TOOL),
        ),
    )


def recovery_batch(good: int = 14, bad: int = 8) -> tuple[ExperienceInput, ...]:
    """A reliable procedure, one failure of it, and an unreliable alternative."""
    items = [recovery(i, ok=i != 3) for i in range(good)]
    items += [recovery(100 + i, steps=BAD_STEPS, ok=i == 0) for i in range(bad)]
    return tuple(items)


def verified_evidence(
    artifact_id: str, at: datetime, *, size: int = 40, scope: Scope = SCOPE
) -> RecordEvidenceRequest:
    """Independent, verified, reproducible confirmation of a procedure."""
    return RecordEvidenceRequest(
        scope=scope,
        evidence=(
            EvidenceInput(
                type=EvidenceType.EXPERIMENT,
                subject_ids=(artifact_id,),
                summary=f"Chaos test: {size} injected 503s recovered with the procedure",
                provenance=provenance("chaos-suite", SourceKind.AUTOMATION),
                source_credibility=0.9,
                verification=VerificationStatus.VERIFIED,
                observed_at=at,
                reproducible=True,
                statistic=Statistic(sample_size=size, successes=size - 1),
            ),
        ),
    )


async def learn(lw: LearnWeave, scope: Scope = SCOPE) -> None:
    """Ingest the recovery batch and run incremental learning."""
    await lw.experiences.ingest(IngestExperiencesRequest(scope=scope, experiences=recovery_batch()))
    await lw.learning.run(RunLearningRequest(scope=scope))


async def pending_procedure(lw: LearnWeave, scope: Scope = SCOPE) -> KnowledgeArtifact:
    """Learn and return the procedure awaiting review."""
    await learn(lw, scope)
    queue = await lw.governance.review_queue(ReviewQueueRequest(scope=scope))
    return next(a for a in queue if a.knowledge_type is KnowledgeType.PROCEDURAL)


async def approve(lw: LearnWeave, artifact: KnowledgeArtifact) -> KnowledgeArtifact:
    """Approve and activate knowledge awaiting review."""
    return await lw.governance.review(
        ReviewKnowledgeRequest(
            scope=artifact.scope,
            artifact_id=artifact.id,
            expected_version=artifact.version,
            decision=ReviewDecision.APPROVE,
            principal="sre-lead",
            reason="matches the runbook",
        )
    )


async def current(lw: LearnWeave, artifact_id: str, scope: Scope = SCOPE) -> KnowledgeArtifact:
    return await lw.knowledge.get(GetKnowledgeRequest(scope=scope, artifact_id=artifact_id))


async def active_procedure(
    lw: LearnWeave, clock: Clock, *, evidence: bool = True
) -> KnowledgeArtifact:
    """Learn, approve and optionally strengthen the 503 recovery procedure."""
    active = await approve(lw, await pending_procedure(lw))
    if evidence:
        await lw.evidence.record(verified_evidence(active.id, clock()))
        active = await current(lw, active.id)
    return active


@dataclass
class FakeGateway(SkillGateway):
    """In-memory skill manager with failure injection."""

    skills: dict[str, dict[str, Any]] = field(default_factory=dict)
    failures: dict[str, list[Exception]] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)
    started: bool = False
    closed: bool = False
    ignored_removals: int = 0
    """Removals that report success without removing anything."""

    def fail(self, operation: str, *errors: Exception) -> None:
        self.failures.setdefault(operation, []).extend(errors)

    def _check(self, operation: str) -> None:
        self.calls.append(operation)
        pending = self.failures.get(operation)
        if pending:
            raise pending.pop(0)

    def _state(self, skill_id: str) -> SkillState:
        skill = self.skills[skill_id]
        return SkillState(
            skill_id=skill_id,
            version=skill["version"],
            lifecycle=skill["lifecycle"],
            publication=f"memory://{skill_id}",
            validation="valid",
        )

    @override
    async def start(self) -> None:
        self.started = True

    @override
    async def close(self) -> None:
        self.closed = True

    @override
    async def find(self, proposal_id: str) -> SkillState | None:
        self._check("find")
        for skill_id, skill in self.skills.items():
            if skill["proposal"] == proposal_id:
                return self._state(skill_id)
        return None

    @override
    async def register(self, proposal: SkillPromotionProposal) -> SkillState:
        self._check("register")
        skill_id = f"sk_{len(self.skills) + 1}"
        self.skills[skill_id] = {
            "proposal": proposal.id,
            "version": f"{proposal.artifact_version}.0.0",
            "lifecycle": "PENDING_APPROVAL",
            "name": proposal.name,
        }
        return self._state(skill_id)

    @override
    async def approve(
        self, skill_id: str, *, reviewer: str, reason: str, idempotency_key: str
    ) -> SkillState:
        self._check("approve")
        self.skills[skill_id]["lifecycle"] = "ACTIVE"
        return self._state(skill_id)

    @override
    async def reject(
        self, skill_id: str, *, reviewer: str, reason: str, idempotency_key: str
    ) -> SkillState:
        self._check("reject")
        self.skills[skill_id]["lifecycle"] = "REJECTED"
        return self._state(skill_id)

    @override
    async def remove(self, skill_id: str) -> None:
        self._check("remove")
        if self.ignored_removals:
            self.ignored_removals -= 1
            return
        self.skills.pop(skill_id, None)


@dataclass
class ScriptedProvider(ModelProvider):
    """Model provider returning scripted objects per task, or raising."""

    responses: dict[str, list[dict[str, Any] | Exception]] = field(default_factory=dict)
    requests: list[ModelRequest] = field(default_factory=list)
    model: str = "test-model"
    closed: bool = False

    def script(self, task: str, *outputs: dict[str, Any] | Exception) -> None:
        self.responses.setdefault(task, []).extend(outputs)

    @override
    async def close(self) -> None:
        self.closed = True

    @override
    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        queue = self.responses.get(request.task)
        if not queue:
            raise ModelIntegrationError("model", "no scripted response", retryable=False)
        output = queue.pop(0)
        if isinstance(output, Exception):
            raise output
        return ModelResponse(model=self.model, data=output)
