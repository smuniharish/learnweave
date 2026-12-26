"""Evidence records and their assessment.

Evidence strength, claim confidence, validation status, freshness,
applicability and operational effectiveness are separate concepts and are
never collapsed into one score.
"""

from __future__ import annotations

import math
import re
import statistics
from datetime import UTC
from enum import StrEnum
from statistics import NormalDist
from typing import TYPE_CHECKING, Annotated, ClassVar, Self, override

from pydantic import AwareDatetime, Field, model_validator

from learnweave.core.models import (
    Context,
    FrozenModel,
    Identifier,
    Provenance,
    ProvenanceOrigin,
    RiskLevel,
    Text,
    fingerprint,
)
from learnweave.experiences.models import VerificationStatus
from learnweave.repositories.base import IndexValues, Record, index_of

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from datetime import datetime, timedelta

    from learnweave.experiences.models import Deletions

Fraction = Annotated[float, Field(ge=0.0, le=1.0)]


ANALYSIS_SOURCE = "learnweave-pattern-analysis"
"""Provenance source of evidence that LearnWeave derives from pattern analysis."""


class PendingEvidenceReview(Record):
    """Blocks use of evidence-linked knowledge until recording is reassessed."""

    KIND: ClassVar[str] = "pending_evidence_review"
    subject_ids: tuple[Identifier, ...]

    @override
    def index_values(self) -> IndexValues:
        return index_of(subject=self.subject_ids)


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


class OutcomePolarity(StrEnum):
    """What a higher rate of observations consistent with a claim means for outcomes."""

    BENEFICIAL = "beneficial"
    """A higher rate is a better outcome, for example a success rate."""
    HARMFUL = "harmful"
    """A higher rate is a worse outcome, for example a failure rate."""
    NEUTRAL = "neutral"
    """A higher rate is neither better nor worse, for example a share of high measurements."""


class Statistic(FrozenModel):
    """Sample information behind statistical evidence.

    ``successes`` counts observations consistent with the claim, whatever
    the claim is about: for a claim about failures they are failures.
    ``polarity`` says what those observations mean for outcomes, so a higher
    failure rate is never reported as an improvement.

    The baseline, when present, is the comparison population of this same
    statistic: the observed and baseline counts come from one study, so they
    are compared with each other and never with another statistic's baseline.

    Attributes:
        sample_size: Observations analysed.
        successes: Observations consistent with the claim.
        baseline_size: Observations in the comparison population; ``0`` when there is none.
        baseline_successes: Consistent observations in the comparison population.
        polarity: Whether consistent observations are a beneficial, harmful or neutral outcome.
    """

    sample_size: Annotated[int, Field(ge=1)]
    successes: Annotated[int, Field(ge=0)]
    baseline_size: Annotated[int, Field(ge=0)] = 0
    baseline_successes: Annotated[int, Field(ge=0)] = 0
    polarity: OutcomePolarity = OutcomePolarity.BENEFICIAL

    @model_validator(mode="after")
    def _counts_fit(self) -> Self:
        if self.successes > self.sample_size or self.baseline_successes > self.baseline_size:
            raise ValueError("successes cannot exceed the sample size")
        return self

    @property
    def rate(self) -> float:
        """Return the observed rate."""
        return self.successes / self.sample_size


class TrendDirection(StrEnum):
    """Direction of a fitted trend."""

    INCREASING = "increasing"
    DECREASING = "decreasing"
    FLAT = "flat"
    """The confidence interval of the slope includes zero."""


