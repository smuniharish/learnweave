"""Public exports: every exported name resolves, is unique and is documented."""

from __future__ import annotations

import importlib
import pkgutil
import re
from pathlib import Path

import pytest

import learnweave

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs" / "api"
PACKAGES = sorted(
    ["learnweave"]
    + [m.name for m in pkgutil.walk_packages(learnweave.__path__, "learnweave.") if m.ispkg]
)
PUBLIC = frozenset({*PACKAGES, "learnweave.config", "learnweave.errors"})
"""Modules applications import from; every other module is internal."""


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


def _public(module: str) -> set[str]:
    """Names importable from ``module`` as supported API; empty for internal modules."""
    if module not in PUBLIC:
        return set()
    return set(importlib.import_module(module).__all__)


@pytest.mark.parametrize("reference", sorted(set(_references())))
def test_documented_references_use_public_import_paths(reference: str) -> None:
    module, name = reference.rsplit(".", 1)

    assert name in _public(module), f"{reference} is not importable from a public module"


def _imports() -> list[tuple[str, str, str]]:
    sources = [
        ROOT / "README.md",
        *(ROOT / "docs").rglob("*.md"),
        *(ROOT / "maintainers").glob("*.md"),
        *(ROOT / "examples").glob("*.py"),
    ]
    found = []
    for source in sources:
        text = source.read_text(encoding="utf-8")
        for module, names in re.findall(
            r"^\s*from (learnweave[\w.]*) import \(?([\w\s,]+?)\)?$", text, re.MULTILINE
        ):
            found.extend(
                (source.relative_to(ROOT).as_posix(), module, name.strip())
                for name in names.split(",")
                if name.strip()
            )
    return found


def test_documentation_and_examples_import_only_the_public_api() -> None:
    private = [
        f"{source}: from {module} import {name}"
        for source, module, name in _imports()
        if name not in _public(module)
    ]

    assert _imports()
    assert private == []


def test_package_ships_typing_marker() -> None:
    assert (Path(learnweave.__file__).parent / "py.typed").is_file()
