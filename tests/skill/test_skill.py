"""The Agent Skills are valid, self-consistent and accurate, and their scripts and templates pass."""

from __future__ import annotations

import importlib
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from skills_ref import read_properties, validate

import learnweave

ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = ROOT / "learnweave-skills" / "skills"
SKILLS = sorted(path for path in SKILLS_ROOT.iterdir() if (path / "SKILL.md").is_file())
CORE = SKILLS_ROOT / "learnweave"
EXTEND = SKILLS_ROOT / "learnweave-extend"
LINK = re.compile(r"\]\(([^)#<>\s]+)(?:#[^)]*)?\)")
IMPORT = re.compile(r"^\s*from (learnweave[\w.]*) import (\([^)]*\)|[^\n]+)", re.MULTILINE)
REQUEST = re.compile(r"\b([A-Z]\w+Request)\b")
by_name = pytest.mark.parametrize("skill", SKILLS, ids=lambda path: path.name)


def run(*arguments: str, cwd: Path = ROOT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - runs this repository's own files
        [sys.executable, *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
        cwd=cwd,
    )


def pytest_run(target: Path, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    # A private basetemp keeps the nested run away from the user-wide pytest temp directory.
    return run(
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        f"--basetemp={tmp_path}",
        f"--rootdir={target}",
        str(target),
        cwd=target,
    )


def skill_texts(skill: Path) -> list[tuple[Path, str]]:
    return [
        (path, path.read_text(encoding="utf-8"))
        for pattern in ("*.md", "*.py")
        for path in sorted(skill.rglob(pattern))
    ]


def public_names() -> set[str]:
    names = set(learnweave.__all__)
    for module in (ROOT / "src" / "learnweave").iterdir():
        if module.is_dir() and (module / "__init__.py").is_file():
            names |= set(importlib.import_module(f"learnweave.{module.name}").__all__)
    names |= set(importlib.import_module("learnweave.config").__all__)
    return names


def test_both_skills_exist_and_the_skills_cli_discovers_them() -> None:
    assert [path.name for path in SKILLS] == ["learnweave", "learnweave-extend"]
    config = json.loads((ROOT / "skills.sh.json").read_text(encoding="utf-8"))
    assert [(ROOT / path).resolve() for path in config["paths"]] == [SKILLS_ROOT.resolve()]


@by_name
def test_the_skill_follows_the_agent_skills_specification(skill: Path) -> None:
    properties = read_properties(skill)

    assert validate(skill) == []
    assert properties.name == skill.name
    assert properties.license == "Apache-2.0"
    assert properties.metadata["version"] == learnweave.__version__
    assert properties.description.startswith("Use this skill when")
    assert "Do not use it" in properties.description
    assert len((skill / "SKILL.md").read_text(encoding="utf-8").splitlines()) < 500


@by_name
def test_references_are_one_level_deep_linked_and_every_link_resolves(skill: Path) -> None:
    body = (skill / "SKILL.md").read_text(encoding="utf-8")
    references = sorted((skill / "references").iterdir())
    assert all(path.is_file() and path.suffix == ".md" for path in references)
    for path in references:
        assert f"](references/{path.name})" in body, f"SKILL.md never links {path.name}"
    for page in skill.rglob("*.md"):
        for target in LINK.findall(page.read_text(encoding="utf-8")):
            if "://" not in target:
                assert (page.parent / target).is_file(), f"{page.name} links to {target}"


@by_name
def test_every_bundled_script_and_asset_is_mentioned_by_the_skill(skill: Path) -> None:
    body = (skill / "SKILL.md").read_text(encoding="utf-8")
    bundled = [
        path
        for folder in ("scripts", "assets")
        if (skill / folder).is_dir()
        for path in (skill / folder).glob("*.py")
    ]
    assert bundled
    for path in bundled:
        assert f"{path.parent.name}/{path.name}" in body, f"SKILL.md never mentions {path.name}"


@by_name
def test_every_learnweave_import_names_a_public_export(skill: Path) -> None:
    problems, checked = [], 0
    for path, text in skill_texts(skill):
        for module_name, names in IMPORT.findall(text):
            module = importlib.import_module(module_name)
            exported = set(getattr(module, "__all__", ()))
            for name in re.findall(r"\w+", names):
                checked += 1
                if name not in exported:
                    problems.append(f"{path.name}: {module_name}.{name} is not a public export")
    assert problems == []
    assert checked > 20


def test_every_request_model_named_by_a_reference_exists() -> None:
    names = public_names()
    documented = {
        name for skill in SKILLS for _, text in skill_texts(skill) for name in REQUEST.findall(text)
    }
    assert len(documented) > 15
    assert sorted(documented - names) == []


@by_name
def test_the_evals_are_well_formed(skill: Path) -> None:
    evals = json.loads((skill / "evals" / "evals.json").read_text(encoding="utf-8"))

    assert evals["skill_name"] == skill.name
    cases = evals["evals"]
    assert len(cases) >= 3
    assert len({case["id"] for case in cases}) == len(cases)
    for case in cases:
        assert case["prompt"].strip()
        assert case["expected_output"].strip()
        assert len(case["assertions"]) >= 3
        for name in case["files"]:
            assert (skill / "evals" / name).is_file(), name


@by_name
def test_the_trigger_queries_are_balanced_and_split(skill: Path) -> None:
    data = json.loads((skill / "evals" / "trigger_queries.json").read_text(encoding="utf-8"))
    queries = data["queries"]

    assert data["skill_name"] == skill.name
    assert len(queries) == 20
    assert len({item["query"] for item in queries}) == 20
    assert sum(item["should_trigger"] for item in queries) == 10
    for split, size in (("train", 12), ("validation", 8)):
        chosen = [item for item in queries if item["split"] == split]
        assert len(chosen) == size
        assert {item["should_trigger"] for item in chosen} == {True, False}


def test_no_query_should_trigger_both_skills() -> None:
    triggering = [
        {
            item["query"]
            for item in json.loads(
                (skill / "evals" / "trigger_queries.json").read_text(encoding="utf-8")
            )["queries"]
            if item["should_trigger"]
        }
        for skill in SKILLS
    ]
    assert set.intersection(*triggering) == set()


def test_verify_setup_passes_with_warnings_as_errors() -> None:
    result = run("-W", "error", str(CORE / "scripts" / "verify_setup.py"))

    assert result.returncode == 0, result.stdout + result.stderr
    assert "FAIL" not in result.stdout


def test_verify_setup_reports_json() -> None:
    result = run(str(CORE / "scripts" / "verify_setup.py"), "--json")

    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["ok"] is True
    assert report["checks"]
    assert all(check["status"] in {"PASS", "INFO"} for check in report["checks"])


def test_verify_setup_requires_the_package_dependency_ranges() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    expected = {}
    for requirement in project["dependencies"]:
        match = re.fullmatch(r"([\w-]+)>=([\d.]+),<([\d.]+)", requirement)
        assert match, requirement
        name, lowest, below = match.groups()
        expected[name] = (
            tuple(int(part) for part in lowest.split(".")),
            tuple(int(part) for part in below.split(".")),
        )
    sys.path.insert(0, str(CORE / "scripts"))
    try:
        verify_setup = importlib.import_module("verify_setup")
    finally:
        sys.path.remove(str(CORE / "scripts"))
    assert expected == verify_setup.REQUIRED
    assert (
        tuple(int(part) for part in learnweave.__version__.split(".")[:2])
        == verify_setup.SKILL_RELEASE
    )


@pytest.mark.parametrize("skill", [CORE, EXTEND], ids=lambda path: path.name)
def test_the_bundled_templates_pass_their_tests(skill: Path, tmp_path: Path) -> None:
    result = pytest_run(skill / "assets", tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr


BROKEN_REPOSITORY = """
from learnweave.repositories import InMemoryRepository


class OneByOne(InMemoryRepository):
    async def commit(self, operations):
        for operation in operations:
            await super().commit([operation])


def factory():
    return OneByOne()


def not_a_repository():
    return object()
"""


def check_repository(*arguments: str) -> subprocess.CompletedProcess[str]:
    return run(str(EXTEND / "scripts" / "check_repository.py"), *arguments, "--json")


def test_check_repository_passes_the_template() -> None:
    result = check_repository("repository_template:factory", "--path", str(EXTEND / "assets"))

    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["ok"] is True
    assert len(report["checks"]) > 10
    assert {check["status"] for check in report["checks"]} == {"PASS"}


def test_check_repository_names_the_broken_promise(tmp_path: Path) -> None:
    (tmp_path / "broken_store.py").write_text(BROKEN_REPOSITORY, encoding="utf-8")

    result = check_repository("broken_store:factory", "--path", str(tmp_path))

    assert result.returncode == 1, result.stdout + result.stderr
    failed = [c["promise"] for c in json.loads(result.stdout)["checks"] if c["status"] == "FAIL"]
    assert failed == ["commit_is_atomic"]


@pytest.mark.parametrize("target", ["broken_store:not_a_repository", "missing_module:factory"])
def test_check_repository_refuses_an_unusable_factory(tmp_path: Path, target: str) -> None:
    (tmp_path / "broken_store.py").write_text(BROKEN_REPOSITORY, encoding="utf-8")

    result = check_repository(target, "--path", str(tmp_path))

    assert result.returncode == 2, result.stdout + result.stderr
    assert json.loads(result.stdout)["ok"] is False
