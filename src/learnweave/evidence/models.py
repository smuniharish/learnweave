"""Evidence records and their assessment.

Evidence strength, claim confidence, validation status, freshness,
applicability and operational effectiveness are separate concepts and are
never collapsed into one score.
"""

from __future__ import annotations

import math
from enum import StrEnum
from statistics import NormalDist
from typing import TYPE_CHECKING, Annotated, ClassVar, Self, override

from pydantic import AwareDatetime, Field, model_validator

from learnweave.core.models import (
    CollectionMethod,
    Context,
    FrozenModel,
    Identifier,
    Provenance,
    RiskLevel,
    SourceKind,
    Text,
    fingerprint,
)
from learnweave.experiences.models import VerificationStatus
from learnweave.repositories.base import IndexValues, Record, index_of

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime, timedelta

Fraction = Annotated[float, Field(ge=0.0, le=1.0)]


ANALYSIS_SOURCE = "learnweave-pattern-analysis"
"""Provenance source of evidence that LearnWeave derives from pattern analysis."""


class EvidenceType(StrEnum):
    """Kind of evidence."""

    STATISTICAL_ANALYSIS = "statistical_analysis"
    """Aggregated analysis of recorded experiences."""
    OBSERVATION = "observation"
    MEASUREMENT = "measurement"
    EXPERIMENT = "experiment"
    HUMAN_REVIEW = "human_review"
    DOCUMENTATION = "documentation"
    EXTERNAL_REPORT = "external_report"
    USAGE_FEEDBACK = "usage_feedback"


class EvidenceRelation(StrEnum):
    """How evidence relates to a subject."""

    SUPPORTS = "supports"
    CONTRADICTS = "contradicts"


class Statistic(FrozenModel):
    """Sample information behind statistical evidence.

    Attributes:
        sample_size: Observations analysed.
        successes: Observations consistent with the claim.
        baseline_size: Observations in the comparison population.
        baseline_successes: Consistent observations in the comparison population.
    """

    sample_size: Annotated[int, Field(ge=1)]
    successes: Annotated[int, Field(ge=0)]
    baseline_size: Annotated[int, Field(ge=0)] = 0
    baseline_successes: Annotated[int, Field(ge=0)] = 0

    @model_validator(mode="after")
    def _counts_fit(self) -> Self:
        if self.successes > self.sample_size or self.baseline_successes > self.baseline_size:
            raise ValueError("successes cannot exceed the sample size")
        return self

    @property
    def rate(self) -> float:
        """Return the observed rate."""
        return self.successes / self.sample_size


class EvidenceInput(FrozenModel):
    """Evidence to record about a knowledge artifact, candidate or pattern.

    Model output is not evidence: provenance with ``source_kind`` ``model``
    is rejected.

    Attributes:
        type: Kind of evidence.
        relation: Whether it supports or contradicts the subjects.
        subject_ids: Artifacts, candidates or patterns it is about. Required
            when recording evidence; evidence proposed with knowledge is
            always about the proposed knowledge as well.
        summary: What the evidence shows.
        provenance: Who provided it and how.
        source_credibility: Credibility of the source, from 0 to 1.
        origin_sources: Underlying independent sources; defaults to the provenance source.
        verification: Whether the evidence has been checked.
        observed_at: When the evidence was produced.
        context: Conditions under which it was produced.
        reproducible: Whether it was reproduced, if known.
        statistic: Sample information for statistical evidence.
        severity: Impact if a contradiction is right.
        experience_refs: Experiences the evidence is based on.
    """

    type: EvidenceType
    relation: EvidenceRelation = EvidenceRelation.SUPPORTS
    subject_ids: Annotated[tuple[Identifier, ...], Field(max_length=100)] = ()
    summary: Text
    provenance: Provenance
    source_credibility: Fraction = 0.7
    origin_sources: Annotated[tuple[Identifier, ...], Field(max_length=10_000)] = ()
    verification: VerificationStatus = VerificationStatus.UNVERIFIED
    observed_at: AwareDatetime
    context: Context = {}
    reproducible: bool | None = None
    statistic: Statistic | None = None
    severity: RiskLevel = RiskLevel.LOW
    experience_refs: Annotated[tuple[Identifier, ...], Field(max_length=10_000)] = ()

    @model_validator(mode="after")
    def _not_model_output(self) -> Self:
        if self.provenance.source_kind is SourceKind.MODEL or self.provenance.model is not None:
            raise ValueError("model-generated content cannot be recorded as evidence")
        if self.provenance.method is CollectionMethod.MODEL_EXTRACTION:
            raise ValueError("model-extracted content cannot be recorded as evidence")
        return self


