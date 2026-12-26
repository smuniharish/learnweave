"""Versioned, governed writes of knowledge artifacts."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from learnweave.core.models import stable_id
from learnweave.errors import ConflictError, InvalidTransitionError, NotFoundError
from learnweave.evidence.models import PendingEvidenceReview
from learnweave.experiences.models import DeletedExperience, Experience
from learnweave.intelligence.models import Pattern, PatternStatus
from learnweave.knowledge.models import KnowledgeArtifact, KnowledgeVersion
from learnweave.knowledge.types import ALLOWED_TRANSITIONS
from learnweave.repositories.base import Operation, Store

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence
    from datetime import datetime

    from learnweave.core.models import Scope
    from learnweave.core.runtime import Runtime

    type ChangeListener = Callable[[KnowledgeArtifact | None, KnowledgeArtifact], Awaitable[None]]

logger = logging.getLogger("learnweave")


class KnowledgeLedger:
    """The only writer of knowledge artifacts.

    Every write validates the lifecycle transition, increments the version,
    stores an immutable `KnowledgeVersion` and an audit event in the same
    transaction, and then notifies listeners such as the retrieval index.
    Listener failures never undo the committed change.
    """

    def __init__(self, runtime: Runtime) -> None:
        self._runtime = runtime
        self._listeners: list[ChangeListener] = []

    def subscribe(self, listener: ChangeListener) -> None:
        """Call ``listener(previous, current)`` after every committed change."""
        self._listeners.append(listener)

    async def get(self, scope: Scope, artifact_id: str) -> KnowledgeArtifact | None:
        """Return the current version or ``None``."""
        return await self._runtime.store.get(KnowledgeArtifact, scope, artifact_id)

    async def require(self, scope: Scope, artifact_id: str) -> KnowledgeArtifact:
        """Return the current version or raise `NotFoundError`."""
        artifact = await self.get(scope, artifact_id)
        if artifact is None:
            raise NotFoundError("knowledge artifact not found")
        return artifact

    async def version(
        self, scope: Scope, artifact_id: str, version: int
    ) -> KnowledgeArtifact | None:
        """Return one historical version or ``None``."""
        snapshot = await self._runtime.store.get(
            KnowledgeVersion, scope, f"{artifact_id}@v{version}"
        )
        return None if snapshot is None else snapshot.artifact

    async def history(self, scope: Scope, artifact_id: str) -> list[KnowledgeArtifact]:
        """Return every version, oldest first."""
        snapshots = await self._runtime.store.find(
            KnowledgeVersion, scope, field="artifact", value=artifact_id
        )
        return sorted(
            (snapshot.artifact for snapshot in snapshots), key=lambda artifact: artifact.version
        )

    async def find(
        self,
        scope: Scope,
        *,
        field: str | None = None,
        value: str | None = None,
        limit: int | None = None,
    ) -> list[KnowledgeArtifact]:
        """Return current artifacts, optionally by index value."""
        return await self._runtime.store.find(
            KnowledgeArtifact, scope, field=field, value=value, limit=limit
        )

    async def source_blocker(self, artifact: KnowledgeArtifact) -> str | None:
        """Return why the authoritative sources no longer support using this version."""
        scope, store = artifact.scope, self._runtime.store
        if await store.find(
            DeletedExperience, scope, field="unresolved_artifact", value=artifact.id, limit=1
        ):
            return "source deletion reassessment is pending"
        pattern_ids = tuple(ref.split("@", 1)[0] for ref in artifact.source_pattern_ids)
        for subject in dict.fromkeys((artifact.id, *pattern_ids, *artifact.evidence_ids)):
            if await store.find(
                PendingEvidenceReview, scope, field="subject", value=subject, limit=1
            ):
                return "new evidence reassessment is pending"
        for ref in artifact.source_pattern_ids:
            pattern = await store.get(Pattern, scope, ref.split("@", 1)[0])
            if (
                pattern is None
                or pattern.version_id != ref
                or pattern.status is not PatternStatus.ELIGIBLE_FOR_SYNTHESIS
            ):
                return "source pattern no longer supports this version; relearn and reassess"
        if (
            not artifact.source_pattern_ids
            and artifact.source_experience_ids
            and await store.find_any(
                Experience, scope, field="corrects", values=artifact.source_experience_ids
            )
        ):
            return "a source experience was corrected; reassess with its replacement"
        return None

    async def write(
        self,
        artifact: KnowledgeArtifact,
        previous: KnowledgeArtifact | None,
        *,
        action: str,
        actor: str,
        reason: str | None = None,
        extra: Sequence[Operation] = (),
    ) -> KnowledgeArtifact:
        """Store ``artifact`` as the next version after ``previous``.

        ``artifact.version`` is assigned here. ``previous`` must be the version
        the change was computed from.

        Raises:
            InvalidTransitionError: The status change is not permitted.
            ConflictError: Another writer changed the artifact first.
        """
        (stored,) = await self.commit(
            [Chain(previous, (Transition(artifact, action, reason),))], actor=actor, extra=extra
        )
        return stored[-1]

    async def commit(
        self,
        chains: Sequence[Chain],
        *,
        actor: str,
        extra: Sequence[Operation] = (),
    ) -> list[list[KnowledgeArtifact]]:
        """Store every transition of every chain in one atomic transaction.

        Each chain starts from the version it was computed from and moves one
        artifact through consecutive versions, so a multi-step change such as
        proposal, assessment and routing is never left half done, and changes
        to several artifacts, such as a supersession, commit together. Every
        version is stamped with the trusted recording time, which never moves
        backwards for an artifact, and gets exactly one audit event whose id
        is derived from the version, so a retried commit cannot duplicate it.

        Returns:
            The stored versions of each chain, in order.

        Raises:
            InvalidTransitionError: A status change is not permitted.
            ConflictError: Another writer changed an artifact first.
        """
        now = self._runtime.clock()
        operations: list[Operation] = []
        results: list[list[KnowledgeArtifact]] = []
        for chain in chains:
            previous = chain.previous
            expected = 0 if previous is None else previous.version
            stored: list[KnowledgeArtifact] = []
            for transition in chain.transitions:
                artifact = self._next(transition.artifact, previous, actor=actor, now=now)
                operations.extend(
                    [
                        Store.put(artifact, expected_revision=expected),
                        Store.insert(
                            KnowledgeVersion(
                                id=artifact.version_id,
                                scope=artifact.scope,
                                artifact=artifact,
                                recorded_at=artifact.temporal.recorded_at,
                            )
                        ),
                        self._runtime.audit(
                            artifact.scope,
                            subject_kind=KnowledgeArtifact.KIND,
                            subject_id=artifact.id,
                            action=transition.action,
                            actor=actor,
                            reason=transition.reason,
                            details={
                                "version": artifact.version,
                                "from_status": None if previous is None else previous.status.value,
                                "to_status": artifact.status.value,
                            },
                            event_id=stable_id("aud", artifact.scope.key, artifact.version_id),
                        ),
                    ]
                )
                expected = artifact.version
                previous = artifact
                stored.append(artifact)
            results.append(stored)
        operations.extend(extra)
        try:
            await self._runtime.store.commit(operations)
        except ConflictError:
            raise ConflictError(
                "the knowledge artifact was changed concurrently; reload and retry"
            ) from None
        for chain, stored in zip(chains, results, strict=True):
            for artifact, transition in zip(stored, chain.transitions, strict=True):
                await self._runtime.emit(
                    "knowledge.changed",
                    artifact.scope,
                    artifact.id,
                    version=artifact.version,
                    status=artifact.status.value,
                    action=transition.action,
                )
        for chain, stored in zip(chains, results, strict=True):
            if stored:
                await self._notify(chain.previous, stored[-1])
        return results

    @staticmethod
    def _next(
        artifact: KnowledgeArtifact,
        previous: KnowledgeArtifact | None,
        *,
        actor: str,
        now: datetime,
    ) -> KnowledgeArtifact:
        if previous is not None:
            if previous.id != artifact.id or previous.scope != artifact.scope:
                raise InvalidTransitionError("a version must continue the same artifact")
            if (
                previous.status is not artifact.status
                and artifact.status not in ALLOWED_TRANSITIONS[previous.status]
            ):
                raise InvalidTransitionError(
                    f"knowledge cannot move from {previous.status.value} to {artifact.status.value}"
                )
            if previous.status.is_terminal:
                raise InvalidTransitionError(
                    f"knowledge in status {previous.status.value} cannot change"
                )
        # Recording time is system time; it never precedes the version it follows.
        recorded_at = now if previous is None else max(now, previous.temporal.recorded_at)
        return artifact.evolve(
            version=1 if previous is None else previous.version + 1,
            changed_by=actor,
            temporal=artifact.temporal.evolve(recorded_at=recorded_at),
        )

    async def _notify(self, previous: KnowledgeArtifact | None, current: KnowledgeArtifact) -> None:
        for listener in self._listeners:
            try:
                await listener(previous, current)
            except Exception as error:
                logger.warning(
                    "knowledge change listener failed; reconciliation will retry",
                    extra={"artifact_id": current.id, "error": type(error).__name__},
                )


@dataclass(frozen=True, slots=True)
class Transition:
    """One requested change of a knowledge artifact.

    Attributes:
        artifact: The new state; version, recording time and author are
            assigned by the ledger.
        action: Audit action.
        reason: Audit reason.
    """

    artifact: KnowledgeArtifact
    action: str
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class Chain:
    """Consecutive transitions of one artifact, starting after ``previous``."""

    previous: KnowledgeArtifact | None
    transitions: tuple[Transition, ...]