class TrendStatistic(FrozenModel):
    """A least-squares trend, kept separate from success-rate statistics.

    A trend has no successes: its goodness of fit is never a proportion of
    consistent observations, and its confidence comes from the slope's
    t-statistic, not from a binomial interval.

    Attributes:
        points: Measurements fitted.
        slope: Change per unit of time.
        slope_standard_error: Standard error of the slope.
        slope_low: Lower bound of the 95% confidence interval of the slope.
        slope_high: Upper bound of that interval.
        r_squared: Share of the variance the line explains (goodness of fit).
        residual_std: Standard deviation of the residuals.
        direction: Increasing or decreasing when the interval excludes zero, otherwise flat.
        confidence: One-sided confidence that the slope has the sign of the
            fitted slope (Student's t with ``points - 2`` degrees of freedom).
        robust: Whether leaving out any one measurement keeps the slope's sign,
            so a single outlier does not create the trend.
    """

    points: Annotated[int, Field(ge=3)]
    slope: Annotated[float, Field(allow_inf_nan=False)]
    slope_standard_error: Annotated[float, Field(ge=0.0, allow_inf_nan=False)]
    slope_low: Annotated[float, Field(allow_inf_nan=False)]
    slope_high: Annotated[float, Field(allow_inf_nan=False)]
    r_squared: Fraction
    residual_std: Annotated[float, Field(ge=0.0, allow_inf_nan=False)]
    direction: TrendDirection
    confidence: Fraction
    robust: bool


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
        statistic: Sample information for statistical evidence about a rate.
        trend: Fitted trend for statistical evidence about a change over time;
            mutually exclusive with ``statistic``.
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
    trend: TrendStatistic | None = None
    severity: RiskLevel = RiskLevel.LOW
    experience_refs: Annotated[tuple[Identifier, ...], Field(max_length=10_000)] = ()

    @model_validator(mode="after")
    def _not_model_output(self) -> Self:
        if self.statistic is not None and self.trend is not None:
            raise ValueError("evidence is about a rate or a trend, not both")
        origin = self.provenance.origin
        if origin.model_derived:
            raise ValueError(f"{origin.value} content cannot be recorded as evidence")
        if self.type is EvidenceType.HUMAN_REVIEW and origin is not ProvenanceOrigin.HUMAN_AUTHORED:
            raise ValueError(f"human review evidence cannot have {origin.value} provenance")
        return self


