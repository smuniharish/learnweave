"""Every example script runs to completion."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import HAS_SKILLS_EXTRA

pytestmark = pytest.mark.examples

EXAMPLES = sorted((Path(__file__).parents[1] / "examples").glob("*.py"))
NEEDS_SKILLS_EXTRA = {"http_503_recovery"}
MODELS = Path(__file__).parents[1] / "models"
BGE_M3 = Path(os.environ.get("LEARNWEAVE_BGE_M3_DIR", MODELS / "bge-m3")) / "onnx" / "model.onnx"
RERANKER = Path(os.environ.get("LEARNWEAVE_RERANKER_DIR", MODELS / "bge-reranker-v2-m3"))
NLI = Path(os.environ.get("LEARNWEAVE_NLI_DIR", MODELS / "UltraBERT-150M-nli"))
HAS_EXAMPLES_GROUP = all(importlib.util.find_spec(name) for name in ("torch", "transformers"))
# Local model files each example reads; none are downloaded.
NEEDS_LOCAL_MODELS = {
    "dense_retrieval": (BGE_M3,),
    "local_model_pipeline": (
        BGE_M3,
        RERANKER / "model.safetensors",
        NLI / "model.safetensors",
    ),
}
NEEDS_EXAMPLES_GROUP = {"local_model_pipeline"}
# Loading three local models on CPU takes longer than the in-memory examples.
TIMEOUTS = {"local_model_pipeline": 600}


@pytest.mark.parametrize("path", EXAMPLES, ids=[path.stem for path in EXAMPLES])
def test_example_runs(path: Path, tmp_path: Path) -> None:
    if path.stem in NEEDS_SKILLS_EXTRA and not HAS_SKILLS_EXTRA:
        pytest.skip("needs the skills extra")
    if path.stem in NEEDS_EXAMPLES_GROUP and not HAS_EXAMPLES_GROUP:
        pytest.skip("needs the examples dependency group (uv sync --group examples)")
    missing = [str(model) for model in NEEDS_LOCAL_MODELS.get(path.stem, ()) if not model.is_file()]
    if missing:
        pytest.skip(f"needs local models: {', '.join(missing)}")
    result = subprocess.run(  # noqa: S603 - runs a repository example with this interpreter
        [sys.executable, str(path)],
        check=False,
        capture_output=True,
        text=True,
        timeout=TIMEOUTS.get(path.stem, 120),
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip()
