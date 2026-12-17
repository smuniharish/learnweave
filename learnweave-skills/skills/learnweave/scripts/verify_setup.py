"""Check that LearnWeave is installed and works in this Python environment.

Runs offline, never contacts a model endpoint and changes nothing outside a
temporary directory. Prints one PASS, FAIL or INFO line per check:

    python scripts/verify_setup.py         # every check
    python scripts/verify_setup.py --json  # one JSON object on stdout

Exit codes: 0 every check passed, 1 a check failed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import re
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from learnweave.experiences import ExperienceInput

REQUIRED = {
    "httpx": ((0, 29, 0), (1,)),
    "pydantic": ((2, 14, 4), (3,)),
    "retrievalloom": ((1, 1, 0), (2,)),
}
SKILL_RELEASE = (0, 2)
MODEL_VARIABLES = ("LEARNWEAVE_LLM_BASE_URL", "LEARNWEAVE_LLM_MODEL")
START = datetime(2026, 1, 5, 8, 0, tzinfo=UTC)
NOW = START + timedelta(days=2)
CONTEXT = {"error_code": 503, "service": "payments-api"}

failures: list[str] = []
results: list[dict[str, str]] = []
as_json = False


def emit(status: str, message: str) -> None:
    results.append({"status": status, "message": message})
    if not as_json:
        print(f"{status}  {message}")


def report(passed: bool, message: str) -> bool:
    emit("PASS" if passed else "FAIL", message)
    if not passed:
        failures.append(message)
    return passed


def installed(distribution: str) -> str | None:
    try:
        return metadata.version(distribution)
    except metadata.PackageNotFoundError:
        return None


def release(version: str) -> tuple[int, ...]:
    """The numeric release of a version string: "1.2.12rc1" -> (1, 2, 12)."""
    numbers = []
    for part in version.split(".")[:3]:
        digits = re.match(r"\d+", part)
        numbers.append(int(digits.group()) if digits else 0)
    return tuple(numbers)


def dotted(version: tuple[int, ...]) -> str:
    return ".".join(map(str, version))


def check_environment() -> bool:
    report(
        (3, 12) <= sys.version_info[:2] < (3, 15),
        f"Python {platform.python_version()} (3.12 to 3.14 supported)",
    )
    version = installed("learnweave")
    if version is None:
        return report(False, "learnweave is not installed: pip install learnweave")
    report(
        release(version)[:2] == SKILL_RELEASE,
        f"learnweave {version} ({dotted(SKILL_RELEASE)}.x expected by this skill)",
    )
    for distribution, (lowest, below) in REQUIRED.items():
        found = installed(distribution)
        report(
            found is not None and lowest <= release(found) < below,
            f"{distribution} {found or 'is not installed'} "
            f"(>={dotted(lowest)},<{dotted(below)} required)",
        )
    configured = all(os.environ.get(name) for name in MODEL_VARIABLES)
    emit(
        "INFO",
        "model endpoint configured through LEARNWEAVE_LLM_* (not contacted by this check)"
        if configured
        else "no model endpoint configured; every operation uses its deterministic path",
    )
    return not failures


def attempt(index: int) -> ExperienceInput:
    from learnweave.core import Provenance, SourceKind
    from learnweave.experiences import ExperienceInput, ExperienceType, OutcomeInput, OutcomeStatus

    return ExperienceInput(
        type=ExperienceType.RECOVERY,
        categories=frozenset({"recovery"}),
        description=f"Recovered from HTTP 503 on the payments API (run {index})",
        occurred_at=START + timedelta(hours=index),
        context=CONTEXT,
        provenance=Provenance(source_id=f"agent-{index % 3}", source_kind=SourceKind.AGENT),
        external_id=f"run-{index}",
        steps=("wait for 2 seconds", "retry with exponential backoff", "verify the health check"),
        outcome=OutcomeInput(
            status=OutcomeStatus.SUCCESS if index != 3 else OutcomeStatus.FAILURE,
            evaluator="http-monitor",
            provenance=Provenance(source_id="http-monitor", source_kind=SourceKind.TOOL),
        ),
    )


async def check_learning_flow() -> None:
    from learnweave import Components, LearnWeave, LearnWeaveConfig, Scope
    from learnweave.config import StorageConfig
    from learnweave.consumption import ExclusionReason, RetrieveKnowledgeRequest
    from learnweave.evaluation import RecordUsageRequest
    from learnweave.experiences import (
        DeleteExperiencesRequest,
        DeletionReason,
        ExternalReference,
        IngestExperiencesRequest,
    )
    from learnweave.governance import ReviewDecision, ReviewKnowledgeRequest, ReviewQueueRequest
    from learnweave.knowledge import GetKnowledgeRequest, KnowledgeStatus, UsageOutcome
    from learnweave.orchestration import RunLearningRequest, RunStatus

    scope = Scope(tenant_id="verify-setup", namespace="ops")
    components = Components(clock=lambda: NOW)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        config = LearnWeaveConfig(storage=StorageConfig(path=Path(folder) / "learnweave.db"))
        async with LearnWeave(config, components=components) as lw:
            ingested = await lw.experiences.ingest(
                IngestExperiencesRequest(
                    scope=scope, experiences=tuple(attempt(i) for i in range(12))
                )
            )
            run = await lw.learning.run(RunLearningRequest(scope=scope))
            report(
                ingested.created == 12 and run.status is RunStatus.COMPLETED,
                f"ingested {ingested.created} experiences; learning run {run.status.value}",
            )

            queue = await lw.governance.review_queue(ReviewQueueRequest(scope=scope))
            if not report(bool(queue), f"{len(queue)} knowledge artifact(s) awaiting review"):
                return
            candidate = queue[0]
            active = await lw.governance.review(
                ReviewKnowledgeRequest(
                    scope=scope,
                    artifact_id=candidate.id,
                    expected_version=candidate.version,
                    decision=ReviewDecision.APPROVE,
                    principal="verify-setup-reviewer",
                    reason="setup check",
                )
            )
            report(
                active.status is KnowledgeStatus.ACTIVE,
                f"human review activated the knowledge (version {active.version})",
            )

            found = await lw.knowledge.retrieve(
                RetrieveKnowledgeRequest(scope=scope, query="recover from 503", context=CONTEXT)
            )
            bare = await lw.knowledge.retrieve(
                RetrieveKnowledgeRequest(scope=scope, query="recover from 503")
            )
            report(
                [item.artifact.id for item in found.items] == [active.id]
                and not bare.items
                and {exclusion.reason for exclusion in bare.excluded}
                == {ExclusionReason.UNKNOWN_APPLICABILITY}
                and bool(bare.warnings),
                "retrieval qualifies knowledge with context and excludes it, with a warning, "
                "without context",
            )

            usage = await lw.evaluation.record_usage(
                RecordUsageRequest(
                    scope=scope,
                    artifact_id=active.id,
                    artifact_version=active.version,
                    consumer="verify-setup",
                    outcome=UsageOutcome.SUCCESS,
                )
            )
            report(
                usage.usage.artifact_version == active.version,
                "usage recorded against the current knowledge version",
            )

            impact = await lw.experiences.delete(
                DeleteExperiencesRequest(
                    scope=scope,
                    external_refs=frozenset(
                        {ExternalReference(source_id="agent-0", external_id="run-0")}
                    ),
                    reason=DeletionReason.INCORRECT_DATA,
                )
            )
            report(
                len(impact.deleted) == 1 and bool(impact.affected_patterns),
                f"deletion by external reference removed 1 experience and reassessed "
                f"{len(impact.affected_patterns)} pattern(s)",
            )

        async with LearnWeave(config, components=components) as reopened:
            stored = await reopened.knowledge.get(
                GetKnowledgeRequest(scope=scope, artifact_id=active.id)
            )
            report(stored.id == active.id, "SQLite storage kept the knowledge across a restart")


def main() -> int:
    global as_json
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--json", action="store_true", help="Print one JSON object to stdout.")
    as_json = parser.parse_args().json
    if check_environment():
        try:
            asyncio.run(check_learning_flow())
        except Exception as error:  # report the failing check, then the summary
            report(False, f"learning flow: {type(error).__name__}: {error}")
    summary = "All checks passed." if not failures else f"{len(failures)} check(s) failed."
    if as_json:
        print(json.dumps({"ok": not failures, "summary": summary, "checks": results}, indent=2))
    else:
        print(summary)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
