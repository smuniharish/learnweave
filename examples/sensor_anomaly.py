"""Sensor anomaly: a single critical event is meaningful from one occurrence.

Routine vibration readings from a hydraulic press are normal. One reading is
far outside the usual range and coincides with a safety stop. Ordinary
patterns need repeated, independent support; a safety failure becomes a
candidate constraint immediately, but still needs corroboration and a human
review before agents can rely on it.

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
from learnweave.evidence import EvidenceInput, EvidenceType, RecordEvidenceRequest, Statistic
from learnweave.experiences import (
    ExperienceInput,
    ExperienceType,
    IngestExperiencesRequest,
    Metric,
    OutcomeInput,
    OutcomeStatus,
    VerificationStatus,
)
from learnweave.governance import ReviewDecision, ReviewKnowledgeRequest
from learnweave.intelligence import ListPatternsRequest
from learnweave.knowledge import GetKnowledgeRequest, KnowledgeType, ListKnowledgeRequest
from learnweave.orchestration import RunLearningRequest

SCOPE = Scope(tenant_id="acme", namespace="plant-7")
START = datetime(2026, 6, 1, 6, 0, tzinfo=UTC)
NOW = START + timedelta(days=1)
CONTEXT = {"line": "press-line-3", "machine": "hydraulic-press"}
NORMAL = (2.1, 2.3, 1.9, 2.0, 2.2, 2.4, 1.8, 2.1, 2.0, 2.3, 2.2, 1.9)


def reading(index: int, value: float, *, safety_stop: bool = False) -> ExperienceInput:
    return ExperienceInput(
        type=ExperienceType.OBSERVATION,
        categories=frozenset({"safety", "vibration"} if safety_stop else {"vibration"}),
        description=(
            "Emergency stop: bearing seized during a high-pressure stroke"
            if safety_stop
            else "Routine vibration reading"
        ),
        occurred_at=START + timedelta(hours=index),
        context=CONTEXT,
        provenance=Provenance(source_id="vib-sensor-12", source_kind=SourceKind.SENSOR),
        external_id=f"reading-{index}",
        outcome=OutcomeInput(
            status=OutcomeStatus.FAILURE if safety_stop else OutcomeStatus.SUCCESS,
            evaluator="plc-monitor",
            provenance=Provenance(source_id="plc-monitor", source_kind=SourceKind.SENSOR),
            metrics=(Metric(name="vibration_mm_s", value=value, unit="mm/s"),),
        ),
    )


def corroboration(artifact_id: str) -> tuple[EvidenceInput, ...]:
    """Two on-site inspections and the manufacturer's fleet failure records."""
    inspections = tuple(
        EvidenceInput(
            type=EvidenceType.HUMAN_REVIEW,
            subject_ids=(artifact_id,),
            summary=f"{inspector}: seized bearing confirmed after the emergency stop",
            provenance=Provenance(source_id=inspector, source_kind=SourceKind.HUMAN),
            source_credibility=0.95,
            verification=VerificationStatus.VERIFIED,
            observed_at=NOW,
        )
        for inspector in ("maintenance-lead", "safety-officer")
    )
    fleet = EvidenceInput(
        type=EvidenceType.EXTERNAL_REPORT,
        subject_ids=(artifact_id,),
        summary="OEM fleet records: 11 of 12 bearing seizures followed vibration above 10 mm/s",
        provenance=Provenance(source_id="press-oem", source_kind=SourceKind.EQUIPMENT),
        source_credibility=0.9,
        verification=VerificationStatus.VERIFIED,
        observed_at=NOW - timedelta(days=30),
        statistic=Statistic(sample_size=12, successes=11),
    )
    return (*inspections, fleet)


async def main() -> None:
    config = LearnWeaveConfig(skills=SkillsConfig(enabled=False))
    async with LearnWeave(config, components=Components(clock=lambda: NOW)) as lw:
        readings = [reading(i, value) for i, value in enumerate(NORMAL)]
        readings.append(reading(len(NORMAL), 14.8, safety_stop=True))
        await lw.experiences.ingest(
            IngestExperiencesRequest(scope=SCOPE, experiences=tuple(readings))
        )
        await lw.learning.run(RunLearningRequest(scope=SCOPE))

        for pattern in await lw.patterns.list(ListPatternsRequest(scope=SCOPE)):
            print(f"pattern [{pattern.status.value}] critical={pattern.critical}: {pattern.claim}")

        knowledge = await lw.knowledge.list(ListKnowledgeRequest(scope=SCOPE))
        constraint = next(a for a in knowledge if a.knowledge_type is KnowledgeType.CONSTRAINT)
        print(f"constraint candidate: {constraint.status.value} (risk {constraint.risk.value})")
        print(f"  why not yet reviewable: {constraint.status_reason}")

        await lw.evidence.record(
            RecordEvidenceRequest(
                scope=SCOPE,
                evidence=corroboration(constraint.id),
            )
        )
        constraint = await lw.knowledge.get(
            GetKnowledgeRequest(scope=SCOPE, artifact_id=constraint.id)
        )
        print(f"after inspections and fleet records: {constraint.status.value}")

        active = await lw.governance.review(
            ReviewKnowledgeRequest(
                scope=SCOPE,
                artifact_id=constraint.id,
                expected_version=constraint.version,
                decision=ReviewDecision.APPROVE,
                principal="plant-safety-manager",
                reason="lock out press-line-3 above 10 mm/s",
            )
        )
        found = await lw.knowledge.retrieve(
            RetrieveKnowledgeRequest(
                scope=SCOPE, query="hydraulic press safety failure", context=CONTEXT
            )
        )
        print(f"{active.status.value}; retrieved: {[i.artifact.claim for i in found.items]}")


if __name__ == "__main__":
    asyncio.run(main())
