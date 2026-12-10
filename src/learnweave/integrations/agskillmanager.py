"""AGSkillManager adapter: the official implementation of `SkillGateway`.

This module imports AGSkillManager and is itself only imported when skill
management is enabled. LearnWeave never reaches into AGSkillManager internals;
it uses the public ``skill_manager`` package surface only.
"""

from __future__ import annotations

import shutil
import tempfile
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING, override

from skill_manager import (
    ApproveSkillRequest,
    FilesystemSkillSource,
    FilesystemSkillSourceConfig,
    GenerateSkillRequest,
    RejectSkillRequest,
    RemoveSkillRequest,
    Skill,
    SkillApprovalError,
    SkillCapability,
    SkillConflictError,
    SkillCreationDisabledError,
    SkillGenerationError,
    SkillGenerationRequest,
    SkillGenerator,
    SkillLifecycleError,
    SkillManager,
    SkillManagerConfig,
    SkillManagerSetup,
    SkillMetadata,
    SkillNotFoundError,
    SkillOrigin,
    SkillProvenance,
    SkillQuery,
    SkillRejectionError,
    SkillValidationError,
)

from learnweave.errors import OptionalDependencyError, SkillIntegrationError
from learnweave.skills.gateway import SkillGateway, SkillState
from learnweave.skills.models import MAX_SKILL_INSTRUCTIONS

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from learnweave.core.resilience import ExternalCaller
    from learnweave.skills.models import SkillPromotionProposal

COMPONENT = "agskillmanager"
PROPOSAL_KEY = "learnweave_proposal_id"
SUPPORTED_MAJOR = 3
_PERMANENT = (
    SkillApprovalError,
    SkillConflictError,
    SkillCreationDisabledError,
    SkillGenerationError,
    SkillLifecycleError,
    SkillNotFoundError,
    SkillRejectionError,
    SkillValidationError,
)


def require_supported_version() -> None:
    """Raise `OptionalDependencyError` unless a supported AGSkillManager is installed."""
    try:
        installed = metadata.version("agskillmanager")
    except metadata.PackageNotFoundError:
        installed = "unknown"
    major = installed.partition(".")[0]
    if not major.isdigit() or int(major) != SUPPORTED_MAJOR:
        raise OptionalDependencyError(
            f"AGSkillManager {installed} is not supported; LearnWeave requires "
            f"agskillmanager>={SUPPORTED_MAJOR}.0.0,<{SUPPORTED_MAJOR + 1} "
            "(install 'learnweave[skills]')"
        )


def skill_content(proposal: SkillPromotionProposal) -> Skill:
    """Return the AGSkillManager skill content for a proposal.

    Every precondition, step, postcondition and safety constraint is kept.

    Raises:
        SkillIntegrationError: The content does not fit a skill; it is never
            truncated, and the failure is permanent.
    """
    instructions = [
        *(f"Precondition: {item}" for item in proposal.preconditions),
        *proposal.steps,
        *(f"Postcondition: {item}" for item in proposal.postconditions),
        *(f"Constraint: {item}" for item in proposal.safety_constraints),
    ]
    applies = "; ".join(condition.describe() for condition in proposal.conditions)
    if applies:
        instructions.insert(0, f"Applies only when: {applies}")
    if len(instructions) > MAX_SKILL_INSTRUCTIONS:
        raise SkillIntegrationError(
            COMPONENT,
            f"skill needs {len(instructions)} instructions, more than {MAX_SKILL_INSTRUCTIONS}",
            retryable=False,
        )
    return Skill(
        metadata=SkillMetadata(
            name=proposal.name,
            version=f"{proposal.artifact_version}.0.0",
            description=proposal.description,
            tags=("learnweave", proposal.risk.value),
        ),
        instructions=tuple(instructions),
        capabilities=tuple(SkillCapability(name=name) for name in proposal.required_capabilities),
        provenance=SkillProvenance(
            origin=SkillOrigin.SYSTEM,
            source="learnweave",
            generation_context={
                PROPOSAL_KEY: proposal.id,
                "learnweave_artifact": f"{proposal.artifact_id}@v{proposal.artifact_version}",
            },
        ),
    )


class _ProposalGenerator(SkillGenerator):
    """Deterministic generator that renders one approved LearnWeave proposal."""

    def __init__(self, proposal: SkillPromotionProposal) -> None:
        self._proposal = proposal

    @property
    def name(self) -> str:
        return "learnweave"

    async def generate(self, request: SkillGenerationRequest) -> Skill:  # noqa: ARG002 - content is fixed
        return skill_content(self._proposal)


async def _registered(manager: SkillManager, proposal_id: str) -> Skill | None:
    for skill in await manager.list_skills(SkillQuery()):
        if skill.provenance.generation_context.get(PROPOSAL_KEY) == proposal_id:
            return skill
    return None


