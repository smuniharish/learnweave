"""Every example script runs to completion."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import HAS_SKILLS_EXTRA

pytestmark = pytest.mark.examples

EXAMPLES = sorted((Path(__file__).parents[1] / "examples").glob("*.py"))
NEEDS_SKILLS_EXTRA = {"http_503_recovery"}


@pytest.mark.parametrize("path", EXAMPLES, ids=[path.stem for path in EXAMPLES])
def test_example_runs(path: Path, tmp_path: Path) -> None:
    if path.stem in NEEDS_SKILLS_EXTRA and not HAS_SKILLS_EXTRA:
        pytest.skip("needs the skills extra")
    result = subprocess.run(  # noqa: S603 - runs a repository example with this interpreter
        [sys.executable, str(path)],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip()
