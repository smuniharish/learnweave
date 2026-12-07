"""Versioned, governed writes of knowledge artifacts."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from learnweave.errors import ConflictError, InvalidTransitionError, NotFoundError
from learnweave.knowledge.models import KnowledgeArtifact, KnowledgeVersion
from learnweave.knowledge.types import ALLOWED_TRANSITIONS
from learnweave.repositories.base import Operation, Store

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from learnweave.core.models import Scope
    from learnweave.core.runtime import Runtime

    type ChangeListener = Callable[[KnowledgeArtifact | None, KnowledgeArtifact], Awaitable[None]]

logger = logging.getLogger("learnweave")


class KnowledgeLedger:
    """The only writer of knowledge artifacts.

    Every write validates the lifecycle transition, increments the version,
    stores an immutable `KnowledgeVersion` and an audit event in the same
    transaction, and then notifies listeners such as the retrieval index and
    skill synchronization. Listener failures never undo the committed change.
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
        self, scope: Scope, *, field: str | None = None, value: str | None = None
    ) -> list[KnowledgeArtifact]:
        """Return current artifacts, optionally by index value."""
        return await self._runtime.store.find(KnowledgeArtifact, scope, field=field, value=value)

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
        if previous is not None:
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
        version = 1 if previous is None else previous.version + 1
        artifact = artifact.evolve(version=version, changed_by=actor)
        operations: list[Operation] = [
            Store.put(artifact, expected_revision=0 if previous is None else previous.version),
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
                action=action,
                actor=actor,
                reason=reason,
                details={
                    "version": version,
                    "from_status": None if previous is None else previous.status.value,
                    "to_status": artifact.status.value,
                },
            ),
            *extra,
        ]
        try:
            await self._runtime.store.commit(operations)
        except ConflictError:
            raise ConflictError(
                "the knowledge artifact was changed concurrently; reload and retry"
            ) from None
        await self._runtime.emit(
            "knowledge.changed",
            artifact.scope,
            artifact.id,
            version=version,
            status=artifact.status.value,
            action=action,
        )
        for listener in self._listeners:
            try:
                await listener(previous, artifact)
            except Exception as error:
                logger.warning(
                    "knowledge change listener failed; reconciliation will retry",
                    extra={"artifact_id": artifact.id, "error": type(error).__name__},
                )
        return artifact