def _state(skill: Skill) -> SkillState:
    return SkillState(
        skill_id=skill.skill_id,
        version=skill.metadata.version,
        lifecycle=skill.lifecycle.state.value,
        publication=f"agskillmanager://skills/{skill.skill_id}?revision={skill.revision}",
        validation="valid",
    )


class AGSkillManagerGateway(SkillGateway):
    """`SkillGateway` backed by AGSkillManager.

    Args:
        caller: Bounded, retrying external-call runner.
        manager: A configured AGSkillManager. When omitted, LearnWeave creates
            and owns one that stores skills in ``directory``.
        directory: Skill storage directory for an owned manager; ``None``
            uses a private temporary directory removed on close.

    Raises:
        OptionalDependencyError: The installed AGSkillManager version is not
            supported.
    """

    def __init__(
        self,
        caller: ExternalCaller,
        manager: SkillManager | None = None,
        directory: Path | None = None,
    ) -> None:
        require_supported_version()
        self._caller = caller
        self._manager = manager
        self._owned = manager is None
        self._directory = directory
        self._temporary: Path | None = None

    def _require(self) -> SkillManager:
        if self._manager is None:
            raise SkillIntegrationError(COMPONENT, "skill manager is not started", retryable=False)
        return self._manager

    @override
    async def start(self) -> None:
        if not self._owned or self._manager is not None:
            return
        root = self._directory
        if root is None:
            root = self._temporary = Path(tempfile.mkdtemp(prefix="learnweave-skills-"))
        root.mkdir(parents=True, exist_ok=True)
        setup = SkillManagerSetup(
            config=SkillManagerConfig(allow_agent_skill_creation=True, require_human_approval=True),
            sources=(FilesystemSkillSource(FilesystemSkillSourceConfig(root=root)),),
        )
        manager = SkillManager(setup)
        await self._call("open", manager.__aenter__)
        self._manager = manager

    @override
    async def close(self) -> None:
        manager = self._manager
        if self._owned and manager is not None:
            await self._call("close", manager.aclose)
        self._manager = None
        if self._temporary is not None:
            shutil.rmtree(self._temporary, ignore_errors=True)
            self._temporary = None

    @override
    async def find(self, proposal_id: str) -> SkillState | None:
        manager = self._require()
        skill = await self._call("list", lambda: _registered(manager, proposal_id))
        return None if skill is None else _state(skill)

    @override
    async def register(self, proposal: SkillPromotionProposal) -> SkillState:
        manager = self._require()
        request = _build(
            "generate",
            lambda: GenerateSkillRequest(
                generator=_ProposalGenerator(proposal), input={"proposal_id": proposal.id}
            ),
        )
        attempts = 0

        async def generate() -> Skill:
            # A timed-out attempt may still have created the skill, so a retry
            # looks it up first instead of generating a duplicate.
            nonlocal attempts
            attempts += 1
            if attempts > 1 and (existing := await _registered(manager, proposal.id)):
                return existing
            return await manager.generate_skill(request)

        return _state(await self._call("generate", generate))

    @override
    async def approve(
        self, skill_id: str, *, reviewer: str, reason: str, idempotency_key: str
    ) -> SkillState:
        manager = self._require()
        request = _build(
            "approve",
            lambda: ApproveSkillRequest(
                skill_id=skill_id,
                reviewer=reviewer,
                reason=reason,
                idempotency_key=idempotency_key,
            ),
        )
        return _state(await self._call("approve", lambda: manager.approve_skill(request)))

    @override
    async def reject(
        self, skill_id: str, *, reviewer: str, reason: str, idempotency_key: str
    ) -> SkillState:
        manager = self._require()
        request = _build(
            "reject",
            lambda: RejectSkillRequest(
                skill_id=skill_id,
                reviewer=reviewer,
                feedback=reason,
                idempotency_key=idempotency_key,
            ),
        )
        return _state(await self._call("reject", lambda: manager.reject_skill(request)))

    @override
    async def remove(self, skill_id: str) -> None:
        manager = self._require()
        request = _build("remove", lambda: RemoveSkillRequest(skill_id=skill_id))

        async def attempt() -> None:
            try:
                await manager.remove_skill(request)
            except SkillNotFoundError:
                return

        await self._call("remove", attempt)

    async def _call[T](self, operation: str, factory: Callable[[], Awaitable[T]]) -> T:
        async def attempt() -> T:
            try:
                return await factory()
            except _PERMANENT as error:
                raise SkillIntegrationError(
                    COMPONENT, f"{operation} failed ({type(error).__name__})", retryable=False
                ) from None

        return await self._caller.call(COMPONENT, attempt, error_type=SkillIntegrationError)


def _build[T](operation: str, factory: Callable[[], T]) -> T:
    """Build an AGSkillManager request; invalid input is a permanent, sanitized failure."""
    try:
        return factory()
    except ValueError as error:
        raise SkillIntegrationError(
            COMPONENT, f"{operation} failed ({type(error).__name__})", retryable=False
        ) from None


__all__ = [
    "AGSkillManagerGateway",
]
