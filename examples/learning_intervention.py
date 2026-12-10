"""Learning intervention: tutoring effectiveness learned and then measured in use.

A school network records synthetic tutoring sessions for anonymous learner
cohorts; no real learners or grades are involved. Cohorts that received
spaced retrieval practice reached the mastery target far more often than
cohorts that re-read their notes. After review, teachers apply the knowledge
to new cohorts, and other cohorts deliberately continue as before. Usage
records for both form a comparison baseline, so LearnWeave can measure the
operational effectiveness of the knowledge separately from its evidence.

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
from learnweave.evaluation import EffectivenessRequest, EvaluateLearningRequest, RecordUsageRequest
from learnweave.experiences import (
    ExperienceInput,
    ExperienceType,
    IngestExperiencesRequest,
    Metric,
    OutcomeInput,
    OutcomeStatus,
)
from learnweave.governance import ReviewDecision, ReviewKnowledgeRequest, ReviewQueueRequest
from learnweave.knowledge import KnowledgeStatus, KnowledgeType, UsageOutcome
from learnweave.orchestration import RunLearningRequest

SCOPE = Scope(tenant_id="example-school-network", namespace="maths-tutoring")
START = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)
NOW = START + timedelta(days=60)
SCHOOLS = ("school-north", "school-east", "school-west")
# Share of each synthetic cohort reaching the mastery target (0.7 counts as success).
MASTERY = {
    "spaced-retrieval-practice": (0.82, 0.76, 0.91, 0.74, 0.88, 0.79, 0.85, 0.72, 0.9, 0.81, 0.64),
    "re-reading-notes": (0.52, 0.71, 0.48, 0.61, 0.55, 0.43, 0.66, 0.58, 0.74, 0.5, 0.57),
}
QUERY = "which tutoring approach helps a cohort reach mastery"
# Later cohorts: (applied the knowledge, reached mastery).
LATER_COHORTS = (
    *((True, ok) for ok in (True, True, False, True, True, True, True, False, True, True)),
    *((False, ok) for ok in (False, True, False, False, True, False, True, False, False, True)),
)


def session(index: int, approach: str, mastery: float) -> ExperienceInput:
    """Six weeks of tutoring for one synthetic cohort; two terms reuse the same shares."""
    school = SCHOOLS[index % len(SCHOOLS)]
    return ExperienceInput(
        type=ExperienceType.EXPERIMENT,
        categories=frozenset({"tutoring"}),
        description=f"Six-week algebra tutoring block for cohort {index} at {school}",
        occurred_at=START + timedelta(days=2 * index, hours=1 if approach[0] == "r" else 0),
        context={"approach": approach, "subject": "algebra"},
        provenance=Provenance(source_id=f"{school}-tutor-lead", source_kind=SourceKind.HUMAN),
        external_id=f"cohort-{approach}-{index}",
        outcome=OutcomeInput(
            status=OutcomeStatus.SUCCESS if mastery >= 0.7 else OutcomeStatus.FAILURE,
            evaluator="end-of-unit-assessment",
            provenance=Provenance(
                source_id="end-of-unit-assessment", source_kind=SourceKind.APPLICATION
            ),
            metrics=(Metric(name="mastery_share", value=mastery),),
        ),
    )


def sessions() -> tuple[ExperienceInput, ...]:
    return tuple(
        session(index, approach, mastery)
        for approach, shares in MASTERY.items()
        for index, mastery in enumerate(shares * 2)
    )


async def main() -> None:
    config = LearnWeaveConfig(skills=SkillsConfig(enabled=False))
    async with LearnWeave(config, components=Components(clock=lambda: NOW)) as lw:
        await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=sessions()))
        await lw.learning.run(RunLearningRequest(scope=SCOPE))

        queue = await lw.governance.review_queue(ReviewQueueRequest(scope=SCOPE))
        pending = next(
            a
            for a in queue
            if a.representation.get("polarity") == "success"
            and any(c.value == "spaced-retrieval-practice" for c in a.conditions)
        )
        print(f"learned [{pending.knowledge_type.value}]: {pending.claim}")
        assert pending.knowledge_type is KnowledgeType.STRATEGIC, "an approach is strategic"
        active = await lw.governance.review(
            ReviewKnowledgeRequest(
                scope=SCOPE,
                artifact_id=pending.id,
                expected_version=pending.version,
                decision=ReviewDecision.APPROVE,
                principal="curriculum-lead",
                reason="consistent with the retrieval-practice literature",
            )
        )
        assert active.status is KnowledgeStatus.ACTIVE

        found = await lw.knowledge.retrieve(
            RetrieveKnowledgeRequest(
                scope=SCOPE,
                query=QUERY,
                context={"approach": "spaced-retrieval-practice", "subject": "algebra"},
            )
        )
        assert any(item.artifact.id == active.id for item in found.items)
        print(f"a teacher retrieves it: {found.items[0].artifact.claim[:70]}...")

        for number, (applied, mastered) in enumerate(LATER_COHORTS):
            await lw.evaluation.record_usage(
                RecordUsageRequest(
                    scope=SCOPE,
                    artifact_id=active.id,
                    artifact_version=active.version,
                    consumer=f"teacher-{number % 5}",
                    applied=applied,
                    outcome=UsageOutcome.SUCCESS if mastered else UsageOutcome.FAILURE,
                    context={"cohort": f"spring-{number}"},
                    occurred_at=NOW,
                )
            )
        effect = await lw.evaluation.effectiveness(
            EffectivenessRequest(scope=SCOPE, artifact_id=active.id)
        )
        assert effect.applied_success_rate is not None
        assert effect.baseline_success_rate is not None
        assert effect.lift is not None
        print(
            f"applied to {effect.applied} cohorts: {effect.applied_success_rate:.0%} mastery; "
            f"{effect.baseline} baseline cohorts: {effect.baseline_success_rate:.0%}"
        )
        print(f"  lift {effect.lift:+.0%} (confidence {effect.lift_confidence:.2f})")
        assert effect.sufficient
        assert effect.applied_success_rate == 0.8
        assert effect.baseline_success_rate == 0.4
        assert effect.lift > 0

        health = await lw.evaluation.evaluate(EvaluateLearningRequest(scope=SCOPE))
        print(
            f"learning health: knowledge {health.knowledge_by_status}, "
            f"underperforming {list(health.underperforming)}, mean lift {health.mean_lift}"
        )
        assert active.id not in health.underperforming
        assert health.mean_lift == effect.lift


if __name__ == "__main__":
    asyncio.run(main())
