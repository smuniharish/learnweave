"""RetrievalLoom adapter: documents, URIs, synchronization and search."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import pytest
import retrievalloom
from retrievalloom import EngineSetup, RetrievalEngine
from retrievalloom.domain.records import ErrorInfo

from learnweave import RetrievalIntegrationError
from learnweave.config import OperationLimits, RetryPolicy
from learnweave.core import Condition, ConditionOperator
from learnweave.core.resilience import ExternalCaller
from learnweave.integrations.retrievalloom import (
    RetrievalLoomIndex,
    SearchOutcome,
    document_text,
    knowledge_uri,
    parse_uri,
)
from learnweave.knowledge import KnowledgeType
from tests.support import OTHER_SCOPE, SCOPE
from tests.test_consumption import QUERY, propose_active

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from learnweave import LearnWeave
    from learnweave.knowledge import KnowledgeArtifact
    from tests.support import Clock

CALLER = ExternalCaller(OperationLimits(retry=RetryPolicy(max_attempts=2, initial_delay=0.0)))
EVERY_TYPE: frozenset[KnowledgeType] = frozenset()


@pytest.fixture
async def engine() -> AsyncIterator[RetrievalEngine]:
    engine = RetrievalEngine(EngineSetup())
    await engine.initialize()
    yield engine
    await engine.close()


@pytest.fixture
async def index(engine: RetrievalEngine) -> AsyncIterator[RetrievalLoomIndex]:
    index = RetrievalLoomIndex(CALLER, "knowledge", engine)
    await index.start()
    yield index
    await index.close()


@pytest.fixture
async def artifact(lw: LearnWeave, clock: Clock) -> KnowledgeArtifact:
    return await propose_active(lw, clock)


@pytest.mark.parametrize(
    ("uri", "version"),
    [
        (None, None),
        ("", None),
        ("https://example.com/kn_1?version=3", None),
        ("learnweave://knowledge/kn_1", None),
        ("learnweave://knowledge/kn_1?version=latest", None),
        ("learnweave://knowledge/kn_1?version=3", 3),
    ],
)
def test_parse_uri(uri: str | None, version: int | None) -> None:
    assert parse_uri(uri) == version


def test_knowledge_uri_round_trips(artifact: KnowledgeArtifact) -> None:
    assert parse_uri(knowledge_uri(artifact)) == artifact.version


def test_document_text_contains_only_searchable_facts(artifact: KnowledgeArtifact) -> None:
    plain = artifact.evolve(conditions=(), representation={"steps": "not a list"})
    assert document_text(plain) == f"{artifact.claim}\nSubject: deploys"
    assert document_text(plain.evolve(representation={"steps": []})) == document_text(plain)

    rich = artifact.evolve(
        conditions=(
            Condition(attribute="env", value="prod"),
            Condition(attribute="region", operator=ConditionOperator.EXISTS),
        ),
        representation={"steps": ["warm", 2]},
    )
    assert document_text(rich).splitlines()[2:] == [
        "Applies when: env == prod; region is set",
        "Steps: warm; 2",
    ]


async def test_owned_engine_lifecycle(
    artifact: KnowledgeArtifact, caplog: pytest.LogCaptureFixture
) -> None:
    index = RetrievalLoomIndex(CALLER, "knowledge")
    with caplog.at_level(logging.WARNING):
        await index.start()
        missed = await index.search(SCOPE, QUERY, top_k=3, knowledge_types=EVERY_TYPE)
        await index.upsert(SCOPE, [artifact])
        found = await index.search(SCOPE, QUERY, top_k=3, knowledge_types=EVERY_TYPE)
    assert missed.hits == ()
    (warning,) = missed.warnings
    assert warning.startswith("retrieval lexical_only:")
    assert [hit.artifact_id for hit in found.hits] == [artifact.id]
    assert found.warnings == ()
    assert not [record for record in caplog.records if "reranker" in record.getMessage()]
    await index.close()


async def test_caller_engine_is_neither_initialized_nor_closed(
    engine: RetrievalEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    async def record_initialize() -> None:
        calls.append("initialize")

    async def record_close() -> None:
        calls.append("close")

    monkeypatch.setattr(engine, "initialize", record_initialize)
    monkeypatch.setattr(engine, "close", record_close)
    index = RetrievalLoomIndex(CALLER, "knowledge", engine)
    await index.start()
    await index.close()
    assert calls == []


async def test_search_is_scoped_filtered_and_reports_engine_warnings(
    index: RetrievalLoomIndex, artifact: KnowledgeArtifact
) -> None:
    await index.upsert(SCOPE, [artifact])

    outcome = await index.search(SCOPE, QUERY, top_k=5, knowledge_types=EVERY_TYPE)
    (hit,) = outcome.hits
    assert (hit.artifact_id, hit.version, hit.index_version) == (artifact.id, artifact.version, 1)
    assert hit.source_uri == knowledge_uri(artifact)
    assert outcome.status == "complete"
    assert outcome.warnings == ("retrieval method_unavailable: dense",)

    wanted = frozenset({KnowledgeType.PROCEDURAL})
    other = frozenset({KnowledgeType.FAILURE, KnowledgeType.TOOL})
    assert len((await index.search(SCOPE, QUERY, top_k=5, knowledge_types=wanted)).hits) == 1
    assert (await index.search(SCOPE, QUERY, top_k=5, knowledge_types=other)).hits == ()
    assert (await index.search(OTHER_SCOPE, QUERY, top_k=5, knowledge_types=EVERY_TYPE)) == (
        SearchOutcome(hits=(), status="empty", warnings=())
    )

    await index.remove(SCOPE, [artifact.id, "kn_absent"])
    assert (await index.search(SCOPE, QUERY, top_k=5, knowledge_types=EVERY_TYPE)).hits == ()


async def test_search_returns_one_hit_per_document(
    index: RetrievalLoomIndex,
    engine: RetrievalEngine,
    artifact: KnowledgeArtifact,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await index.upsert(SCOPE, [artifact])
    retrieve = engine.retrieve

    async def repeated(request: retrievalloom.RetrievalRequest) -> retrievalloom.RetrievalResult:
        result = await retrieve(request)
        return result.model_copy(update={"evidence": result.evidence * 2})

    monkeypatch.setattr(engine, "retrieve", repeated)
    outcome = await index.search(SCOPE, QUERY, top_k=5, knowledge_types=EVERY_TYPE)
    assert [hit.artifact_id for hit in outcome.hits] == [artifact.id]


async def test_documents_rejected_by_ingestion_raise(
    index: RetrievalLoomIndex,
    engine: RetrievalEngine,
    artifact: KnowledgeArtifact,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ingest = engine.ingest

    async def rejecting(request: retrievalloom.IngestionRequest) -> retrievalloom.IngestReport:
        report = await ingest(request)
        error = ErrorInfo(code="invalid", category="validation", message="rejected")
        documents = tuple(doc.model_copy(update={"error": error}) for doc in report.documents)
        return report.model_copy(update={"documents": documents})

    monkeypatch.setattr(engine, "ingest", rejecting)
    with pytest.raises(RetrievalIntegrationError, match="1 documents were not indexed"):
        await index.upsert(SCOPE, [artifact])


async def test_permanent_engine_errors_are_not_retried(
    index: RetrievalLoomIndex,
    engine: RetrievalEngine,
    artifact: KnowledgeArtifact,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[object] = []

    async def invalid(request: object) -> None:
        calls.append(request)
        raise retrievalloom.ValidationError("bad request with private details")

    monkeypatch.setattr(engine, "ingest", invalid)
    with pytest.raises(RetrievalIntegrationError) as raised:
        await index.upsert(SCOPE, [artifact])
    assert str(raised.value) == "retrievalloom: ingest was rejected (ValidationError)"
    assert raised.value.retryable is False
    assert len(calls) == 1


async def test_transient_engine_errors_are_retried(
    index: RetrievalLoomIndex,
    engine: RetrievalEngine,
    artifact: KnowledgeArtifact,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delete = engine.delete
    calls: list[object] = []

    async def flaky(request: retrievalloom.DeleteRequest) -> retrievalloom.DeleteReport:
        calls.append(request)
        if len(calls) == 1:
            raise ConnectionError("reset")
        return await delete(request)

    monkeypatch.setattr(engine, "delete", flaky)
    await index.remove(SCOPE, [artifact.id])
    assert len(calls) == 2
