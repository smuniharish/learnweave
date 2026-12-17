"""Deletion impact: keep patterns and knowledge consistent when experiences are deleted."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from learnweave.temporal.service import ReassessmentTrigger

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable

    from learnweave.core.models import Scope
    from learnweave.core.runtime import Runtime
    from learnweave.experiences.service import Population
    from learnweave.intelligence.service import PatternWriter
    from learnweave.knowledge.ledger import KnowledgeLedger
    from learnweave.learning.service import LearningService
    from learnweave.repositories.base import Operation
    from learnweave.temporal.service import TemporalService

RETENTION_ACTOR = "learnweave-retention"


@dataclass(frozen=True, slots=True)
class DeletionPlan:
    """Pattern changes to commit with a deletion, and the knowledge to reassess after it.

    Attributes:
        operations: Pattern versions, retirements and audits, committed atomically
            with the deletion itself.
        patterns: Patterns that referenced a deleted experience, by experience.
        versions: Version of each of those patterns before the deletion, as
            ``id@vN``, by experience.
        revised: Patterns recomputed from the surviving experiences.
        retired: Patterns the surviving experiences no longer support.
        pending: Patterns left pending reassessment because the surviving
            history could not be loaded completely.
        artifacts: Knowledge derived from the deleted experiences or affected patterns.
    """

    operations: list[Operation] = field(default_factory=list)
    patterns: dict[str, tuple[str, ...]] = field(default_factory=dict)
    versions: dict[str, tuple[str, ...]] = field(default_factory=dict)
    revised: tuple[str, ...] = ()
    retired: tuple[str, ...] = ()
    pending: tuple[str, ...] = ()
    artifacts: tuple[str, ...] = ()


class RetentionService:
    """Plans the pattern consequences of a deletion and reassesses affected knowledge."""

    def __init__(
        self,
        runtime: Runtime,
        ledger: KnowledgeLedger,
        temporal: TemporalService,
        writer: PatternWriter,
        learning: LearningService,
    ) -> None:
        self._runtime = runtime
        self._ledger = ledger
        self._temporal = temporal
        self._writer = writer
        self._learning = learning

    async def plan(
        self,
        scope: Scope,
        deleted: frozenset[str],
        survivors: Callable[[], Awaitable[Population]],
        *,
        retry: Iterable[str] = (),
        actor: str,
        reason: str,
    ) -> DeletionPlan:
        """Return the pattern operations and knowledge affected by deleting ``deleted``.

        ``survivors`` loads the experiences that remain after the deletion; it
        is called only when a pattern is affected, and deleted experiences
        never contribute to recomputed support. ``retry`` adds patterns an
        earlier deletion left pending reassessment.

        Patterns are recomputed only from the complete surviving history.
        When it exceeds ``max_reassessment_records``, judging them on part of
        it could wrongly retire or revise them, so they are left pending
        reassessment instead and reported in `DeletionPlan.pending`.
        """
        by_experience: dict[str, tuple[str, ...]] = {}
        versions: dict[str, tuple[str, ...]] = {}
        artifacts: set[str] = set()
        linked: set[str] = set()
        dependents = await self._writer.dependents(scope, deleted)
        for experience_id in sorted(deleted):
            patterns = dependents[experience_id]
            by_experience[experience_id] = tuple(pattern.id for pattern in patterns)
            versions[experience_id] = tuple(pattern.version_id for pattern in patterns)
            linked.update(pattern.id for pattern in patterns)
            artifacts.update(
                artifact.id
                for artifact in await self._ledger.find(
                    scope, field="experience", value=experience_id
                )
            )
        for pattern_id in sorted(linked):
            artifacts.update(
                artifact.id
                for artifact in await self._ledger.find(scope, field="pattern", value=pattern_id)
            )
        affected = linked | set(retry)
        if not affected:
            return DeletionPlan(
                patterns=by_experience, versions=versions, artifacts=tuple(sorted(artifacts))
            )
        population = await survivors()
        if not population.complete:
            bound = self._runtime.config.limits.max_reassessment_records
            operations, pending = await self._writer.suspend(
                scope,
                affected,
                actor=actor,
                reason=(
                    f"supporting experiences were deleted ({reason}); more than {bound} "
                    "experiences survive, so reassessment from the complete history is pending"
                ),
            )
            return DeletionPlan(
                operations=operations,
                patterns=by_experience,
                versions=versions,
                pending=pending,
                artifacts=tuple(sorted(artifacts)),
            )
        operations, revised, retired = await self._writer.reevaluate(
            scope, affected, population.views, actor=actor, reason=reason
        )
        return DeletionPlan(
            operations=operations,
            patterns=by_experience,
            versions=versions,
            revised=revised,
            retired=retired,
            artifacts=tuple(sorted(artifacts)),
        )

    async def reassess(self, scope: Scope, artifact_ids: Iterable[str], reason: str) -> None:
        """Rebuild or withdraw affected knowledge; evidence from deleted experiences no longer counts.

        Knowledge whose source pattern was revised from the surviving
        experiences gets a new version with the revised claim and evidence,
        so a reviewer can act on it straight away. The rest is reassessed
        and returned to review.
        """
        requested = set(artifact_ids)
        rebuilt = await self._learning.resynthesize(scope, requested, RETENTION_ACTOR)
        artifacts = [
            await self._ledger.require(scope, artifact_id)
            for artifact_id in sorted(requested - rebuilt)
        ]
        await self._temporal.run(
            artifacts,
            ReassessmentTrigger.POLICY,
            f"source experiences were deleted: {reason}",
            actor=RETENTION_ACTOR,
            require_review=True,
        )
