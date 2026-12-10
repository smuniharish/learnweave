"""Database recovery: a dependency change sends validated knowledge back to review.

A failover runbook validated by recovery drills depends on PostgreSQL 15.
When the environment reports PostgreSQL 16, change-based reassessment
withdraws it from use until a person re-reviews it. Every version is kept.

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
from learnweave.core import Condition, Provenance, RiskLevel, SourceKind, Volatility
from learnweave.evidence import EvidenceInput, EvidenceType, Statistic
from learnweave.experiences import VerificationStatus
from learnweave.governance import ReviewDecision, ReviewKnowledgeRequest
from learnweave.knowledge import KnowledgeHistoryRequest, KnowledgeType
from learnweave.learning import ProposeKnowledgeRequest
from learnweave.temporal import (
    ReassessKnowledgeRequest,
    ReassessmentHistoryRequest,
    ReassessmentTrigger,
)

SCOPE = Scope(tenant_id="acme", namespace="data-platform")
NOW = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
CONTEXT = {"incident": "primary-db-down", "engine": "postgres"}
STEPS = (
    "fence the failed primary",
    "promote the most up-to-date replica with pg_ctl promote",
    "repoint the connection pooler to the new primary",
    "rebuild the old primary as a replica with pg_rewind",
)


def drill(team: str, days_ago: int, runs: int) -> EvidenceInput:
    """A verified recovery drill run by one team, recorded about the proposed runbook."""
    return EvidenceInput(
        type=EvidenceType.EXPERIMENT,
        summary=f"{team} drill: {runs} of {runs} failovers recovered within the 5 minute RTO",
        provenance=Provenance(source_id=team, source_kind=SourceKind.HUMAN),
        source_credibility=0.9,
        verification=VerificationStatus.VERIFIED,
        observed_at=NOW - timedelta(days=days_ago),
        reproducible=True,
        statistic=Statistic(sample_size=runs, successes=runs),
    )


async def main() -> None:
    config = LearnWeaveConfig(skills=SkillsConfig(enabled=False))
    async with LearnWeave(config, components=Components(clock=lambda: NOW)) as lw:
        proposed = await lw.learning.propose(
            ProposeKnowledgeRequest(
                scope=SCOPE,
                claim="Recover a failed PostgreSQL primary by promoting a replica and "
                "rewinding the old primary.",
                knowledge_type=KnowledgeType.PROCEDURAL,
                subject="postgres-primary-failover",
                explanation="Validated by recovery drills of three independent teams.",
                representation={"steps": list(STEPS)},
                conditions=(
                    Condition(attribute="incident", value="primary-db-down"),
                    Condition(attribute="engine", value="postgres"),
                ),
                dependencies={"postgres_major": 15},
                evidence=(
                    drill("dba-team", 20, 12),
                    drill("sre-team", 12, 10),
                    drill("dr-audit", 5, 8),
                ),
                risk=RiskLevel.HIGH,
                volatility=Volatility.STABLE,
                provenance=Provenance(source_id="dba-lead", source_kind=SourceKind.HUMAN),
            )
        )
        print(f"proposed runbook: {proposed.status.value} (risk {proposed.risk.value})")

        active = await lw.governance.review(
            ReviewKnowledgeRequest(
                scope=SCOPE,
                artifact_id=proposed.id,
                expected_version=proposed.version,
                decision=ReviewDecision.APPROVE,
                principal="head-of-data",
                reason="drills confirm the runbook",
            )
        )
        print(f"approved: {active.status.value}, depends on {active.dependencies}")
        found = await lw.knowledge.retrieve(
            RetrieveKnowledgeRequest(scope=SCOPE, query="primary database down", context=CONTEXT)
        )
        print(f"retrievable before the upgrade: {len(found.items)} item(s)")

        # No artifact ids: the dependency index finds knowledge depending on postgres_major.
        result = await lw.temporal.reassess(
            ReassessKnowledgeRequest(
                scope=SCOPE,
                trigger=ReassessmentTrigger.CHANGE,
                reason="cluster upgraded to PostgreSQL 16",
                changes={"postgres_major": 16},
            )
        )
        (change,) = result.reassessments
        print(
            f"reassessment: {change.decision.value}, "
            f"{change.from_status.value} -> {change.to_status.value}"
        )
        print(f"  because: {change.reasons[-1]}")

        found = await lw.knowledge.retrieve(
            RetrieveKnowledgeRequest(scope=SCOPE, query="primary database down", context=CONTEXT)
        )
        print(f"retrievable after the upgrade: {len(found.items)} item(s)")

        history = await lw.knowledge.history(
            KnowledgeHistoryRequest(scope=SCOPE, artifact_id=active.id)
        )
        print("history:", ", ".join(f"v{a.version}={a.status.value}" for a in history))
        trail = await lw.temporal.history(
            ReassessmentHistoryRequest(scope=SCOPE, artifact_id=active.id)
        )
        print(f"reassessments recorded: {len(trail)}")


if __name__ == "__main__":
    asyncio.run(main())
