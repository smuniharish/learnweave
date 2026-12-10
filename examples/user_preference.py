"""User preference: learned, governed knowledge that is not a skill.

Repeated feedback from one customer becomes preference knowledge that agents
can retrieve for that customer. Each statement is recorded as a verified,
first-person observation: the customer is the authority on their own
preference. Without that, the pattern stays unverified and is not proposed. Preferences describe what someone wants, not
how to do something, so skill eligibility reports why it is not a skill.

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
    ObservationCategory,
    ObservationInput,
    VerificationStatus,
)
from learnweave.governance import ReviewDecision, ReviewKnowledgeRequest, ReviewQueueRequest
from learnweave.knowledge import KnowledgeType
from learnweave.orchestration import RunLearningRequest
from learnweave.skills import ListOpportunitiesRequest, SkillEligibilityRequest

SCOPE = Scope(tenant_id="acme", namespace="assistant")
START = datetime(2026, 4, 1, 9, 0, tzinfo=UTC)
NOW = START + timedelta(days=14)
CHANNELS = ("chat", "email", "survey")


def feedback(index: int, preference: str) -> ExperienceInput:
    channel = CHANNELS[index % len(CHANNELS)]
    return ExperienceInput(
        type=ExperienceType.FEEDBACK,
        categories=frozenset({"preference"}),
        description=f"Customer feedback received via {channel}",
        occurred_at=START + timedelta(days=index),
        context={"preference": preference},
        actor_ref="customer-42",
        provenance=Provenance(source_id=f"feedback-{channel}", source_kind=SourceKind.HUMAN),
        observations=(
            ObservationInput(
                category=ObservationCategory.FEEDBACK,
                description=f"The customer stated they prefer {preference}",
                values={"preference": preference},
                verification=VerificationStatus.VERIFIED,
            ),
        ),
        external_id=f"feedback-{index}",
    )


async def main() -> None:
    # Skill management is off, but eligibility is still assessed and opportunities retained.
    config = LearnWeaveConfig(skills=SkillsConfig(enabled=False))
    async with LearnWeave(config, components=Components(clock=lambda: NOW)) as lw:
        statements = [feedback(i, "short bullet-point answers") for i in range(12)]
        statements.append(feedback(12, "detailed explanations"))
        await lw.experiences.ingest(
            IngestExperiencesRequest(scope=SCOPE, experiences=tuple(statements))
        )
        await lw.learning.run(RunLearningRequest(scope=SCOPE))

        queue = await lw.governance.review_queue(ReviewQueueRequest(scope=SCOPE))
        pending = next(a for a in queue if a.knowledge_type is KnowledgeType.PREFERENCE)
        print(f"learned: {pending.claim}")
        active = await lw.governance.review(
            ReviewKnowledgeRequest(
                scope=SCOPE,
                artifact_id=pending.id,
                expected_version=pending.version,
                decision=ReviewDecision.APPROVE,
                principal="account-manager",
                reason="confirmed with the customer",
            )
        )
        print(
            f"status: {active.status.value}, conditions: {[c.describe() for c in active.conditions]}"
        )

        found = await lw.knowledge.retrieve(
            RetrieveKnowledgeRequest(
                scope=SCOPE,
                query="how does the customer prefer answers",
                context={"actor": "customer-42"},
            )
        )
        print(f"retrieved for customer-42: {len(found.items)} item(s)")
        other = await lw.knowledge.retrieve(
            RetrieveKnowledgeRequest(
                scope=SCOPE,
                query="how does the customer prefer answers",
                context={"actor": "customer-7"},
            )
        )
        print(
            f"retrieved for customer-7: {len(other.items)} item(s) ({other.excluded[0].reason.value})"
        )

        eligibility = await lw.skills.eligibility(
            SkillEligibilityRequest(scope=SCOPE, artifact_id=active.id)
        )
        print(f"skill eligible: {eligibility.eligible}")
        for reason in eligibility.unmet:
            print(f"  unmet: {reason}")
        for opportunity in await lw.skills.opportunities(ListOpportunitiesRequest(scope=SCOPE)):
            print(f"skill opportunity recorded as: {opportunity.state.value}")


if __name__ == "__main__":
    asyncio.run(main())