class Evidence(Record):
    """An immutable evidence record.

    Attributes:
        content_fingerprint: Identity of the underlying observation: the
            relation, summary, statistic or trend, origin sources, context and
            observation time. Records sharing it are copies of one piece of
            evidence, whoever forwarded them and however they were classified.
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
    trend: TrendStatistic | None = None
    severity: RiskLevel
    experience_refs: tuple[str, ...]
    content_fingerprint: str

    @override
    def index_values(self) -> IndexValues:
        return index_of(
            subject=self.subject_ids, relation=self.relation.value, experience=self.experience_refs
        )

    @classmethod
    def from_input(
        cls, evidence_id: str, scope: object, item: EvidenceInput, recorded_at: datetime
    ) -> Evidence:
        """Build a record from an input."""
        origins = tuple(sorted(set(item.origin_sources or (item.provenance.source_id,))))
        return cls.model_validate(
            {
                **dict(item),
                "id": evidence_id,
                "scope": scope,
                "origin_sources": origins,
                "recorded_at": recorded_at,
                "content_fingerprint": _observation_fingerprint(item, origins),
            }
        )


def _observation_fingerprint(item: Evidence | EvidenceInput, origins: tuple[str, ...]) -> str:
    observed = item.observed_at.astimezone(UTC).isoformat().removesuffix("+00:00") + "Z"
    return fingerprint(
        [
            item.relation.value,
            item.summary,
            None if item.statistic is None else item.statistic.model_dump(mode="json"),
            None if item.trend is None else item.trend.model_dump(mode="json"),
            origins,
            item.context,
            observed,
        ]
    )


_ANALYSIS_ID = re.compile(r"(?P<pattern>.+)@v(?P<version>[1-9][0-9]*):analysis")


def analysis_evidence_id(pattern_id: str, version: int) -> str:
    """Return the identifier of the analysis evidence of a pattern version."""
    return f"{pattern_id}@v{version}:analysis"


def analysis_evidence_reference(evidence: Evidence) -> tuple[str, int] | None:
    """Identify pattern analysis by both its provenance and versioned record identifier."""
    if evidence.provenance.source_id == ANALYSIS_SOURCE and (
        match := _ANALYSIS_ID.fullmatch(evidence.id)
    ):
        return match["pattern"], int(match["version"])
    return None


def withdrawn(evidence: Evidence, deletions: Deletions) -> bool:
    """Return whether ``evidence`` relies on an experience deleted after it was recorded.

    Besides its own experience references, analysis evidence of a pattern
    version is withdrawn when that version, or a later one, depended on a
    deleted experience: a pattern version references at most a bounded number
    of experiences, while deletion follows its complete membership.
    """
    if deletions.withdraws(evidence.experience_refs, evidence.recorded_at):
        return True
    reference = analysis_evidence_reference(evidence)
    return reference is not None and deletions.depended(*reference)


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
        supporting: Supporting evidence counted, after merging copies.
        contradicting: Contradicting evidence counted, after merging copies.
        duplicates_ignored: Records merged into another copy of the same evidence.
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


class EffectDirection(StrEnum):
    """What a comparison with a baseline shows, given the `OutcomePolarity` of the rate."""

    IMPROVEMENT = "improvement"
    """The outcome is credibly better: a beneficial rate is higher, or a harmful rate lower."""
    DETERIORATION = "deterioration"
    """The outcome is credibly worse: a beneficial rate is lower, or a harmful rate higher."""
    HIGHER = "higher"
    """A neutral rate is credibly higher than the baseline."""
    LOWER = "lower"
    """A neutral rate is credibly lower than the baseline."""
    NO_DIFFERENCE = "no_difference"
    """The difference is credibly within the equivalence margin."""
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    """The samples cannot distinguish any of the above."""
    INCOMPARABLE = "incomparable"
    """The compared statistics have different polarities, so no single direction applies."""


class ClaimConfidence(FrozenModel):
    """Confidence that a claim is true, separate from evidence strength.

    Attributes:
        value: Conservative confidence from 0 to 1.
        uncertainty: Width of the plausible range, from 0 to 1.
        method: How the confidence was computed.
        direction: For a baseline comparison, what the comparison shows.
        sample_size: Statistical observations the value was computed from.
        uncompared_sample_size: Statistical observations left out of a baseline
            comparison because they have no comparison population of their own.
    """

    value: Fraction
    uncertainty: Fraction
    method: str
    direction: EffectDirection | None = None
    sample_size: Annotated[int, Field(ge=0)] = 0
    uncompared_sample_size: Annotated[int, Field(ge=0)] = 0


class ExclusionReason(StrEnum):
    """Why an evidence record does not count."""

    DUPLICATE = "duplicate"
    """A copy of another record of the same evidence, merged into it."""
    REJECTED = "rejected"
    """The latest verification decision about the evidence rejected it."""
    WITHDRAWN = "withdrawn"
    """Recorded before an experience it refers to was deleted."""


class ExcludedEvidence(FrozenModel):
    """An evidence record that does not count, and why.

    Attributes:
        evidence_id: The excluded record.
        reason: Why it does not count.
        duplicate_of: For duplicates, the record it was merged into.
    """

    evidence_id: str
    reason: ExclusionReason
    duplicate_of: str | None = None


class CanonicalEvidence(FrozenModel):
    """The evidence that counts, one record per piece of evidence.

    Attributes:
        counted: Records that count, each merged with its copies.
        excluded: Records that do not count, with the reason.
    """

    counted: tuple[Evidence, ...]
    excluded: tuple[ExcludedEvidence, ...]


_VERIFICATION_WEIGHT = {
    VerificationStatus.VERIFIED: 1.0,
    VerificationStatus.UNVERIFIED: 0.6,
    VerificationStatus.DISPUTED: 0.2,
    VerificationStatus.REJECTED: 0.0,
}
_SEVERE = frozenset({RiskLevel.HIGH, RiskLevel.CRITICAL})


_SEVERITY_ORDER = (RiskLevel.LOW, RiskLevel.MEDIUM, RiskLevel.HIGH, RiskLevel.CRITICAL)
_DECISION_ORDER = (
    VerificationStatus.UNVERIFIED,
    VerificationStatus.VERIFIED,
    VerificationStatus.DISPUTED,
    VerificationStatus.REJECTED,
)


def canonical_evidence(evidence: Iterable[Evidence]) -> CanonicalEvidence:
    """Merge copies of the same evidence and drop rejected evidence.

    Records with the same `Evidence.content_fingerprint` are copies of one
    piece of evidence, so they count once however often, by whom or under
    which subjects they were recorded. The merged record keeps the identifier
    and content of the earliest copy and combines what the copies add:

    * verification: the latest copy that carries a decision (verified,
      disputed or rejected) wins; ties take the most conservative decision
      and unverified copies add no information;
    * severity: the highest, so a later critical report is never lost;
    * source credibility: the lowest, so copies cannot raise it;
    * reproducibility: the latest known result.

    Evidence whose merged verification is rejected does not count. Distinct
    observations, for example the same summary from other origins, under
    other conditions or at another time, are never merged.
    """
    groups: dict[str, list[Evidence]] = {}
    for record in sorted(evidence, key=lambda item: (item.recorded_at.astimezone(UTC), item.id)):
        content = record.content_fingerprint
        # Older records hashed their local timestamp; pattern analysis has a versioned identity.
        if record.observed_at.utcoffset() and analysis_evidence_reference(record) is None:
            content = _observation_fingerprint(record, record.origin_sources)
        groups.setdefault(content, []).append(record)
    counted: list[Evidence] = []
    excluded: list[ExcludedEvidence] = []
    for content, copies in groups.items():
        first, *rest = copies
        decision = max(
            (c for c in copies if c.verification is not VerificationStatus.UNVERIFIED),
            key=lambda c: (c.recorded_at.astimezone(UTC), _DECISION_ORDER.index(c.verification)),
            default=first,
        )
        known = [c.reproducible for c in copies if c.reproducible is not None]
        merged = first.model_copy(
            update={
                "content_fingerprint": content,
                "verification": decision.verification,
                "severity": max((c.severity for c in copies), key=_SEVERITY_ORDER.index),
                "source_credibility": min(c.source_credibility for c in copies),
                "reproducible": known[-1] if known else None,
            }
        )
        if merged.verification is VerificationStatus.REJECTED:
            excluded.extend(
                ExcludedEvidence(evidence_id=c.id, reason=ExclusionReason.REJECTED) for c in copies
            )
            continue
        counted.append(merged)
        excluded.extend(
            ExcludedEvidence(
                evidence_id=c.id, reason=ExclusionReason.DUPLICATE, duplicate_of=first.id
            )
            for c in rest
        )
    return CanonicalEvidence(counted=tuple(counted), excluded=tuple(excluded))


def assess_evidence(
    evidence: Iterable[Evidence] | CanonicalEvidence, *, now: datetime, half_life: timedelta
) -> EvidenceAssessment:
    """Assess the evidence about one subject.

    The assessment uses `canonical_evidence`: copies count once, rejected
    evidence is ignored, independence counts distinct origin sources, and
    contradicting evidence is retained and reduces strength instead of being
    discarded.
    """
    canonical = (
        evidence if isinstance(evidence, CanonicalEvidence) else canonical_evidence(evidence)
    )
    supporting = [e for e in canonical.counted if e.relation is EvidenceRelation.SUPPORTS]
    contradicting = [e for e in canonical.counted if e.relation is EvidenceRelation.CONTRADICTS]

    def weight(record: Evidence) -> float:
        return _size(record) * record.source_credibility * _VERIFICATION_WEIGHT[record.verification]

    assessed_at = now.astimezone(UTC)

    def recency(record: Evidence) -> float:
        age = max((assessed_at - record.observed_at.astimezone(UTC)).total_seconds(), 0.0)
        return 0.5 ** (age / half_life.total_seconds())

    sources = {source for record in supporting for source in record.origin_sources}
    sample = sum(_size(record) for record in supporting)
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
        duplicates_ignored=sum(e.reason is ExclusionReason.DUPLICATE for e in canonical.excluded),
        independent_sources=len(sources),
        sample_size=sample,
        verified_share=round(verified, 6),
        mean_credibility=round(credibility, 6),
        recency=round(recent, 6),
        reproducible_share=round(reproducible, 6),
        contradiction_share=round(contradiction_share, 6),
        critical_contradictions=sum(r.severity in _SEVERE for r in contradicting),
        newest_evidence_at=max(
            (r.observed_at for r in supporting), key=lambda at: at.astimezone(UTC), default=None
        ),
        assessed_at=now,
    )


def _size(record: Evidence) -> int:
    if record.statistic is not None:
        return record.statistic.sample_size
    if record.trend is not None:
        return record.trend.points
    return 1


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
    evidence: Iterable[Evidence] | CanonicalEvidence, assessment: EvidenceAssessment
) -> ClaimConfidence:
    """Return the confidence of a claim given its evidence.

    The evidence is reduced with `canonical_evidence`, exactly as for
    `assess_evidence`, so copies never add statistical weight.

    Statistical evidence is never pooled across incompatible populations:

    * Statistics with a comparison population are compared each with its own
      baseline. One statistic yields the one-sided two-proportion z-test
      confidence that its rate is higher than its baseline; several are
      combined with the Cochran-Mantel-Haenszel test, which compares within
      each population and so cannot reverse a conclusion by mixing them. A
      rate below its baseline therefore gives low confidence in the claim.
      Confidence concerns the claim, not whether its outcome is desirable:
      a credibly higher failure rate is strong support for a failure claim,
      and its direction is a deterioration. The result reports the
      `EffectDirection` in terms of the statistics' `OutcomePolarity`, or
      `EffectDirection.INCOMPARABLE` when their polarities differ.
    * Statistics without a comparison population are then left out of the
      comparison, because no baseline describes them; the result reports
      their size as ``uncompared_sample_size``. A missing baseline is never
      treated as zero.
    * Only when no statistic has a comparison population does the result
      use the Wilson lower bound of the pooled rate.

    Trend evidence yields the lowest one-sided t-test confidence in the
    direction of its slope. Other evidence yields a credibility-weighted
    estimate. Contradicting evidence always lowers confidence; the
    uncertainty reports the width of the plausible range of the rate.
    """
    canonical = (
        evidence if isinstance(evidence, CanonicalEvidence) else canonical_evidence(evidence)
    )
    supporting = [e for e in canonical.counted if e.relation is EvidenceRelation.SUPPORTS]
    stats = [e.statistic for e in supporting if e.statistic is not None]
    trends = [e.trend for e in supporting if e.trend is not None]
    penalty = 1 - assessment.contradiction_share
    if stats:
        compared = [s for s in stats if s.baseline_size]
        uncompared = [s for s in stats if not s.baseline_size]
        counted = compared or uncompared
        successes = sum(s.successes for s in counted)
        total = sum(s.sample_size for s in counted)
        low, high = wilson_interval(successes, total)
        direction: EffectDirection | None = None
        if compared:
            strata = [
                (s.successes, s.sample_size, s.baseline_successes, s.baseline_size)
                for s in compared
            ]
            value, difference, error = _stratified(strata)
            polarities = {s.polarity for s in compared}
            direction = (
                _oriented(_compare(value, difference, error), polarities.pop())
                if len(polarities) == 1
                else EffectDirection.INCOMPARABLE
            )
            method = "two_proportion_z_test" if len(compared) == 1 else "cochran_mantel_haenszel"
            total += sum(s.baseline_size for s in compared)
        else:
            value, method = low, "wilson_lower_bound"
        return ClaimConfidence(
            value=round(value * penalty, 6),
            uncertainty=round(high - low, 6),
            method=method,
            direction=direction,
            sample_size=total,
            uncompared_sample_size=sum(s.sample_size for s in uncompared) if compared else 0,
        )
    if trends:
        return ClaimConfidence(
            value=round(min(trend.confidence for trend in trends) * penalty, 6),
            uncertainty=round(1 - assessment.strength, 6),
            method="trend_t_test",
        )
    value = assessment.mean_credibility * (0.5 + 0.5 * assessment.verified_share) * penalty
    return ClaimConfidence(
        value=round(value, 6),
        uncertainty=round(1 - assessment.strength, 6),
        method="credibility_weighted",
    )


def _stratified(strata: Sequence[tuple[int, int, int, int]]) -> tuple[float, float, float]:
    """Compare rates with baselines within each stratum and combine the strata.

    Each stratum is ``(successes, total, baseline_successes, baseline_total)``
    with both totals positive. Returns the one-sided confidence that the rate
    is higher than the baseline (the Cochran-Mantel-Haenszel z statistic, which
    for one stratum equals the pooled two-proportion z-test), the
    Mantel-Haenszel weighted difference of rates, and its standard error.
    """
    excess = variance = weights = difference = spread = 0.0
    for successes, total, base_successes, base_total in strata:
        size = total + base_total
        consistent = successes + base_successes
        weight = total * base_total / size
        rate, base = successes / total, base_successes / base_total
        excess += successes - total * consistent / size
        variance += total * base_total * consistent * (size - consistent) / size**3
        weights += weight
        difference += weight * (rate - base)
        spread += weight**2 * (rate * (1 - rate) / total + base * (1 - base) / base_total)
    # Zero variance means every stratum is all-consistent or none-consistent, so rates are equal.
    higher = 0.5 if variance == 0 else NormalDist().cdf(excess / math.sqrt(variance))
    return higher, difference / weights, math.sqrt(spread) / weights


def _compare(
    higher: float, difference: float, error: float, level: float = 0.95, margin: float = 0.05
) -> EffectDirection:
    """Classify a rate against its baseline as higher, lower, equivalent or undecided."""
    if higher >= level:
        return EffectDirection.HIGHER
    if 1 - higher >= level:
        return EffectDirection.LOWER
    if abs(difference) + NormalDist().inv_cdf(level) * error < margin:
        return EffectDirection.NO_DIFFERENCE
    return EffectDirection.INSUFFICIENT_EVIDENCE


def _oriented(direction: EffectDirection, polarity: OutcomePolarity) -> EffectDirection:
    """Translate a higher or lower rate into a better or worse outcome."""
    better = {
        OutcomePolarity.BENEFICIAL: EffectDirection.HIGHER,
        OutcomePolarity.HARMFUL: EffectDirection.LOWER,
    }.get(polarity)
    if better is None or direction not in {EffectDirection.HIGHER, EffectDirection.LOWER}:
        return direction
    return EffectDirection.IMPROVEMENT if direction is better else EffectDirection.DETERIORATION


def difference_confidence(
    successes: int, total: int, base_successes: int, base_total: int
) -> float:
    """Return the one-sided confidence that the rate is higher than the baseline.

    This is the two-proportion z-test with a pooled standard error. Equal
    rates give 0.5, and a rate below the baseline gives less than 0.5, so a
    lower rate is never reported as confidence in a higher one.
    """
    return _stratified([(successes, total, base_successes, base_total)])[0]


def student_t_cdf(t: float, df: float) -> float:
    """Return the cumulative distribution function of Student's t at ``t``."""
    tail = 0.5 * _incomplete_beta(df / 2, 0.5, df / (df + t * t))
    return 1 - tail if t > 0 else tail


