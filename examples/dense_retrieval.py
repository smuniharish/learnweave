"""Dense retrieval: semantic search over learned knowledge with a local bge-m3 model.

LearnWeave's default RetrievalLoom engine is lexical, so a question worded
differently from the learned knowledge finds nothing. Here the same knowledge
is retrieved through a RetrievalLoom engine that has an embedding model:
RetrievalLoom runs dense retrieval and fuses it with its lexical methods, and
the reworded question ranks the right procedure first. LearnWeave still
qualifies every hit against the caller's context and policy.

LearnWeave does no retrieval itself. The adapter below only implements
RetrievalLoom's ``EmbeddingModelABC`` contract with the ONNX export of
BAAI/bge-m3, using ``onnxruntime`` and ``tokenizers`` (already installed with
RetrievalLoom). Nothing is downloaded: the model is read from ``models/bge-m3``
or from the directory in ``LEARNWEAVE_BGE_M3_DIR``.

Illustrative only: the data is synthetic and the scenario demonstrates
LearnWeave's behaviour; it is not operational, medical, financial or
safety guidance.
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import onnxruntime as ort
from retrievalloom import Components as RetrievalComponents
from retrievalloom import EngineSetup, RetrievalEngine
from retrievalloom.contracts.component import ComponentInfo, make_info
from retrievalloom.contracts.models import EmbeddingModelABC
from retrievalloom.runtime.offloader import WorkloadKind
from tokenizers import Tokenizer

from learnweave import Components, LearnWeave, LearnWeaveConfig, Scope
from learnweave.config import SkillsConfig
from learnweave.consumption import (
    ConsumerPolicy,
    RetrievedKnowledge,
    RetrieveKnowledgeRequest,
)
from learnweave.core import Provenance, SourceKind
from learnweave.experiences import (
    ExperienceInput,
    ExperienceType,
    IngestExperiencesRequest,
    OutcomeInput,
    OutcomeStatus,
)
from learnweave.governance import ReviewDecision, ReviewKnowledgeRequest, ReviewQueueRequest
from learnweave.orchestration import RunLearningRequest

if TYPE_CHECKING:
    from collections.abc import Sequence

    from retrievalloom.contracts.component import ComponentContext
    from retrievalloom.runtime.offloader import Offloader

MODEL_DIR = Path(
    os.environ.get("LEARNWEAVE_BGE_M3_DIR", Path(__file__).parents[1] / "models" / "bge-m3")
)
SCOPE = Scope(tenant_id="acme", namespace="ops")
START = datetime(2026, 1, 5, 8, 0, tzinfo=UTC)
NOW = START + timedelta(days=2)
CONTEXT = {"error_code": 503, "service": "payments-api"}
STEPS = ("wait for 2 seconds", "retry with exponential backoff", "verify the health endpoint")
# An unrelated procedure for the same service, so ranking matters.
CERTIFICATE = {"task": "certificate-rotation", "service": "payments-api"}
CERTIFICATE_STEPS = (
    "rotate the expired signing certificate",
    "redeploy the release",
    "confirm signatures validate",
)
# Shares no word with either procedure. The asking agent knows its service but
# not the error code, so it accepts knowledge that may apply.
REWORDED = "billing backend temporarily overloaded, how should my bot react"
ASKING = {"service": "payments-api"}


class BgeM3OnnxEmbedding(EmbeddingModelABC):
    """bge-m3 dense vectors (1024-d, L2-normalised) through ONNX Runtime.

    Args:
        model_dir: Local ``bge-m3`` directory containing the ``onnx`` export.
        max_length: Token limit per text; part of the fingerprint, because
            changing it changes the vectors.
        batch_size: Largest batch RetrievalLoom passes to ``embed_documents``.
    """

    DIMENSIONS = 1024

    def __init__(self, model_dir: Path, *, max_length: int = 512, batch_size: int = 16) -> None:
        self._dir = model_dir / "onnx"
        self._max_length = max_length
        self._batch_size = batch_size
        self._info = make_info(
            component="embedding",
            implementation="bge-m3-onnx",
            version="1",
            config={"max_length": max_length},
            model_identity="BAAI/bge-m3",
            dimensions=self.DIMENSIONS,
        )
        self._lock = threading.Lock()
        self._offloader: Offloader | None = None
        self._session: Any = None
        self._tokenizer: Tokenizer | None = None

    @property
    def info(self) -> ComponentInfo:
        """Component identity; the model, dimensions and max_length are fingerprinted."""
        return self._info

    @property
    def dimensions(self) -> int:
        """Vector size."""
        return self.DIMENSIONS

    @property
    def max_batch_size(self) -> int:
        """Largest batch per call."""
        return self._batch_size

    async def initialize(self, context: ComponentContext) -> None:
        """Load the model once, off the event loop."""
        self._offloader = context.offloader
        if self._session is None:
            await context.offloader.run(WorkloadKind.EMBEDDING, self._load)

    async def close(self) -> None:
        """Release the model."""
        self._session = self._tokenizer = None

    def _load(self) -> None:
        tokenizer = Tokenizer.from_file(str(self._dir / "tokenizer.json"))
        tokenizer.enable_truncation(self._max_length)
        pad = "<pad>"
        tokenizer.enable_padding(pad_id=tokenizer.token_to_id(pad), pad_token=pad)
        session = ort.InferenceSession(
            str(self._dir / "model.onnx"), providers=["CPUExecutionProvider"]
        )
        self._tokenizer, self._session = tokenizer, session

    def _encode(self, texts: list[str]) -> list[list[float]]:
        if self._session is None or self._tokenizer is None:
            raise RuntimeError("BgeM3OnnxEmbedding used before initialize()")
        encoded = self._tokenizer.encode_batch(texts)
        inputs = {
            "input_ids": np.array([e.ids for e in encoded], dtype=np.int64),
            "attention_mask": np.array([e.attention_mask for e in encoded], dtype=np.int64),
        }
        with self._lock:
            (vectors,) = self._session.run(["sentence_embedding"], inputs)
        vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
        return vectors.tolist()

    async def embed_documents(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        """Embed document texts in order."""
        if self._offloader is None:
            raise RuntimeError("BgeM3OnnxEmbedding used before initialize()")
        return await self._offloader.run(WorkloadKind.EMBEDDING, self._encode, list(texts))

    async def embed_query(self, text: str) -> Sequence[float]:
        """Embed one query."""
        return (await self.embed_documents([text]))[0]


def attempt(index: int, *, certificate: bool = False) -> ExperienceInput:
    """One agent recovering from an HTTP 503 or from an expired certificate."""
    return ExperienceInput(
        type=ExperienceType.RECOVERY,
        categories=frozenset({"certificates" if certificate else "recovery"}),
        description=f"Recovered the payments API (run {index})",
        occurred_at=START + timedelta(hours=index),
        context=CERTIFICATE if certificate else CONTEXT,
        provenance=Provenance(source_id=f"agent-{index % 3}", source_kind=SourceKind.AGENT),
        external_id=f"{'cert' if certificate else 'run'}-{index}",
        steps=CERTIFICATE_STEPS if certificate else STEPS,
        outcome=OutcomeInput(
            status=OutcomeStatus.SUCCESS if index != 3 else OutcomeStatus.FAILURE,
            evaluator="http-monitor",
            provenance=Provenance(source_id="http-monitor", source_kind=SourceKind.TOOL),
        ),
    )


async def learn_and_ask(components: Components) -> RetrievedKnowledge:
    """Learn both procedures, approve them and ask the reworded question."""
    config = LearnWeaveConfig(skills=SkillsConfig(enabled=False))
    async with LearnWeave(config, components=components) as lw:
        experiences = tuple(attempt(i, certificate=c) for c in (False, True) for i in range(12))
        await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=experiences))
        await lw.learning.run(RunLearningRequest(scope=SCOPE))
        for candidate in await lw.governance.review_queue(ReviewQueueRequest(scope=SCOPE)):
            await lw.governance.review(
                ReviewKnowledgeRequest(
                    scope=SCOPE,
                    artifact_id=candidate.id,
                    expected_version=candidate.version,
                    decision=ReviewDecision.APPROVE,
                    principal="sre-lead",
                    reason="matches the runbook",
                )
            )
        return await lw.knowledge.retrieve(
            RetrieveKnowledgeRequest(
                scope=SCOPE,
                query=REWORDED,
                context=ASKING,
                policy=ConsumerPolicy(allow_unknown_applicability=True),
            )
        )


async def main() -> None:
    if not (MODEL_DIR / "onnx" / "model.onnx").is_file():
        sys.exit(f"bge-m3 ONNX export not found in {MODEL_DIR}; set LEARNWEAVE_BGE_M3_DIR")

    print(f"question: {REWORDED!r}")
    lexical = await learn_and_ask(Components(clock=lambda: NOW))
    print(f"default lexical engine: {len(lexical.items)} item(s)")
    assert not lexical.items, "no shared words, so lexical retrieval finds nothing"
    assert not lexical.excluded, "it was not found, rather than found and excluded"

    embedder = BgeM3OnnxEmbedding(MODEL_DIR)
    async with RetrievalEngine(
        EngineSetup(components=RetrievalComponents(embedding=embedder))
    ) as engine:
        dense = await learn_and_ask(Components(clock=lambda: NOW, retrieval_engine=engine))
    print(f"engine with bge-m3: {len(dense.items)} item(s), status {dense.retrieval_status}")
    for item in dense.items:
        print(f"  {item.artifact.claim!r} steps={item.artifact.representation.get('steps')}")
    assert len(dense.items) == 2, "both procedures apply to payments-api"
    assert dense.items[0].artifact.representation["steps"] == list(STEPS), (
        "the overload procedure ranks above the certificate procedure"
    )
    assert not any("dense" in warning for warning in dense.warnings), dense.warnings
    assert not dense.excluded


if __name__ == "__main__":
    asyncio.run(main())
