"""Tool reliability: a recurring failure pattern becomes knowledge, not a skill.

Agents call two geocoding tools. Calls to ``geocoder-a`` fail far more often,
so LearnWeave learns a tool-reliability warning. Agents can retrieve it before
choosing a tool, but a warning has no reusable procedure, so it is not a skill.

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
    ExperienceInput,
    ExperienceType,
    IngestExperiencesRequest,
    OutcomeInput,
    OutcomeStatus,
)
from learnweave.governance import ReviewDecision, ReviewKnowledgeRequest, ReviewQueueRequest
from learnweave.knowledge import KnowledgeType
from learnweave.orchestration import RunLearningRequest
from learnweave.skills import SkillEligibilityRequest

SCOPE = Scope(tenant_id="acme", namespace="logistics-agents")
START = datetime(2026, 5, 4, 8, 0, tzinfo=UTC)
NOW = START + timedelta(days=2)


def call(index: int, tool: str, *, ok: bool) -> ExperienceInput:
    return ExperienceInput(
        type=ExperienceType.EXECUTION,
        categories=frozenset({"geocoding"}),
        description=f"Geocoded a delivery address with {tool}",
        occurred_at=START + timedelta(hours=index),
        context={"tool": tool, "region": "eu"},
        provenance=Provenance(source_id=f"agent-{index % 3}", source_kind=SourceKind.AGENT),
        external_id=f"call-{tool}-{index}",
        outcome=OutcomeInput(
            status=OutcomeStatus.SUCCESS if ok else OutcomeStatus.FAILURE,
            evaluator="address-validator",
            provenance=Provenance(source_id="address-validator", source_kind=SourceKind.TOOL),
        ),
    )


def calls() -> tuple[ExperienceInput, ...]:
    """geocoder-a fails 9 of 15 calls, geocoder-b 1 of 15."""
    unreliable = [call(i, "geocoder-a", ok=i % 5 in {0, 3}) for i in range(15)]
    reliable = [call(i, "geocoder-b", ok=i != 7) for i in range(15)]
    return (*unreliable, *reliable)


async def main() -> None:
    config = LearnWeaveConfig(skills=SkillsConfig(enabled=False))
    async with LearnWeave(config, components=Components(clock=lambda: NOW)) as lw:
        await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=calls()))
        await lw.learning.run(RunLearningRequest(scope=SCOPE))

        queue = await lw.governance.review_queue(ReviewQueueRequest(scope=SCOPE))
        warning = next(a for a in queue if a.knowledge_type is KnowledgeType.TOOL)
        print(
            f"learned ({warning.knowledge_type.value}, risk {warning.risk.value}): {warning.claim}"
        )
        active = await lw.governance.review(
            ReviewKnowledgeRequest(
                scope=SCOPE,
                artifact_id=warning.id,
                expected_version=warning.version,
                decision=ReviewDecision.APPROVE,
                principal="platform-owner",
                reason="matches the vendor status history",
            )
        )

        found = await lw.knowledge.retrieve(
            RetrieveKnowledgeRequest(
                scope=SCOPE,
                query="is geocoder-a reliable",
                context={"tool": "geocoder-a", "region": "eu"},
            )
        )
        print(f"retrieved before calling geocoder-a: {[i.artifact.id for i in found.items]}")

        eligibility = await lw.skills.eligibility(
            SkillEligibilityRequest(scope=SCOPE, artifact_id=active.id)
        )
        print(f"skill eligible: {eligibility.eligible}")
        for reason in eligibility.unmet:
            print(f"  unmet: {reason}")


if __name__ == "__main__":
    asyncio.run(main())
