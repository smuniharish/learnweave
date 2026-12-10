"""Read access to authoritative knowledge: current state, history and applicability."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

from pydantic import AwareDatetime, Field

from learnweave.core.models import Context, Identifier, Label, Request, Scope
from learnweave.core.runtime import Action
from learnweave.errors import NotFoundError
from learnweave.knowledge.applicability import assess_applicability
from learnweave.knowledge.types import KnowledgeStatus, KnowledgeType

if TYPE_CHECKING:
    from learnweave.core.runtime import Runtime
    from learnweave.knowledge.ledger import KnowledgeLedger
    from learnweave.knowledge.models import ApplicabilityAssessment, KnowledgeArtifact


class GetKnowledgeRequest(Request):
    """Fetch knowledge, optionally at a specific version."""

    scope: Scope
    artifact_id: Identifier
    version: Annotated[int, Field(ge=1)] | None = None


class KnowledgeHistoryRequest(Request):
    """Fetch every version of knowledge."""

    scope: Scope
    artifact_id: Identifier


class KnowledgeAsOfRequest(Request):
    """Fetch the version LearnWeave held at a past point in time.

    Attributes:
        scope: Scope of the knowledge.
        artifact_id: Knowledge to fetch.
        recorded_at: Point in recording time.
    """

    scope: Scope
    artifact_id: Identifier
    recorded_at: AwareDatetime


class ListKnowledgeRequest(Request):
    """List current knowledge of a scope.

    Attributes:
        scope: Scope to list.
        statuses: Only these statuses; empty selects all.
        types: Only these types; empty selects all.
        subject: Only knowledge about this subject.
        limit: Most items returned.
    """

    scope: Scope
    statuses: frozenset[KnowledgeStatus] = frozenset()
    types: frozenset[KnowledgeType] = frozenset()
    subject: Label | None = None
    limit: Annotated[int, Field(ge=1, le=10_000)] = 200


class ApplicabilityRequest(Request):
    """Check whether knowledge applies in a context."""

    scope: Scope
    artifact_id: Identifier
    context: Context


class KnowledgeService:
    """Authoritative knowledge reads; retrieval is delegated to consumption."""

    def __init__(self, runtime: Runtime, ledger: KnowledgeLedger) -> None:
        self._runtime = runtime
        self._ledger = ledger

    async def get(self, request: GetKnowledgeRequest) -> KnowledgeArtifact:
        """Return the current or a specific version.

        Raises:
            NotFoundError: The knowledge or version does not exist in the scope.
        """
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "knowledge.get"
        )
        if request.version is None:
            return await self._ledger.require(request.scope, request.artifact_id)
        artifact = await self._ledger.version(request.scope, request.artifact_id, request.version)
        if artifact is None:
            raise NotFoundError("knowledge version not found")
        return artifact

    async def history(self, request: KnowledgeHistoryRequest) -> tuple[KnowledgeArtifact, ...]:
        """Return every version, oldest first."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "knowledge.history"
        )
        versions = await self._ledger.history(request.scope, request.artifact_id)
        if not versions:
            raise NotFoundError("knowledge not found")
        return tuple(versions)

    async def as_of(self, request: KnowledgeAsOfRequest) -> KnowledgeArtifact:
        """Return the version that was current at system time ``recorded_at``.

        Versions are selected by when they entered the ledger, never by
        their world validity, so a version recorded later is never returned;
        versions recorded at the same instant are ordered by version number.

        Raises:
            NotFoundError: The knowledge did not exist yet at that time.
        """
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "knowledge.as_of"
        )
        versions = sorted(
            (
                artifact
                for artifact in await self._ledger.history(request.scope, request.artifact_id)
                if artifact.temporal.recorded_at <= request.recorded_at
            ),
            key=lambda artifact: (artifact.temporal.recorded_at, artifact.version),
        )
        if not versions:
            raise NotFoundError("knowledge did not exist at that time")
        return versions[-1]

    async def list(self, request: ListKnowledgeRequest) -> tuple[KnowledgeArtifact, ...]:
        """Return current knowledge matching the request, most recently changed first."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "knowledge.list"
        )
        if request.subject is not None:
            found = await self._ledger.find(request.scope, field="subject", value=request.subject)
        else:
            found = await self._ledger.find(request.scope)
        items = [
            artifact
            for artifact in found
            if (not request.statuses or artifact.status in request.statuses)
            and (not request.types or artifact.knowledge_type in request.types)
        ]
        items.sort(key=lambda artifact: (artifact.temporal.recorded_at, artifact.id), reverse=True)
        return tuple(items[: request.limit])

    async def applicability(self, request: ApplicabilityRequest) -> ApplicabilityAssessment:
        """Check the current version's applicability conditions against a context."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "knowledge.applicability"
        )
        artifact = await self._ledger.require(request.scope, request.artifact_id)
        return assess_applicability(artifact.conditions, request.context)