def student_t_quantile(p: float, df: float) -> float:
    """Return the ``p`` quantile of Student's t, for ``p`` of at least 0.5."""
    low, high = 0.0, 1.0
    while student_t_cdf(high, df) < p:
        low, high = high, high * 2
    for _ in range(100):
        middle = (low + high) / 2
        low, high = (middle, high) if student_t_cdf(middle, df) < p else (low, middle)
    return (low + high) / 2


def _incomplete_beta(a: float, b: float, x: float) -> float:
    """Regularized incomplete beta function for 0 < x <= 1 (continued fraction)."""
    if x >= 1:
        return 1.0
    front = math.exp(
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x)
    )
    if x < (a + 1) / (a + b + 2):
        return front * _beta_fraction(a, b, x) / a
    return 1 - front * _beta_fraction(b, a, 1 - x) / b


def _beta_fraction(a: float, b: float, x: float) -> float:
    tiny = 1e-300
    c, d = 1.0, 1 - (a + b) * x / (a + 1)
    d = 1 / (d if abs(d) > tiny else tiny)
    result = d
    m = 1
    while True:
        for numerator in (
            m * (b - m) * x / ((a + 2 * m - 1) * (a + 2 * m)),
            -(a + m) * (a + b + m) * x / ((a + 2 * m) * (a + 2 * m + 1)),
        ):
            d = 1 + numerator * d
            d = 1 / (d if abs(d) > tiny else tiny)
            c = 1 + numerator / c
            c = c if abs(c) > tiny else tiny
            result *= c * d
        if abs(c * d - 1) < 1e-15 or m >= 300:
            return result
        m += 1


