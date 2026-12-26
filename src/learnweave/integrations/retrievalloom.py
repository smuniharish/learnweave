"""RetrievalLoom adapter: LearnWeave's only retrieval path.

LearnWeave never ranks, embeds or searches knowledge itself. It prepares
documents for eligible knowledge, submits them to RetrievalLoom, and resolves
returned references against its authoritative store.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

from retrievalloom import (
    AccessDeniedError,
    BackendTimeoutError,
    BackendUnavailableError,
    ConfigurationError,
    DeleteRequest,
    DocumentInput,
    DocumentState,
    EngineConfig,
    EngineSetup,
    IdentityError,
    In,
    IngestionRequest,
    ListDocumentIdsRequest,
    PurgeRequest,
    RerankingConfig,
    ResourceAdmissionError,
    RetrievalConfig,
    RetrievalEngine,
    RetrievalExecutionConfig,
    RetrievalRequest,
    SourceDescriptor,
    StatusRequest,
    TenantIsolationError,
    TextRepresentation,
    ValidationError,
)
from retrievalloom import OperationTimeoutError as RetrievalLoomTimeoutError
from retrievalloom import Scope as IndexScope
from retrievalloom.errors import VersionConflictError

from learnweave.core.models import new_id
from learnweave.errors import IntegrationError, RetrievalIntegrationError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from learnweave.core.models import Scope
    from learnweave.core.resilience import ExternalCaller
    from learnweave.knowledge.models import KnowledgeArtifact
    from learnweave.knowledge.types import KnowledgeType

COMPONENT = "retrievalloom"
_LIST_PAGE = 1000
_URI_PREFIX = "learnweave://knowledge/"
_TRANSIENT = (
    BackendTimeoutError,
    BackendUnavailableError,
    ResourceAdmissionError,
    RetrievalLoomTimeoutError,
    VersionConflictError,
)
_PERMANENT = (
    AccessDeniedError,
    ConfigurationError,
    IdentityError,
    TenantIsolationError,
    ValidationError,
)
_LEXICAL_ONLY = (
    "retrieval lexical_only: the default index matches shared words only; "
    "pass a RetrievalLoom engine with an embedding model for semantic matching"
)


@dataclass(frozen=True, slots=True)
class IndexHit:
    """A ranked reference returned by RetrievalLoom; relevance, not truth."""

    artifact_id: str
    version: int | None
    score: float
    source_uri: str
    index_version: int


@dataclass(frozen=True, slots=True)
class SearchOutcome:
    """Ranked references and RetrievalLoom's status and warnings."""

    hits: tuple[IndexHit, ...]
    status: str
    warnings: tuple[str, ...]


def knowledge_uri(artifact: KnowledgeArtifact) -> str:
    """Return the source URI that identifies an artifact version in the index."""
    return f"{_URI_PREFIX}{artifact.id}?version={artifact.version}"


def parse_uri(uri: str | None) -> int | None:
    """Return the artifact version encoded in a knowledge URI, if any."""
    if not uri or not uri.startswith(_URI_PREFIX):
        return None
    values = parse_qs(urlsplit(uri).query).get("version", [])
    return int(values[0]) if values and values[0].isdigit() else None


def document_text(artifact: KnowledgeArtifact) -> str:
    """Return the retrieval representation of an artifact.

    Only the claim and the facts a consumer would search for are included;
    authoritative state is never read back from the index.
    """
    parts = [artifact.claim, f"Subject: {artifact.subject}"]
    if artifact.conditions:
        parts.append(
            "Applies when: " + "; ".join(condition.describe() for condition in artifact.conditions)
        )
    steps = artifact.representation.get("steps")
    if isinstance(steps, list) and steps:
        parts.append("Steps: " + "; ".join(str(step) for step in steps))
    return "\n".join(parts)


