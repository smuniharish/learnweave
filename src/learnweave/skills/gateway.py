"""Extension boundary between LearnWeave and the skill lifecycle owner."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from learnweave.core.models import FrozenModel

if TYPE_CHECKING:
    from learnweave.skills.models import SkillPromotionProposal


class SkillState(FrozenModel):
    """What the skill manager confirmed about one skill.

    Attributes:
        skill_id: Skill identifier assigned by the skill manager.
        version: Skill version.
        lifecycle: Lifecycle state, for example ``PENDING_APPROVAL`` or ``ACTIVE``.
        publication: Reference to the stored skill.
        validation: Validation result.
    """

    skill_id: str
    version: str
    lifecycle: str
    publication: str | None = None
    validation: str | None = None


class SkillGateway(ABC):
    """Port to the component that owns skills; AGSkillManager by default.

    Implementations must be safe to call again after a failure: LearnWeave
    looks a proposal up with `find` before registering it again.
    """

    async def start(self) -> None:  # noqa: B027 - optional hook
        """Open resources."""

    async def close(self) -> None:  # noqa: B027 - optional hook
        """Release resources."""

    @abstractmethod
    async def find(self, proposal_id: str) -> SkillState | None:
        """Return the skill registered for a proposal, if any."""

    @abstractmethod
    async def register(self, proposal: SkillPromotionProposal) -> SkillState:
        """Generate, validate and register a skill awaiting approval."""

    @abstractmethod
    async def approve(
        self, skill_id: str, *, reviewer: str, reason: str, idempotency_key: str
    ) -> SkillState:
        """Approve and publish a registered skill."""

    @abstractmethod
    async def reject(
        self, skill_id: str, *, reviewer: str, reason: str, idempotency_key: str
    ) -> SkillState:
        """Reject a skill awaiting approval."""

    @abstractmethod
    async def remove(self, skill_id: str) -> None:
        """Remove a skill; removing a missing skill succeeds."""