class Evidence(Record):
    """An immutable evidence record.

    Attributes:
        content_fingerprint: Fingerprint of the evidence content; copies of the
            same content from the same origin are not independent.
        recorded_at: When LearnWeave recorded it.
    """

    KIND: ClassVar[str] = "evidence"
    type: EvidenceType
    relation: EvidenceRelation
    subject_ids: tuple[str, ...]
    summary: Text
    provenance: Provenance
    source_credibility: Fraction
    origin_sources: tuple[str, ...]
    verification: VerificationStatus
    observed_at: AwareDatetime
    recorded_at: AwareDatetime
    context: Context
    reproducible: bool | None
    statistic: Statistic | None
    severity: RiskLevel
    experience_refs: tuple[str, ...]
    content_fingerprint: str

    @override
    def index_values(self) -> IndexValues:
        return index_of(subject=self.subject_ids, relation=self.relation.value)

    @classmethod
    def from_input(
        cls, evidence_id: str, scope: object, item: EvidenceInput, recorded_at: datetime
    ) -> Evidence:
        """Build a record from an input."""
        origins = item.origin_sources or (item.provenance.source_id,)
        content = fingerprint(
            [item.summary, item.statistic and item.statistic.model_dump(), sorted(origins)]
        )
        return cls.model_validate(
            {
                **dict(item),
                "id": evidence_id,
                "scope": scope,
                "origin_sources": tuple(sorted(set(origins))),
                "recorded_at": recorded_at,
                "content_fingerprint": content,
            }
        )


class EvidenceGrade(StrEnum):
    """Coarse evidence strength band."""

    INSUFFICIENT = "insufficient"
    WEAK = "weak"
    MODERATE = "moderate"
    STRONG = "strong"


class EvidenceAssessment(FrozenModel):
    """Strength of the evidence for a subject, with its components kept visible.

    Attributes:
        strength: Combined evidence strength from 0 to 1.
        grade: Strength band.
        supporting: Supporting evidence records considered.
        contradicting: Contradicting evidence records considered.
        duplicates_ignored: Records ignored as copies of other records.
        independent_sources: Distinct origin sources behind supporting evidence.
        sample_size: Observations behind supporting evidence.
        verified_share: Share of supporting evidence that is verified.
        mean_credibility: Mean source credibility of supporting evidence.
        recency: Mean recency weight of supporting evidence, from 0 to 1.
        reproducible_share: Share of supporting evidence known to be reproduced.
        contradiction_share: Weight of contradicting relative to all evidence.
        critical_contradictions: Contradictions with high or critical severity.
        newest_evidence_at: Time of the newest supporting evidence.
        assessed_at: When the assessment was made.
    """

    strength: Fraction
    grade: EvidenceGrade
    supporting: int
    contradicting: int
    duplicates_ignored: int
    independent_sources: int
    sample_size: int
    verified_share: Fraction
    mean_credibility: Fraction
    recency: Fraction
    reproducible_share: Fraction
    contradiction_share: Fraction
    critical_contradictions: int
    newest_evidence_at: AwareDatetime | None
    assessed_at: AwareDatetime


class ClaimConfidence(FrozenModel):
    """Confidence that a claim is true, separate from evidence strength.

    Attributes:
        value: Conservative confidence from 0 to 1.
        uncertainty: Width of the plausible range, from 0 to 1.
        method: How the confidence was computed.
    """

    value: Fraction
    uncertainty: Fraction
    method: str


_VERIFICATION_WEIGHT = {
    VerificationStatus.VERIFIED: 1.0,
    VerificationStatus.UNVERIFIED: 0.6,
    VerificationStatus.DISPUTED: 0.2,
    VerificationStatus.REJECTED: 0.0,
}
_SEVERE = frozenset({RiskLevel.HIGH, RiskLevel.CRITICAL})


def _dedupe(records: Iterable[Evidence]) -> tuple[list[Evidence], int]:
    unique: dict[str, Evidence] = {}
    duplicates = 0
    for record in sorted(records, key=lambda item: (item.recorded_at, item.id)):
        if record.verification is VerificationStatus.REJECTED:
            continue
        if record.content_fingerprint in unique:
            duplicates += 1
            continue
        unique[record.content_fingerprint] = record
    return list(unique.values()), duplicates