class RetrievalLoomIndex:
    """Synchronizes eligible knowledge with RetrievalLoom and searches it.

    Args:
        caller: Bounded, retrying external-call runner.
        collection: RetrievalLoom collection used for knowledge.
        engine: A configured RetrievalLoom engine. When omitted, LearnWeave
            creates and owns an in-memory lexical engine without embeddings or
            reranking, so it never needs model files.
    """

    def __init__(
        self, caller: ExternalCaller, collection: str, engine: RetrievalEngine | None = None
    ) -> None:
        self._caller = caller
        self._collection = collection
        self._owned = engine is None
        self._engine = _owned_engine() if engine is None else engine
        self._spent = False
        # Index contents are never assumed to outlive this instance, so persisted
        # synchronization records from earlier processes are re-verified.
        self.generation = new_id("idx")
        # The owned default engine has no embedder; caller engines keep their own methods.
        self._execution = (
            RetrievalExecutionConfig(dense=False) if self._owned else RetrievalExecutionConfig()
        )

    async def start(self) -> None:
        """Initialize an engine LearnWeave owns.

        RetrievalLoom engines cannot be reopened, so starting again after a
        close uses a fresh owned engine and a new index generation.
        """
        if self._owned:
            if self._spent:
                self._engine = _owned_engine()
                self.generation = new_id("idx")
                self._spent = False
            await self._call("initialize", self._engine.initialize)

    async def close(self) -> None:
        """Close an engine LearnWeave owns; caller-provided engines stay open."""
        if self._owned:
            self._spent = True
            await self._call("close", self._engine.close)

    def _scope(self, scope: Scope) -> IndexScope:
        return IndexScope(
            tenant_id=scope.tenant_id, namespace=scope.namespace, collection=self._collection
        )

    async def upsert(self, scope: Scope, artifacts: list[KnowledgeArtifact]) -> None:
        """Index or re-index artifact versions.

        Every call sends one new appearance id with its documents and reuses
        it on retries, so RetrievalLoom reports documents a timed-out attempt
        already committed as replayed instead of writing them twice. A later
        call, such as a repair, uses a new id and is written again.
        """
        appearance = new_id("ingest")
        documents = tuple(
            DocumentInput(
                id=artifact.id,
                metadata={
                    "knowledge_type": artifact.knowledge_type.value,
                    "risk": artifact.risk.value,
                    "artifact_version": artifact.version,
                },
                source=SourceDescriptor(
                    uri=knowledge_uri(artifact),
                    title=artifact.subject,
                    external_version=str(artifact.version),
                ),
                representations=[TextRepresentation(text=document_text(artifact))],
                appearance_id=appearance,
            )
            for artifact in artifacts
        )
        request = IngestionRequest(documents=documents, scope=self._scope(scope))
        report = await self._call("ingest", lambda: self._engine.ingest(request), retry_safe=True)
        failed = [result.document_id for result in report.documents if result.error is not None]
        if failed:
            raise RetrievalIntegrationError(
                COMPONENT, f"{len(failed)} documents were not indexed", retryable=False
            )

    async def remove(self, scope: Scope, artifact_ids: list[str]) -> None:
        """Remove artifacts from the index; already-absent artifacts are fine."""
        request = DeleteRequest(document_ids=tuple(artifact_ids), scope=self._scope(scope))
        await self._call("delete", lambda: self._engine.delete(request), retry_safe=True)

    async def purge(self, scope: Scope, artifact_ids: list[str]) -> tuple[str, ...]:
        """Erase artifacts and all their stored text, versions and metadata from the index.

        Unlike `remove`, which RetrievalLoom records as a deletion and keeps
        the content until its retention expires, a purge hard-erases every
        index generation. Repeating it is safe.

        Returns:
            The artifacts that were still stored and were erased by this call;
            the others were already absent.
        """
        request = PurgeRequest(document_ids=tuple(artifact_ids), scope=self._scope(scope))
        report = await self._call("purge", lambda: self._engine.purge(request), retry_safe=True)
        return tuple(report.purged)

    async def active_ids(self, scope: Scope) -> frozenset[str]:
        """Return the ids of every active document RetrievalLoom holds for the scope.

        Pages through RetrievalLoom's id listing. Each page reads the store
        independently, so writes made while listing may or may not appear.
        """
        ids: set[str] = set()
        after: str | None = None
        while True:
            request = ListDocumentIdsRequest(
                scope=self._scope(scope),
                state=DocumentState.ACTIVE,
                after_id=after,
                limit=_LIST_PAGE,
            )
            page = await self._call(
                "list_ids", lambda request=request: self._engine.list_ids(request), retry_safe=True
            )
            ids.update(page.document_ids)
            if page.next_after_id is None:
                return frozenset(ids)
            after = page.next_after_id

    async def active_count(self, scope: Scope) -> int:
        """Return the number of active documents RetrievalLoom holds for the scope."""
        request = StatusRequest(scope=self._scope(scope))
        status = await self._call("status", lambda: self._engine.status(request), retry_safe=True)
        return status.documents_active

    async def search(
        self, scope: Scope, query: str, *, top_k: int, knowledge_types: frozenset[KnowledgeType]
    ) -> SearchOutcome:
        """Return ranked references from RetrievalLoom."""
        filters = (
            In(field="knowledge_type", values=tuple(sorted(t.value for t in knowledge_types)))
            if knowledge_types
            else None
        )
        request = RetrievalRequest(
            query=query,
            scope=self._scope(scope),
            top_k=top_k,
            filters=filters,
            execution=self._execution,
        )
        result = await self._call(
            "retrieve", lambda: self._engine.retrieve(request), retry_safe=True
        )
        hits: dict[str, IndexHit] = {}
        for evidence in result.evidence:
            for source in evidence.sources:
                if source.document_id in hits:
                    continue
                hits[source.document_id] = IndexHit(
                    artifact_id=source.document_id,
                    version=parse_uri(source.source_uri),
                    score=float(evidence.score),
                    source_uri=source.source_uri or "",
                    index_version=source.document_version,
                )
        warnings = tuple(
            f"retrieval {warning.code.value}: "
            f"{warning.method or (warning.channel.value if warning.channel else 'engine')}"
            for warning in result.warnings
        )
        if self._owned and not hits:
            warnings = (*warnings, _LEXICAL_ONLY)
        return SearchOutcome(
            hits=tuple(hits.values()), status=result.status.value, warnings=warnings
        )

    async def _call[T](
        self, operation: str, factory: Callable[[], Awaitable[T]], *, retry_safe: bool = False
    ) -> T:
        async def attempt() -> T:
            try:
                return await factory()
            except _TRANSIENT as error:
                raise RetrievalIntegrationError.wrap(
                    COMPONENT, error, retryable=retry_safe and error.retryable
                ) from None
            except ConnectionError as error:
                raise RetrievalIntegrationError.wrap(
                    COMPONENT, error, retryable=retry_safe
                ) from None
            except _PERMANENT as error:
                raise RetrievalIntegrationError(
                    COMPONENT, f"{operation} was rejected ({type(error).__name__})", retryable=False
                ) from None
            except IntegrationError as error:
                raise RetrievalIntegrationError.wrap(COMPONENT, error, retryable=False) from None

        return await self._caller.call(
            COMPONENT, attempt, error_type=RetrievalIntegrationError, retry_safe=retry_safe
        )


def _owned_engine() -> RetrievalEngine:
    # Reranking needs model files the default engine may not download.
    reranking = RerankingConfig(enabled=False)
    config = EngineConfig(retrieval=RetrievalConfig(reranking=reranking))
    return RetrievalEngine(EngineSetup(config=config))


__all__ = [
    "RetrievalLoomIndex",
]