def fit_trend(
    xs: Sequence[float], ys: Sequence[float], level: float = 0.95
) -> TrendStatistic | None:
    """Fit a least-squares line and describe its uncertainty.

    Returns ``None`` when no line can be fitted: fewer than three points,
    fewer than two distinct ``xs``, or constant ``ys``.
    """
    n = len(xs)
    if n < 3 or len(set(xs)) < 2 or len(set(ys)) < 2:
        return None
    slope, intercept = statistics.linear_regression(xs, ys)
    mean_x, mean_y = statistics.fmean(xs), statistics.fmean(ys)
    sxx = sum((x - mean_x) ** 2 for x in xs)
    syy = sum((y - mean_y) ** 2 for y in ys)
    sse = sum((y - intercept - slope * x) ** 2 for x, y in zip(xs, ys, strict=True))
    df = n - 2
    residual_std = math.sqrt(sse / df)
    error = residual_std / math.sqrt(sxx)
    if error == 0:
        confidence, margin = 1.0, 0.0
    else:
        confidence = student_t_cdf(abs(slope) / error, df)
        margin = student_t_quantile((1 + level) / 2, df) * error
    low, high = slope - margin, slope + margin
    if low > 0:
        direction = TrendDirection.INCREASING
    elif high < 0:
        direction = TrendDirection.DECREASING
    else:
        direction = TrendDirection.FLAT
    return TrendStatistic(
        points=n,
        slope=slope,
        slope_standard_error=error,
        slope_low=low,
        slope_high=high,
        r_squared=min(max(1 - sse / syy, 0.0), 1.0),
        residual_std=residual_std,
        direction=direction,
        confidence=confidence,
        robust=_robust(xs, ys, slope),
    )


