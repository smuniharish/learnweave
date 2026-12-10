"""Defect resolution: CI test-failure fixes become reviewed engineering knowledge.

A flaky integration test in the orders service fails intermittently in CI.
Engineers tried two remedies: isolating the shared database fixture per test,
and adding automatic retries. LearnWeave learns which remedy actually resolves
the defect. One resolution was mis-recorded as a failure because an unrelated
runner outage broke the verification build; it is corrected without altering
the original record, and the correction is what learning uses.

Illustrative only: the data is synthetic and the scenario demonstrates
LearnWeave's behaviour; it is not operational, medical, financial or
safety guidance.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from learnweave import Components, LearnWeave, LearnWeaveConfig, Scope
from learnweave.config import SkillsConfig
from learnweave.consumption import RetrieveKnowledgeRequest
from learnweave.core import Provenance, SourceKind
from learnweave.experiences import (
    CorrectExperienceRequest,
    ExperienceInput,
    ExperienceType,
    IngestExperiencesRequest,
    ListExperiencesRequest,
    OutcomeInput,
    OutcomeStatus,
)
from learnweave.governance import ReviewDecision, ReviewKnowledgeRequest, ReviewQueueRequest
from learnweave.intelligence import DiscoverPatternsRequest, ListPatternsRequest, PatternType
from learnweave.knowledge import KnowledgeStatus, KnowledgeType
from learnweave.learning import SynthesizeKnowledgeRequest

SCOPE = Scope(tenant_id="acme", namespace="orders-engineering")
START = datetime(2026, 2, 2, 9, 0, tzinfo=UTC)
NOW = START + timedelta(days=10)
CONTEXT = {"error": "flaky-integration-test", "suite": "orders-service"}
ISOLATE = (
    "give each test its own database schema",
    "reset shared clock and cache fixtures in teardown",
    "rerun the suite 20 times to confirm stability",
)
RETRY = ("mark the test with automatic retries", "rerun the suite 20 times to confirm stability")
MISRECORDED = "defect-iso-4"


def fix(index: int, steps: tuple[str, ...], status: OutcomeStatus, label: str) -> ExperienceInput:
    """One engineer's attempt to resolve the flaky test."""
    return ExperienceInput(
        type=ExperienceType.RECOVERY,
        categories=frozenset({"ci", "defect"}),
        description=f"Attempted to fix the flaky checkout test ({label} attempt {index})",
        occurred_at=START + timedelta(hours=7 * index + (0 if label == "iso" else 3)),
        context=CONTEXT,
        provenance=Provenance(source_id=f"engineer-{index % 4}", source_kind=SourceKind.HUMAN),
        external_id=f"defect-{label}-{index}",
        steps=steps,
        outcome=OutcomeInput(
            status=status,
            evaluator="ci-stability-check",
            provenance=Provenance(source_id="ci-stability-check", source_kind=SourceKind.TOOL),
        ),
    )


def attempts() -> tuple[ExperienceInput, ...]:
    isolation = tuple(
        fix(
            i,
            ISOLATE,
            OutcomeStatus.FAILURE if f"defect-iso-{i}" == MISRECORDED else OutcomeStatus.SUCCESS,
            "iso",
        )
        for i in range(10)
    )
    retries = tuple(
        fix(i, RETRY, OutcomeStatus.SUCCESS if i in {2, 6} else OutcomeStatus.FAILURE, "retry")
        for i in range(8)
    )
    return isolation + retries


async def main() -> None:
    config = LearnWeaveConfig(skills=SkillsConfig(enabled=False))
    async with LearnWeave(config, components=Components(clock=lambda: NOW)) as lw:
        ingested = await lw.experiences.ingest(
            IngestExperiencesRequest(scope=SCOPE, experiences=attempts())
        )
        print(f"ingested {ingested.created} defect-resolution attempts")
        assert ingested.created == 18

        current = await lw.experiences.list(ListExperiencesRequest(scope=SCOPE))
        wrong = next(view for view in current if view.experience.external_id == MISRECORDED)
        replacement = fix(4, ISOLATE, OutcomeStatus.SUCCESS, "iso").model_copy(
            update={"external_id": f"{MISRECORDED}-corrected"}
        )
        corrected = await lw.experiences.correct(
            CorrectExperienceRequest(
                scope=SCOPE,
                experience_id=wrong.experience.id,
                replacement=replacement,
                reason="the verification build failed on a runner outage, not on the test",
            )
        )
        assert corrected.outcome is not None
        print(f"corrected {MISRECORDED}: now {corrected.outcome.status.value}")
        assert corrected.experience.corrects == wrong.experience.id
        assert corrected.outcome.status is OutcomeStatus.SUCCESS
        history = await lw.experiences.list(
            ListExperiencesRequest(scope=SCOPE, include_corrected=True)
        )
        assert len(history) == len(current) + 1, "the original record is kept"

        discovery = await lw.patterns.discover(DiscoverPatternsRequest(scope=SCOPE))
        print(f"analysed {discovery.analysed_experiences} current experiences")
        assert discovery.analysed_experiences == 18, "the corrected original is not analysed"
        patterns = await lw.patterns.list(ListPatternsRequest(scope=SCOPE))
        for pattern in patterns:
            print(f"pattern [{pattern.type.value}/{pattern.status.value}]: {pattern.claim}")
        recovery = next(p for p in patterns if p.type is PatternType.RECOVERY)
        assert recovery.representation["steps"] == list(ISOLATE)
        assert recovery.support.matches == 10, "the corrected success counts"
        assert any(
            p.type is PatternType.FAILURE and p.representation.get("steps") == list(RETRY)
            for p in patterns
        ), "retries are learned as a failing remedy"

        synthesis = await lw.learning.synthesize(SynthesizeKnowledgeRequest(scope=SCOPE))
        print(f"synthesized {len(synthesis.created)} knowledge artifact(s)")
        assert synthesis.created

        queue = await lw.governance.review_queue(ReviewQueueRequest(scope=SCOPE))
        pending = next(a for a in queue if a.knowledge_type is KnowledgeType.PROCEDURAL)
        print(f"awaiting review: {pending.claim}")
        assert pending.status is KnowledgeStatus.PENDING_REVIEW
        active = await lw.governance.review(
            ReviewKnowledgeRequest(
                scope=SCOPE,
                artifact_id=pending.id,
                expected_version=pending.version,
                decision=ReviewDecision.APPROVE,
                principal="staff-engineer",
                reason="matches the post-incident review of the flaky checkout test",
            )
        )
        print(f"after review: {active.status.value}, version {active.version}")
        assert active.status is KnowledgeStatus.ACTIVE

        found = await lw.knowledge.retrieve(
            RetrieveKnowledgeRequest(
                scope=SCOPE, query="how to fix a flaky integration test", context=CONTEXT
            )
        )
        for item in found.items:
            print(f"engineer retrieves: {item.artifact.representation.get('steps')}")
        assert any(item.artifact.id == active.id for item in found.items)


if __name__ == "__main__":
    asyncio.run(main())
