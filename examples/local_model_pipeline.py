"""Full local-model retrieval: bge-m3 dense search, bge-reranker-v2-m3, UltraBERT NLI.

Builds on ``dense_retrieval.py``. The RetrievalLoom engine here has all three
model stages wired: dense retrieval with bge-m3, cross-encoder reranking with
BAAI/bge-reranker-v2-m3 and natural-language inference with UltraBERT-150M-nli.
Both later stages are set to fail rather than degrade, so a completed retrieval
proves every model ran. LearnWeave still does no retrieval: the adapters below
only implement RetrievalLoom's ``RerankerABC`` and ``NLIABC`` contracts, and
LearnWeave qualifies the returned hits as usual.

The NLI judgements are relevance signals inside RetrievalLoom (they feed its
evidence consolidation); they never validate knowledge. The example prints what
each model produced.

Needs the ``examples`` dependency group (``uv sync --group examples``) and the
three models under ``models/`` (or ``LEARNWEAVE_BGE_M3_DIR``,
``LEARNWEAVE_RERANKER_DIR`` and ``LEARNWEAVE_NLI_DIR``). Nothing is downloaded.

Illustrative only: the data is synthetic and the scenario demonstrates
LearnWeave's behaviour; it is not operational, medical, financial or
safety guidance.
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dense_retrieval import (
    MODEL_DIR,
    NOW,
    REWORDED,
    STEPS,
    BgeM3OnnxEmbedding,
    learn_and_ask,
)
from retrievalloom import Components as RetrievalComponents
from retrievalloom import EngineConfig, EngineSetup, RetrievalEngine
from retrievalloom.config import NLIConfig, RerankingConfig, RetrievalConfig
from retrievalloom.contracts.component import ComponentInfo, make_info
from retrievalloom.contracts.models import NLIABC, NLIPair, RerankerABC, RerankItem, RerankScore
from retrievalloom.domain.retrieval import NLIJudgement, NLILabel
from retrievalloom.runtime.offloader import WorkloadKind

from learnweave import Components

if TYPE_CHECKING:
    from collections.abc import Sequence

    from retrievalloom.contracts.component import ComponentContext
    from retrievalloom.runtime.offloader import Offloader

MODELS = Path(__file__).parents[1] / "models"
RERANKER_DIR = Path(os.environ.get("LEARNWEAVE_RERANKER_DIR", MODELS / "bge-reranker-v2-m3"))
NLI_DIR = Path(os.environ.get("LEARNWEAVE_NLI_DIR", MODELS / "UltraBERT-150M-nli"))


def _offline() -> None:
    """Forbid Hugging Face downloads: every model must already be on disk."""
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")


class _LocalClassifier:
    """A transformers sequence classifier loaded from a local directory, on CPU."""

    def __init__(self, model_dir: Path, *, max_length: int, trust_remote_code: bool) -> None:
        self._dir = model_dir
        self._max_length = max_length
        self._trust_remote_code = trust_remote_code
        self._lock = threading.Lock()
        self._offloader: Offloader | None = None
        self._tokenizer: Any = None
        self._model: Any = None

    def _load(self) -> None:
        from transformers import AutoModelForSequenceClassification, AutoTokenizer
        from transformers.utils import logging as transformers_logging

        _offline()
        transformers_logging.disable_progress_bar()
        self._tokenizer = AutoTokenizer.from_pretrained(self._dir)
        # Local weights only. UltraBERT ships its own modelling code with the model.
        self._model = AutoModelForSequenceClassification.from_pretrained(
            self._dir, trust_remote_code=self._trust_remote_code
        ).eval()

    async def _start(self, context: ComponentContext, kind: WorkloadKind) -> None:
        self._offloader = context.offloader
        if self._model is None:
            await context.offloader.run(kind, self._load)

    def _logits(self, first: list[str], second: list[str]) -> Any:
        import torch

        if self._model is None:
            raise RuntimeError(f"{type(self).__name__} used before initialize()")
        with self._lock, torch.inference_mode():
            batch = self._tokenizer(
                first,
                second,
                padding=True,
                truncation=True,
                max_length=self._max_length,
                return_tensors="pt",
            )
            return self._model(**batch).logits.float()

    def _ready(self) -> Offloader:
        if self._offloader is None:
            raise RuntimeError(f"{type(self).__name__} used before initialize()")
        return self._offloader

    async def close(self) -> None:
        """Release the model."""
        self._tokenizer = self._model = None


class BgeCrossEncoderReranker(_LocalClassifier, RerankerABC):
    """BAAI/bge-reranker-v2-m3 cross-encoder; scores are sigmoid probabilities."""

    def __init__(self, model_dir: Path, *, max_length: int = 512) -> None:
        super().__init__(model_dir, max_length=max_length, trust_remote_code=False)
        self._info = make_info(
            component="reranker",
            implementation="bge-reranker-v2-m3",
            version="1",
            config={"max_length": max_length},
            model_identity="BAAI/bge-reranker-v2-m3",
        )
        self.scored: list[tuple[str, float]] = []

    @property
    def info(self) -> ComponentInfo:
        """Component identity."""
        return self._info

    async def initialize(self, context: ComponentContext) -> None:
        """Load the model once, off the event loop."""
        await self._start(context, WorkloadKind.RERANK)

    def _score(self, query: str, texts: list[str]) -> list[float]:
        import torch

        logits = self._logits([query] * len(texts), texts)
        return torch.sigmoid(logits.view(-1)).tolist()

    async def rerank(self, query: str, items: Sequence[RerankItem]) -> Sequence[RerankScore]:
        """Score every item exactly once."""
        if not items:
            return []
        texts = [item.text for item in items]
        scores = await self._ready().run(WorkloadKind.RERANK, self._score, query, texts)
        self.scored = list(zip(texts, scores, strict=True))
        return [
            RerankScore(item_id=item.item_id, score=score)
            for item, score in zip(items, scores, strict=True)
        ]


class UltraBertNLI(_LocalClassifier, NLIABC):
    """UltraBERT-150M-nli premise/hypothesis classifier (labels from ``config.id2label``)."""

    MODEL_IDENTITY = "UltraBERT-150M-nli"
    _LABELS: dict[str, NLILabel] = {
        "entailment": NLILabel.ENTAILMENT,
        "neutral": NLILabel.NEUTRAL,
        "contradiction": NLILabel.CONTRADICTION,
    }

    def __init__(self, model_dir: Path, *, max_length: int = 512) -> None:
        super().__init__(model_dir, max_length=max_length, trust_remote_code=True)
        self._info = make_info(
            component="nli",
            implementation="ultrabert",
            version="1",
            config={"max_length": max_length},
            model_identity=self.MODEL_IDENTITY,
        )
        self.judged: list[tuple[NLIPair, NLIJudgement]] = []

    @property
    def info(self) -> ComponentInfo:
        """Component identity."""
        return self._info

    async def initialize(self, context: ComponentContext) -> None:
        """Load the model once, off the event loop."""
        await self._start(context, WorkloadKind.NLI)

    def _classify(self, premises: list[str], hypotheses: list[str]) -> list[dict[str, float]]:
        import torch

        probabilities = torch.softmax(self._logits(premises, hypotheses), dim=-1)
        labels = self._model.config.id2label
        return [
            {str(labels[index]).casefold(): float(value) for index, value in enumerate(row)}
            for row in probabilities
        ]

    async def judge(self, pairs: Sequence[NLIPair]) -> Sequence[NLIJudgement]:
        """One judgement per pair, in order."""
        if not pairs:
            return []
        rows = await self._ready().run(
            WorkloadKind.NLI,
            self._classify,
            [pair.premise for pair in pairs],
            [pair.hypothesis for pair in pairs],
        )
        judgements: list[NLIJudgement] = []
        for pair, row in zip(pairs, rows, strict=True):
            scores = {self._LABELS[name]: value for name, value in row.items()}
            label = max(scores, key=scores.__getitem__)
            judgements.append(
                NLIJudgement(
                    label=label,
                    confidence=min(1.0, max(0.0, scores[label])),
                    scores=scores,
                    model_identity=self.MODEL_IDENTITY,
                    hypothesis_ref=pair.hypothesis_ref,
                )
            )
        self.judged.extend(zip(pairs, judgements, strict=True))
        return judgements


def missing_prerequisites() -> list[str]:
    """What this example needs that is not available."""
    missing = [
        f"{path} (set {variable})"
        for path, variable in (
            (MODEL_DIR / "onnx" / "model.onnx", "LEARNWEAVE_BGE_M3_DIR"),
            (RERANKER_DIR / "model.safetensors", "LEARNWEAVE_RERANKER_DIR"),
            (NLI_DIR / "model.safetensors", "LEARNWEAVE_NLI_DIR"),
        )
        if not path.is_file()
    ]
    try:
        import torch  # noqa: F401
        import transformers  # noqa: F401
    except ImportError:
        missing.append("torch and transformers (uv sync --group examples)")
    return missing


def preview(text: str, width: int = 70) -> str:
    """One line of at most ``width`` characters."""
    line = " ".join(text.split())
    return line if len(line) <= width else line[: width - 3] + "..."


async def main() -> None:
    if missing := missing_prerequisites():
        sys.exit("missing: " + "; ".join(missing))

    reranker = BgeCrossEncoderReranker(RERANKER_DIR)
    nli = UltraBertNLI(NLI_DIR)
    config = EngineConfig(
        retrieval=RetrievalConfig(
            reranking=RerankingConfig(on_error="fail"),
            nli=NLIConfig(enabled=True, on_error="fail"),
        )
    )
    components = RetrievalComponents(
        embedding=BgeM3OnnxEmbedding(MODEL_DIR), reranker=reranker, nli=nli
    )
    async with RetrievalEngine(EngineSetup(config=config, components=components)) as engine:
        found = await learn_and_ask(Components(clock=lambda: NOW, retrieval_engine=engine))

    print(f"question: {REWORDED!r}")
    print(f"status {found.retrieval_status}, {len(found.items)} item(s)")
    for item in found.items:
        steps = item.artifact.representation.get("steps")
        print(f"  relevance {item.retrieval.relevance:.2e}  steps={steps}")
    print("bge-reranker-v2-m3 scores:")
    for text, score in sorted(reranker.scored, key=lambda pair: -pair[1]):
        print(f"  {score:.2e}  {preview(text)}")
    print("UltraBERT NLI (premise = indexed knowledge, hypothesis = question):")
    for pair, judgement in nli.judged:
        print(f"  {judgement.label.value:<13} {judgement.confidence:.2f}  {preview(pair.premise)}")

    assert found.retrieval_status == "complete", found.warnings
    assert not found.warnings, found.warnings
    assert len(found.items) == 2, "both procedures apply to payments-api"
    assert found.items[0].artifact.representation["steps"] == list(STEPS), (
        "the overload procedure ranks above the certificate procedure"
    )
    assert reranker.scored, "the cross-encoder scored the candidates"
    best_text, _ = max(reranker.scored, key=lambda pair: pair[1])
    assert "error_code = 503" in best_text, "the cross-encoder prefers the overload procedure"
    assert nli.judged, "the NLI model judged the candidates"
    assert all(0.0 <= score <= 1.0 for _, score in reranker.scored)


if __name__ == "__main__":
    asyncio.run(main())