def _robust(xs: Sequence[float], ys: Sequence[float], slope: float) -> bool:
    """Return whether every leave-one-out fit keeps the slope's sign."""
    for index in range(len(xs)):
        rest_x = [x for i, x in enumerate(xs) if i != index]
        rest_y = [y for i, y in enumerate(ys) if i != index]
        if len(set(rest_x)) < 2:
            return False
        if statistics.linear_regression(rest_x, rest_y).slope * slope <= 0:
            return False
    return True


def effect_direction(
    successes: int,
    total: int,
    base_successes: int,
    base_total: int,
    *,
    polarity: OutcomePolarity = OutcomePolarity.BENEFICIAL,
    level: float = 0.95,
    margin: float = 0.05,
) -> EffectDirection:
    """Classify a rate against a baseline, as a better or worse outcome given its polarity.

    A credible difference requires one-sided confidence of at least ``level``
    in that direction. A higher beneficial rate or a lower harmful rate is an
    improvement; the reverse is a deterioration; a neutral rate is only
    higher or lower. No difference requires the two one-sided tests of
    equivalence: the ``level`` confidence interval of the difference
    (unpooled standard error) lies within ``margin`` of zero. Anything else
    is insufficient evidence.
    """
    if total <= 0 or base_total <= 0:
        return EffectDirection.INSUFFICIENT_EVIDENCE
    higher, difference, error = _stratified([(successes, total, base_successes, base_total)])
    return _oriented(_compare(higher, difference, error, level, margin), polarity)


__all__ = [
    "ANALYSIS_SOURCE",
    "CanonicalEvidence",
    "ClaimConfidence",
    "EffectDirection",
    "Evidence",
    "EvidenceAssessment",
    "EvidenceGrade",
    "EvidenceInput",
    "EvidenceRelation",
    "EvidenceType",
    "ExcludedEvidence",
    "ExclusionReason",
    "OutcomePolarity",
    "Statistic",
    "TrendDirection",
    "TrendStatistic",
    "assess_evidence",
    "canonical_evidence",
    "claim_confidence",
    "difference_confidence",
    "effect_direction",
    "fit_trend",
    "student_t_cdf",
    "student_t_quantile",
    "wilson_interval",
]
