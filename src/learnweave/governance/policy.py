"""Evidence gathering and governance policy evaluation shared by every knowledge writer."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from learnweave.core.models import compared
from learnweave.evidence.models import ANALYSIS_SOURCE, Evidence, assess_evidence, claim_confidence
from learnweave.experiences.models import deleted_experiences, withdrawn
from learnweave.knowledge.types import KnowledgeStatus

if TYPE_CHECKING:
    from learnweave.config import GovernancePolicy
    from learnweave.core.models import RiskLevel, Scope, Volatility
    from learnweave.core.runtime import Runtime
    from learnweave.evidence.models import ClaimConfidence, EvidenceAssessment
    from learnweave.knowledge.models import KnowledgeArtifact
    from learnweave.knowledge.types import KnowledgeType


@dataclass(frozen=True, slots=True)
class PolicyCheck:
    """Result of checking evidence against a governance policy."""

    policy: GovernancePolicy
    assessment: EvidenceAssessment
    confidence: ClaimConfidence
    failures: tuple[str, ...]

    @property
    def met(self) -> bool:
        """Return whether every evidence requirement is met."""
        return not self.failures

    @property
    def critical_contradiction(self) -> bool:
        """Return whether a high-severity contradiction requires suspension."""
        return (
            self.policy.suspend_on_critical_contradiction
            and self.assessment.critical_contradictions > 0
        )


class Assessor:
    """Collects the evidence behind knowledge and checks it against policy."""

    def __init__(self, runtime: Runtime) -> None:
        self._runtime = runtime

    async def evidence(
        self,
        scope: Scope,
        *,
        artifact_id: str,
        pattern_refs: tuple[str, ...],
        evidence_ids: tuple[str, ...],
    ) -> list[Evidence]:
        """Return the evidence behind a knowledge claim.

        Evidence recorded about the artifact or its patterns counts, except
        pattern-analysis evidence from pattern versions other than the ones
        the knowledge was synthesized from, which would double count, and
        evidence recorded before one of the experiences it refers to was
        deleted, which no longer has a source.
        """
        store = self._runtime.store
        deleted = await deleted_experiences(store, scope)
        subjects = {artifact_id, *(ref.split("@")[0] for ref in pattern_refs)}
        records: dict[str, Evidence] = {}
        for subject in sorted(subjects):
            for record in await store.find(Evidence, scope, field="subject", value=subject):
                if record.provenance.source_id == ANALYSIS_SOURCE and record.id not in evidence_ids:
                    continue
                records[record.id] = record
        for evidence_id in evidence_ids:
            if evidence_id not in records and (
                record := await store.get(Evidence, scope, evidence_id)
            ):
                records[evidence_id] = record
        return [
            records[key]
            for key in sorted(records)
            if not withdrawn(records[key].experience_refs, records[key].recorded_at, deleted)
        ]

    def check(
        self,
        evidence: list[Evidence],
        *,
        knowledge_type: KnowledgeType,
        scope: Scope,
        risk: RiskLevel,
        volatility: Volatility,
    ) -> PolicyCheck:
        """Assess ``evidence`` and compare it with the applicable policy."""
        config = self._runtime.config
        policy = config.governance.policy_for(knowledge_type, scope.namespace, risk)
        assessment = assess_evidence(
            evidence,
            now=self._runtime.clock(),
            half_life=config.temporal.profiles[volatility].half_life,
        )
        confidence = claim_confidence(evidence, assessment)
        failures: list[str] = []
        if assessment.strength < policy.min_evidence_strength:
            strength, floor = compared(assessment.strength, policy.min_evidence_strength)
            failures.append(f"evidence strength {strength} is below {floor}")
        if assessment.independent_sources < policy.min_independent_sources:
            failures.append(
                f"{assessment.independent_sources} independent sources; "
                f"policy requires {policy.min_independent_sources}"
            )
        if confidence.value < policy.min_confidence:
            value, floor = compared(confidence.value, policy.min_confidence)
            failures.append(f"confidence {value} is below {floor}")
        return PolicyCheck(
            policy=policy, assessment=assessment, confidence=confidence, failures=tuple(failures)
        )

    async def check_artifact(self, artifact: KnowledgeArtifact) -> PolicyCheck:
        """Collect and check the current evidence behind an artifact."""
        evidence = await self.evidence(
            artifact.scope,
            artifact_id=artifact.id,
            pattern_refs=artifact.source_pattern_ids,
            evidence_ids=artifact.evidence_ids,
        )
        return self.check(
            evidence,
            knowledge_type=artifact.knowledge_type,
            scope=artifact.scope,
            risk=artifact.risk,
            volatility=artifact.volatility,
        )


def routed_status(check: PolicyCheck) -> tuple[KnowledgeStatus, str]:
    """Return the status an assessed, not yet validated claim should move to."""
    if not check.met:
        return KnowledgeStatus.ASSESSED, "; ".join(check.failures)
    if check.policy.require_human_review:
        return (
            KnowledgeStatus.PENDING_REVIEW,
            f"meets policy {check.policy.name}; human review required",
        )
    return (
        KnowledgeStatus.VALIDATED,
        f"meets policy {check.policy.name}; validated without human review",
    )