def assess_evidence(
    evidence: Iterable[Evidence], *, now: datetime, half_life: timedelta
) -> EvidenceAssessment:
    """Assess the evidence about one subject.

    Copies of the same content count once, rejected evidence is ignored,
    independence counts distinct origin sources, and contradicting evidence
    is retained and reduces strength instead of being discarded.
    """
    items = list(evidence)
    supporting, duplicates_s = _dedupe(e for e in items if e.relation is EvidenceRelation.SUPPORTS)
    contradicting, duplicates_c = _dedupe(
        e for e in items if e.relation is EvidenceRelation.CONTRADICTS
    )

    def weight(record: Evidence) -> float:
        size = record.statistic.sample_size if record.statistic else 1
        return size * record.source_credibility * _VERIFICATION_WEIGHT[record.verification]

    def recency(record: Evidence) -> float:
        age = max((now - record.observed_at).total_seconds(), 0.0)
        return 0.5 ** (age / half_life.total_seconds())

    sources = {source for record in supporting for source in record.origin_sources}
    sample = sum(record.statistic.sample_size if record.statistic else 1 for record in supporting)
    support_weight = sum(weight(record) for record in supporting)
    contradiction_weight = sum(weight(record) for record in contradicting)
    total = support_weight + contradiction_weight
    count = len(supporting) or 1
    verified = sum(r.verification is VerificationStatus.VERIFIED for r in supporting) / count
    credibility = sum(r.source_credibility for r in supporting) / count
    recent = sum(recency(r) for r in supporting) / count if supporting else 0.0
    reproducible = sum(r.reproducible is True for r in supporting) / count
    contradiction_share = contradiction_weight / total if total else 0.0
    verification_factor = sum(_VERIFICATION_WEIGHT[r.verification] for r in supporting) / count
    strength = (
        (sample / (sample + 5))
        * (1 - 0.5 ** len(sources))
        * credibility
        * (0.5 + 0.5 * verification_factor)
        * (0.5 + 0.5 * recent)
        * (1 - contradiction_share)
        if supporting
        else 0.0
    )
    return EvidenceAssessment(
        strength=round(strength, 6),
        grade=_grade(strength),
        supporting=len(supporting),
        contradicting=len(contradicting),
        duplicates_ignored=duplicates_s + duplicates_c,
        independent_sources=len(sources),
        sample_size=sample,
        verified_share=round(verified, 6),
        mean_credibility=round(credibility, 6),
        recency=round(recent, 6),
        reproducible_share=round(reproducible, 6),
        contradiction_share=round(contradiction_share, 6),
        critical_contradictions=sum(r.severity in _SEVERE for r in contradicting),
        newest_evidence_at=max((r.observed_at for r in supporting), default=None),
        assessed_at=now,
    )


def _grade(strength: float) -> EvidenceGrade:
    if strength < 0.25:
        return EvidenceGrade.INSUFFICIENT
    if strength < 0.5:
        return EvidenceGrade.WEAK
    if strength < 0.75:
        return EvidenceGrade.MODERATE
    return EvidenceGrade.STRONG


def wilson_interval(successes: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """Return the Wilson score interval of a binomial proportion."""
    if total <= 0:
        return 0.0, 1.0
    rate = successes / total
    denominator = 1 + z * z / total
    centre = (rate + z * z / (2 * total)) / denominator
    margin = z * math.sqrt(rate * (1 - rate) / total + z * z / (4 * total * total)) / denominator
    return max(0.0, centre - margin), min(1.0, centre + margin)


def claim_confidence(
    evidence: Iterable[Evidence], assessment: EvidenceAssessment
) -> ClaimConfidence:
    """Return the confidence of a claim given its evidence.

    Statistical evidence with a comparison population yields the one-sided
    two-proportion z-test confidence that the observed rate really differs
    from the baseline. Statistical evidence without one yields the Wilson
    lower bound of the pooled rate. Other evidence yields a
    credibility-weighted estimate. Contradicting evidence always lowers
    confidence; the uncertainty reports the width of the plausible range.
    """
    items = [e for e in evidence if e.verification is not VerificationStatus.REJECTED]
    stats = [
        e.statistic
        for e in items
        if e.statistic is not None and e.relation is EvidenceRelation.SUPPORTS
    ]
    penalty = 1 - assessment.contradiction_share
    if stats:
        successes = sum(s.successes for s in stats)
        total = sum(s.sample_size for s in stats)
        low, high = wilson_interval(successes, total)
        base_size = sum(s.baseline_size for s in stats)
        if base_size:
            base_successes = sum(s.baseline_successes for s in stats)
            value = difference_confidence(successes, total, base_successes, base_size)
            method = "two_proportion_z_test"
        else:
            value, method = low, "wilson_lower_bound"
        return ClaimConfidence(
            value=round(value * penalty, 6), uncertainty=round(high - low, 6), method=method
        )
    value = assessment.mean_credibility * (0.5 + 0.5 * assessment.verified_share) * penalty
    return ClaimConfidence(
        value=round(value, 6),
        uncertainty=round(1 - assessment.strength, 6),
        method="credibility_weighted",
    )


def difference_confidence(
    successes: int, total: int, base_successes: int, base_total: int
) -> float:
    """Return the one-sided two-proportion z-test confidence that two success rates differ."""
    rate, base = successes / total, base_successes / base_total
    pooled = (successes + base_successes) / (total + base_total)
    spread = math.sqrt(pooled * (1 - pooled) * (1 / total + 1 / base_total))
    if spread == 0:
        # Pooled rate is 0 or 1, so both rates are equal.
        return 0.5
    return NormalDist().cdf(abs(rate - base) / spread)


__all__ = [
    "ANALYSIS_SOURCE",
    "ClaimConfidence",
    "Evidence",
    "EvidenceAssessment",
    "EvidenceGrade",
    "EvidenceInput",
    "EvidenceRelation",
    "EvidenceType",
    "Statistic",
    "assess_evidence",
    "claim_confidence",
    "difference_confidence",
    "wilson_interval",
]
