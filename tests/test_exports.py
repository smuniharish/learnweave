"""Public exports: every exported name resolves, is unique and is documented."""

from __future__ import annotations

import importlib
import pkgutil
import re
from pathlib import Path

import pytest

import learnweave
from tests.conftest import HAS_SKILLS_EXTRA

DOCS = Path(__file__).resolve().parents[1] / "docs" / "api"
PACKAGES = sorted(
    ["learnweave"]
    + [m.name for m in pkgutil.walk_packages(learnweave.__path__, "learnweave.") if m.ispkg]
)


def _references() -> list[str]:
    text = "\n".join(page.read_text(encoding="utf-8") for page in DOCS.glob("*.md"))
    return re.findall(r"^::: (learnweave\.[\w.]+)$", text, re.MULTILINE)


@pytest.mark.parametrize("package", PACKAGES)
def test_exports_resolve_and_are_unique(package: str) -> None:
    module = importlib.import_module(package)
    exported = list(getattr(module, "__all__", ()))

    assert len(exported) == len(set(exported))
    for name in exported:
        assert getattr(module, name) is not None, name


def test_exported_names_are_documented() -> None:
    documented = {reference.rsplit(".", 1)[1] for reference in _references()}
    missing = [
        f"{package}.{name}"
        for package in PACKAGES
        for name in getattr(importlib.import_module(package), "__all__", ())
        if not name.startswith("__") and name not in documented
    ]

    assert missing == []


@pytest.mark.parametrize("reference", sorted(set(_references())))
def test_documented_references_resolve(reference: str) -> None:
    module, name = reference.rsplit(".", 1)
    if module == "learnweave.integrations.agskillmanager" and not HAS_SKILLS_EXTRA:
        pytest.skip("needs the skills extra")

    assert hasattr(importlib.import_module(module), name)


def test_package_ships_typing_marker() -> None:
    assert (Path(learnweave.__file__).parent / "py.typed").is_file()
