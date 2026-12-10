"""Design validation: fatigue tests and failure analysis of a mounting bracket.

An engineering team validates a pump mounting bracket. Revision A, with a
1 mm fillet radius at the base, cracks early in fatigue tests; failure
analysis traces the cracks to the stress concentration at the fillet.
Revision B enlarges the fillet radius to 6 mm and survives the target load
cycles. The test results become a pattern, but too few to act on alone; two
independent test rigs then record controlled experiments with statistics,
which lifts the evidence enough for a design authority to approve it.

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
from learnweave.evidence import (
    AssessEvidenceRequest,
    EvidenceInput,
    EvidenceType,
    RecordEvidenceRequest,
    Statistic,
)
from learnweave.experiences import (
    EvaluationMethod,
    ExperienceInput,
    ExperienceType,
    IngestExperiencesRequest,
    Metric,
    ObservationCategory,
    ObservationInput,
    OutcomeInput,
    OutcomeStatus,
    VerificationStatus,
)
from learnweave.governance import ReviewDecision, ReviewKnowledgeRequest
from learnweave.knowledge import (
    GetKnowledgeRequest,
    KnowledgeStatus,
    ListKnowledgeRequest,
)
from learnweave.orchestration import RunLearningRequest

SCOPE = Scope(tenant_id="acme-pumps", namespace="bracket-validation")
START = datetime(2026, 4, 13, 8, 0, tzinfo=UTC)
NOW = START + timedelta(days=30)
TARGET_CYCLES = 2_000_000
# Cycles to first crack per test specimen; TARGET_CYCLES means it ran out without cracking.
CYCLES = {
    "rev-a-1mm-fillet": (
        410_000,
        655_000,
        380_000,
        520_000,
        470_000,
        2_000_000,
        610_000,
        445_000,
        590_000,
        505_000,
        430_000,
        560_000,
    ),
    "rev-b-6mm-fillet": (2_000_000,) * 5 + (1_720_000,) + (2_000_000,) * 6,
}
CONTEXT = {"design": "rev-b-6mm-fillet", "load_case": "pump-vibration-60hz"}
QUERY = "which bracket design survives the fatigue target"


def fatigue_test(index: int, design: str, cycles: int) -> ExperienceInput:
    """One specimen on a servo-hydraulic fatigue rig."""
    cracked = cycles < TARGET_CYCLES
    return ExperienceInput(
        type=ExperienceType.EXPERIMENT,
        categories=frozenset({"fatigue_test"}),
        description=f"Fatigue test of bracket {design}, specimen {index}",
        occurred_at=START + timedelta(hours=7 * index + (0 if design.startswith("rev-a") else 3)),
        context={"design": design, "load_case": "pump-vibration-60hz"},
        provenance=Provenance(
            source_id=f"fatigue-rig-{index % 3}", source_kind=SourceKind.EQUIPMENT
        ),
        external_id=f"specimen-{design}-{index}",
        observations=(
            (
                ObservationInput(
                    category=ObservationCategory.ERROR,
                    description="Crack initiated at the base fillet; beach marks show fatigue "
                    "growth from the stress concentration",
                    values={"crack_origin": "base-fillet"},
                    verification=VerificationStatus.VERIFIED,
                ),
            )
            if cracked
            else ()
        ),
        outcome=OutcomeInput(
            status=OutcomeStatus.FAILURE if cracked else OutcomeStatus.SUCCESS,
            evaluator="test-engineer",
            method=EvaluationMethod.HUMAN,
            provenance=Provenance(source_id="test-engineer", source_kind=SourceKind.HUMAN),
            metrics=(Metric(name="cycles_to_crack", value=cycles, unit="cycles"),),
        ),
    )


def fatigue_tests() -> tuple[ExperienceInput, ...]:
    return tuple(
        fatigue_test(index, design, cycles)
        for design, results in CYCLES.items()
        for index, cycles in enumerate(results)
    )


def rig_experiments(artifact_id: str) -> tuple[EvidenceInput, ...]:
    """Controlled A/B experiments on two independent test rigs."""
    return tuple(
        EvidenceInput(
            type=EvidenceType.EXPERIMENT,
            subject_ids=(artifact_id,),
            summary=f"{rig}: {survived} of 12 rev-b specimens reached 2M cycles, "
            f"against {baseline} of 12 rev-a specimens at the same load",
            provenance=Provenance(source_id=rig, source_kind=SourceKind.EQUIPMENT),
            source_credibility=0.9,
            verification=VerificationStatus.VERIFIED,
            reproducible=True,
            observed_at=NOW - timedelta(days=2),
            context=CONTEXT,
            statistic=Statistic(
                sample_size=12, successes=survived, baseline_size=12, baseline_successes=baseline
            ),
        )
        for rig, survived, baseline in (("materials-lab-rig", 12, 2), ("supplier-test-rig", 11, 1))
    )


async def main() -> None:
    config = LearnWeaveConfig(skills=SkillsConfig(enabled=False))
    async with LearnWeave(config, components=Components(clock=lambda: NOW)) as lw:
        await lw.experiences.ingest(
            IngestExperiencesRequest(scope=SCOPE, experiences=fatigue_tests())
        )
        await lw.learning.run(RunLearningRequest(scope=SCOPE))

        knowledge = await lw.knowledge.list(ListKnowledgeRequest(scope=SCOPE))
        for artifact in knowledge:
            print(
                f"learned [{artifact.knowledge_type.value}/{artifact.status.value}]: {artifact.claim}"
            )
        design = next(
            a
            for a in knowledge
            if a.representation.get("polarity") == "success"
            and any(c.value == "rev-b-6mm-fillet" for c in a.conditions)
        )
        print(f"  not yet reviewable: {design.status_reason}")
        assert design.status is KnowledgeStatus.ASSESSED, "rig results alone are not enough yet"
        before = design.evidence

        await lw.evidence.record(
            RecordEvidenceRequest(scope=SCOPE, evidence=rig_experiments(design.id))
        )
        design = await lw.knowledge.get(GetKnowledgeRequest(scope=SCOPE, artifact_id=design.id))
        report = await lw.evidence.assess(AssessEvidenceRequest(scope=SCOPE, subject_id=design.id))
        print(
            f"after rig experiments: {design.status.value}, strength "
            f"{before.strength:.2f} -> {design.evidence.strength:.2f}, "
            f"sample size {before.sample_size} -> {design.evidence.sample_size}"
        )
        for record in report.evidence:
            print(f"  evidence [{record.type.value}]: {record.summary}")
        assert design.evidence.strength > before.strength
        assert design.evidence.sample_size > before.sample_size
        assert design.status is KnowledgeStatus.PENDING_REVIEW

        active = await lw.governance.review(
            ReviewKnowledgeRequest(
                scope=SCOPE,
                artifact_id=design.id,
                expected_version=design.version,
                decision=ReviewDecision.APPROVE,
                principal="design-authority",
                reason="release rev-b for production; update the drawing standard",
            )
        )
        print(f"after design review: {active.status.value}")
        assert active.status is KnowledgeStatus.ACTIVE

        found = await lw.knowledge.retrieve(
            RetrieveKnowledgeRequest(scope=SCOPE, query=QUERY, context=CONTEXT)
        )
        assert any(item.artifact.id == active.id for item in found.items)
        print(f"retrieved for {CONTEXT['design']}: {len(found.items)} item(s)")


if __name__ == "__main__":
    asyncio.run(main())
