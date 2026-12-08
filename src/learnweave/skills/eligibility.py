"""Deterministic skill promotion eligibility.

Only reusable, validated, repeatable procedures qualify. Facts, tool
reliability, preferences and bottlenecks stay knowledge.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from learnweave.core.models import RiskLevel, compared
from learnweave.knowledge.types import KnowledgeStatus, KnowledgeType
from learnweave.skills.models import SkillEligibility

if TYPE_CHECKING:
    from learnweave.config import SkillsConfig
    from learnweave.evaluation.service import Effectiveness
    from learnweave.knowledge.models import FreshnessAssessment, KnowledgeArtifact

PROMOTABLE_TYPES = frozenset(
    {KnowledgeType.PROCEDURAL, KnowledgeType.STRATEGIC, KnowledgeType.COORDINATION}
)
"""Knowledge dimensions that can describe a reusable capability."""

MIN_INDEPENDENT_SOURCES = 2


def procedure_steps(artifact: KnowledgeArtifact) -> tuple[str, ...]:
    """Return the reusable steps of an artifact, or an empty tuple."""
    steps = artifact.representation.get("steps")
    if not isinstance(steps, list):
        return ()
    return tuple(
        str(step) for step in steps if isinstance(step, str | int | float) and str(step).strip()
    )


def assess_eligibility(
    config: SkillsConfig,
    artifact: KnowledgeArtifact,
    freshness: FreshnessAssessment,
    effectiveness: Effectiveness,
) -> SkillEligibility:
    """Return whether one knowledge version qualifies for promotion to a skill."""
    strength, strength_floor = compared(artifact.evidence.strength, config.min_evidence_strength)
    checks: list[tuple[bool, str, str]] = [
        (
            artifact.status is KnowledgeStatus.ACTIVE,
            "knowledge is active",
            f"knowledge is {artifact.status.value}",
        ),
        (
            artifact.knowledge_type in PROMOTABLE_TYPES,
            f"{artifact.knowledge_type.value} knowledge can describe a capability",
            f"{artifact.knowledge_type.value} knowledge is not a reusable capability",
        ),
        (bool(procedure_steps(artifact)), "has reusable steps", "has no reusable steps"),
        (
            bool(artifact.conditions),
            "has explicit applicability conditions",
            "has no applicability conditions",
        ),
        (
            artifact.evidence.strength >= config.min_evidence_strength,
            f"evidence strength {strength} meets {strength_floor}",
            f"evidence strength {strength} is below {strength_floor}",
        ),
        (
            artifact.evidence.sample_size >= config.min_support
            and artifact.evidence.independent_sources >= MIN_INDEPENDENT_SOURCES,
            f"repeated in {artifact.evidence.sample_size} observations from "
            f"{artifact.evidence.independent_sources} independent sources",
            f"needs {config.min_support} observations from {MIN_INDEPENDENT_SOURCES} independent sources, has "
            f"{artifact.evidence.sample_size} from {artifact.evidence.independent_sources}",
        ),
        (
            not artifact.contradicts and artifact.evidence.critical_contradictions == 0,
            "no contradictions",
            "has contradicting knowledge or critical contradicting evidence",
        ),
        (
            freshness.usable,
            f"temporally {freshness.state.value}",
            f"temporally {freshness.state.value}",
        ),
    ]
    rate = artifact.representation.get("success_rate")
    if isinstance(rate, int | float) and not isinstance(rate, bool):
        shown, floor = compared(rate, config.min_success_rate, percent=True)
        checks.append(
            (
                rate >= config.min_success_rate,
                f"recorded success rate {shown} meets {floor}",
                f"recorded success rate {shown} is below {floor}",
            )
        )
    if effectiveness.sufficient and effectiveness.applied_success_rate is not None:
        applied = effectiveness.applied_success_rate
        shown, floor = compared(applied, config.min_success_rate, percent=True)
        checks.append(
            (
                applied >= config.min_success_rate,
                f"operational success rate {shown} meets {floor}",
                f"operational success rate {shown} is below {floor}",
            )
        )
    satisfied = tuple(ok_text for ok, ok_text, _ in checks if ok)
    unmet = tuple(fail_text for ok, _, fail_text in checks if not ok)
    return SkillEligibility(
        eligible=not unmet,
        satisfied=satisfied,
        unmet=unmet,
        requires_human_approval=artifact.risk in {RiskLevel.HIGH, RiskLevel.CRITICAL}
        or artifact.model is not None,
    )
