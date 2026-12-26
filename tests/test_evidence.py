"""Evidence records, assessment and claim confidence."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, override
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pytest
from pydantic import ValidationError

from learnweave.core import Provenance, SourceKind
from learnweave.core.models import (
    CollectionMethod,
    ModelProvenance,
    RiskLevel,
    Volatility,
    fingerprint,
)
from learnweave.errors import ConflictError
from learnweave.evidence import (
    AssessEvidenceRequest,
    EffectDirection,
    Evidence,
    EvidenceGrade,
    EvidenceInput,
    EvidenceRelation,
    EvidenceType,
    RecordEvidenceRequest,
    Statistic,
)
from learnweave.evidence.models import (
    ANALYSIS_SOURCE,
    ExclusionReason,
    OutcomePolarity,
    PendingEvidenceReview,
    assess_evidence,
    canonical_evidence,
    claim_confidence,
    difference_confidence,
    effect_direction,
    fit_trend,
    student_t_cdf,
    student_t_quantile,
    wilson_interval,
)
from learnweave.experiences import VerificationStatus
from learnweave.repositories.base import Store
from learnweave.repositories.memory import InMemoryRepository
from learnweave.temporal.assessment import assess_freshness, schedule
from tests.support import SCOPE, START, RacingRepository, active_procedure, current, provenance

if TYPE_CHECKING:
    from collections.abc import Sequence

    from learnweave import LearnWeave
    from learnweave.repositories.base import Operation, Record
    from tests.conftest import Factory
    from tests.support import Clock

NOW = START + timedelta(days=2)
HALF_LIFE = timedelta(days=90)


def item(**overrides: Any) -> EvidenceInput:
    fields: dict[str, Any] = {
        "type": EvidenceType.EXPERIMENT,
        "subject_ids": ("kn-1",),
        "summary": "Chaos test: injected 503s recovered with the procedure",
        "provenance": provenance("chaos-suite", SourceKind.AUTOMATION),
        "source_credibility": 0.9,
        "verification": VerificationStatus.VERIFIED,
        "observed_at": NOW,
        "statistic": Statistic(sample_size=40, successes=39),
        "origin_sources": ("lab-a", "lab-b", "lab-c"),
    }
    return EvidenceInput.model_validate(fields | overrides)


def record(index: int, **overrides: Any) -> Evidence:
    return Evidence.from_input(f"evd-{index}", SCOPE, item(**overrides), NOW)


def assess(*records: Evidence) -> Any:
    return assess_evidence(records, now=NOW, half_life=HALF_LIFE)


@pytest.mark.parametrize(
    "counts",
    [
        {"sample_size": 3, "successes": 4},
        {"sample_size": 3, "successes": 1, "baseline_size": 2, "baseline_successes": 3},
    ],
)
def test_statistic_rejects_more_successes_than_observations(counts: dict[str, int]) -> None:
    with pytest.raises(ValidationError, match="cannot exceed"):
        Statistic(**counts)


def test_statistic_rate() -> None:
    assert Statistic(sample_size=8, successes=6).rate == 0.75


@pytest.mark.parametrize(
    "source",
    [
        Provenance(source_id="gpt", source_kind=SourceKind.MODEL),
        Provenance(
            source_id="gpt",
            source_kind=SourceKind.MODEL,
            model=ModelProvenance(model="m", task="t", template_version="1", output_schema="s"),
        ),
        Provenance(
            source_id="analyst",
            source_kind=SourceKind.HUMAN,
            method=CollectionMethod.MODEL_EXTRACTION,
        ),
    ],
)
def test_model_output_is_not_evidence(source: Provenance) -> None:
    with pytest.raises(ValidationError, match="cannot be recorded as evidence"):
        item(provenance=source)


def test_origin_sources_default_to_the_provider_and_are_normalised() -> None:
    assert record(1, origin_sources=()).origin_sources == ("chaos-suite",)
    assert record(2, origin_sources=("b", "a", "b")).origin_sources == ("a", "b")


def test_copies_are_not_independent_and_rejected_evidence_is_ignored() -> None:
    original = record(1)
    forwarded = record(2, provenance=provenance("agent-7"), type=EvidenceType.EXTERNAL_REPORT)
    rejected = record(3, summary="fabricated", verification=VerificationStatus.REJECTED)
    assert forwarded.content_fingerprint == original.content_fingerprint

    alone = assess(original)
    with_copies = assess(original, forwarded, rejected)

    assert with_copies.supporting == 1
    assert with_copies.duplicates_ignored == 1
    assert with_copies.strength == alone.strength
    assert with_copies.independent_sources == 3


def test_the_same_evidence_with_a_later_verification_decision_counts_once_with_it() -> None:
    unverified = record(1, verification=VerificationStatus.UNVERIFIED, reproducible=True)
    verified = record(2, verification=VerificationStatus.VERIFIED, source_credibility=0.95)
    resubmitted = record(3, verification=VerificationStatus.UNVERIFIED, reproducible=False)

    canonical = canonical_evidence([resubmitted, verified, unverified])

    (merged,) = canonical.counted
    assert merged.id == "evd-1"
    assert merged.verification is VerificationStatus.VERIFIED
    assert merged.source_credibility == 0.9
    assert merged.reproducible is False
    assert {(e.evidence_id, e.duplicate_of) for e in canonical.excluded} == {
        ("evd-2", "evd-1"),
        ("evd-3", "evd-1"),
    }
    assert assess(unverified, verified, resubmitted).verified_share == 1


def test_a_later_rejection_of_the_same_evidence_removes_it() -> None:
    accepted = record(1)
    rejected = record(2, verification=VerificationStatus.REJECTED)

    canonical = canonical_evidence([accepted, rejected])

    assert canonical.counted == ()
    assert {(e.evidence_id, e.reason) for e in canonical.excluded} == {
        ("evd-1", ExclusionReason.REJECTED),
        ("evd-2", ExclusionReason.REJECTED),
    }
    assert assess(accepted, rejected).supporting == 0


def test_conflicting_simultaneous_decisions_do_not_depend_on_record_id() -> None:
    rejected = record(1, verification=VerificationStatus.REJECTED)
    accepted = record(2, verification=VerificationStatus.VERIFIED)

    assert canonical_evidence([accepted, rejected]).counted == ()
    later_accepted = accepted.evolve(recorded_at=NOW + timedelta(seconds=1))
    assert assess(rejected, later_accepted).verified_share == 1


def test_a_later_critical_report_of_the_same_contradiction_is_not_lost() -> None:
    against: dict[str, Any] = {"relation": EvidenceRelation.CONTRADICTS, "statistic": None}
    minor = record(1, **against, severity=RiskLevel.LOW)
    critical = record(2, **against, severity=RiskLevel.CRITICAL)

    contradicted = assess(record(3, summary="support"), minor, critical)

    assert contradicted.contradicting == 1
    assert contradicted.duplicates_ignored == 1
    assert contradicted.critical_contradictions == 1
    assert canonical_evidence([minor, critical]).counted[0].severity is RiskLevel.CRITICAL


@pytest.mark.parametrize(
    "change",
    [
        {"origin_sources": ("lab-z",)},
        {"context": {"region": "eu-west-1"}},
        {"observed_at": NOW - timedelta(days=1)},
        {"statistic": Statistic(sample_size=40, successes=30)},
        {"relation": EvidenceRelation.CONTRADICTS},
    ],
)
def test_distinct_observations_are_never_merged(change: dict[str, Any]) -> None:
    assert len(canonical_evidence([record(1), record(2, **change)]).counted) == 2


def test_duplicate_statistics_do_not_inflate_confidence() -> None:
    small = Statistic(sample_size=8, successes=7)
    once = [record(1, statistic=small)]
    copies = [record(i, statistic=small, subject_ids=(f"kn-{i}", "kn-1")) for i in range(1, 6)]

    alone = claim_confidence(once, assess(*once))
    repeated = claim_confidence(copies, assess(*copies))

    assert repeated == alone
    assert assess(*copies).sample_size == 8


def test_observation_copies_count_once_across_timezone_offsets() -> None:
    original = record(1)
    local = record(2, observed_at=NOW.astimezone(timezone(timedelta(hours=-5))))
    data = local.model_dump(mode="json")
    legacy = local.evolve(
        content_fingerprint=fingerprint(
            [
                data["relation"],
                data["summary"],
                data["statistic"],
                data["trend"],
                data["origin_sources"],
                data["context"],
                data["observed_at"],
            ]
        )
    )

    assert original.content_fingerprint == local.content_fingerprint
    assessment = assess(original, legacy)
    assert (assessment.supporting, assessment.duplicates_ignored, assessment.sample_size) == (
        1,
        1,
        40,
    )


def test_independent_origins_strengthen_evidence() -> None:
    single = assess(record(1, origin_sources=("lab-a",)))
    independent = assess(
        record(1, origin_sources=("lab-a",)),
        record(2, summary="Replicated elsewhere", origin_sources=("lab-b",)),
    )
    assert independent.independent_sources == 2
    assert independent.sample_size == 80
    assert independent.strength > single.strength


def test_contradictions_are_retained_and_reduce_strength() -> None:
    support = record(1)
    minor: dict[str, Any] = {
        "relation": EvidenceRelation.CONTRADICTS,
        "summary": "Recovery failed once",
        "statistic": Statistic(sample_size=10, successes=10),
    }
    critical = record(
        3,
        relation=EvidenceRelation.CONTRADICTS,
        summary="Retry storm took the API down",
        severity=RiskLevel.CRITICAL,
        statistic=None,
    )
    clean = assess(support)
    contradicted = assess(support, record(2, **minor), critical, record(4, **minor))

    assert contradicted.contradicting == 2
    assert contradicted.duplicates_ignored == 1
    assert contradicted.critical_contradictions == 1
    assert 0 < contradicted.contradiction_share < 1
    assert contradicted.strength < clean.strength
    assert clean.contradiction_share == 0


def test_without_supporting_evidence_strength_is_zero() -> None:
    empty = assess()
    assert (empty.strength, empty.grade, empty.recency) == (0, EvidenceGrade.INSUFFICIENT, 0)
    assert empty.newest_evidence_at is None
    assert empty.contradiction_share == 0

    only_against = assess(record(1, relation=EvidenceRelation.CONTRADICTS))
    assert only_against.strength == 0
    assert only_against.contradiction_share == 1


@pytest.mark.parametrize(
    ("overrides", "grade"),
    [
        ({"statistic": None, "origin_sources": ("lab-a",)}, EvidenceGrade.INSUFFICIENT),
        ({"origin_sources": ("lab-a",)}, EvidenceGrade.WEAK),
        ({}, EvidenceGrade.MODERATE),
        (
            {
                "statistic": Statistic(sample_size=1000, successes=990),
                "origin_sources": tuple(f"lab-{i}" for i in range(10)),
                "source_credibility": 1.0,
            },
            EvidenceGrade.STRONG,
        ),
    ],
)
def test_strength_grades(overrides: dict[str, Any], grade: EvidenceGrade) -> None:
    assert assess(record(1, **overrides)).grade is grade


def test_old_and_unverified_evidence_counts_less() -> None:
    fresh = assess(record(1))
    old = assess(record(1, observed_at=NOW - HALF_LIFE))
    future = assess(record(1, observed_at=NOW + timedelta(days=1)))
    unverified = assess(record(1, verification=VerificationStatus.UNVERIFIED, reproducible=True))

    assert old.recency == 0.5
    assert old.strength < fresh.strength
    assert future.recency == 1
    assert unverified.verified_share == 0
    assert unverified.reproducible_share == 1
    assert unverified.strength < fresh.strength
    assert old.newest_evidence_at == NOW - HALF_LIFE


def test_wilson_interval() -> None:
    assert wilson_interval(0, 0) == (0.0, 1.0)
    low, high = wilson_interval(39, 40)
    assert 0.85 < low < 39 / 40 < high <= 1
    assert wilson_interval(0, 10)[0] == 0
    assert wilson_interval(10, 10)[1] == pytest.approx(1)


def test_difference_confidence_is_one_sided() -> None:
    assert difference_confidence(10, 10, 10, 10) == 0.5
    assert difference_confidence(0, 10, 0, 10) == 0.5
    assert difference_confidence(5, 10, 5, 10) == 0.5
    better = difference_confidence(39, 40, 5, 40)
    worse = difference_confidence(5, 40, 39, 40)
    assert better > 0.99
    assert worse < 0.01
    assert better + worse == pytest.approx(1)


@pytest.mark.parametrize(
    ("counts", "direction"),
    [
        ((39, 40, 5, 40), EffectDirection.IMPROVEMENT),
        ((5, 40, 39, 40), EffectDirection.DETERIORATION),
        ((180, 200, 30, 50), EffectDirection.IMPROVEMENT),
        ((30, 50, 180, 200), EffectDirection.DETERIORATION),
        ((900, 1000, 3605, 4000), EffectDirection.NO_DIFFERENCE),
        ((4, 5, 3, 5), EffectDirection.INSUFFICIENT_EVIDENCE),
        ((9, 10, 1, 1), EffectDirection.INSUFFICIENT_EVIDENCE),
        ((1, 1, 0, 0), EffectDirection.INSUFFICIENT_EVIDENCE),
    ],
)
def test_effect_direction(counts: tuple[int, int, int, int], direction: EffectDirection) -> None:
    assert effect_direction(*counts) is direction


@pytest.mark.parametrize(
    ("successes", "baseline", "direction"),
    [(38, 10, EffectDirection.IMPROVEMENT), (10, 38, EffectDirection.DETERIORATION)],
)
def test_a_harmful_difference_is_not_confidence_in_improvement(
    successes: int, baseline: int, direction: EffectDirection
) -> None:
    evidence = [
        record(
            1,
            statistic=Statistic(
                sample_size=40, successes=successes, baseline_size=40, baseline_successes=baseline
            ),
        )
    ]
    confidence = claim_confidence(evidence, assess(*evidence))
    assert confidence.direction is direction
    assert (confidence.value > 0.99) is (direction is EffectDirection.IMPROVEMENT)
    assert (confidence.value < 0.01) is (direction is EffectDirection.DETERIORATION)


def test_claim_confidence_from_a_baseline_comparison() -> None:
    evidence = [
        record(
            1,
            statistic=Statistic(
                sample_size=40, successes=38, baseline_size=40, baseline_successes=10
            ),
        )
    ]
    confidence = claim_confidence(evidence, assess(*evidence))
    assert confidence.method == "two_proportion_z_test"
    assert confidence.value > 0.99
    assert confidence.value == round(difference_confidence(38, 40, 10, 40), 6)
    assert (confidence.sample_size, confidence.uncompared_sample_size) == (80, 0)


def compared(observed: int, baseline: int) -> Statistic:
    return Statistic(
        sample_size=100, successes=observed, baseline_size=100, baseline_successes=baseline
    )


def test_a_statistic_without_baseline_cannot_distort_a_baseline_comparison() -> None:
    alone = [record(1, statistic=compared(60, 50))]
    mixed = [
        *alone,
        record(2, summary="unbaselined", statistic=Statistic(sample_size=100, successes=100)),
    ]

    reference = claim_confidence(alone, assess(*alone))
    confidence = claim_confidence(mixed, assess(*mixed))

    assert confidence.method == "two_proportion_z_test"
    assert confidence.value == reference.value == round(difference_confidence(60, 100, 50, 100), 6)
    assert confidence.value < 0.95 < difference_confidence(160, 200, 50, 100)
    assert effect_direction(160, 200, 50, 100) is EffectDirection.IMPROVEMENT
    assert confidence.direction is reference.direction is EffectDirection.INSUFFICIENT_EVIDENCE
    assert confidence.uncertainty == reference.uncertainty
    assert (confidence.sample_size, confidence.uncompared_sample_size) == (200, 100)


def test_a_missing_baseline_is_not_a_zero_baseline() -> None:
    evidence = [
        record(1, statistic=compared(20, 60)),
        record(2, summary="no baseline", statistic=Statistic(sample_size=500, successes=500)),
    ]
    confidence = claim_confidence(evidence, assess(*evidence))
    assert confidence.direction is EffectDirection.DETERIORATION
    assert confidence.value < 0.01


def test_several_populations_are_compared_within_each_population() -> None:
    # Simpson's paradox: each population improves on its own baseline, yet
    # pooling all counts would show a lower observed rate than baseline rate.
    first = Statistic(sample_size=87, successes=81, baseline_size=270, baseline_successes=234)
    second = Statistic(sample_size=263, successes=192, baseline_size=80, baseline_successes=55)
    evidence = [record(1, statistic=first), record(2, summary="second site", statistic=second)]

    confidence = claim_confidence(evidence, assess(*evidence))

    assert difference_confidence(81 + 192, 87 + 263, 234 + 55, 270 + 80) < 0.1
    assert confidence.method == "cochran_mantel_haenszel"
    assert confidence.value > 0.5
    assert confidence.direction is not EffectDirection.DETERIORATION
    assert (confidence.sample_size, confidence.uncompared_sample_size) == (700, 0)


def test_combined_comparisons_strengthen_consistent_populations() -> None:
    one = [record(1, statistic=compared(60, 50))]
    two = [*one, record(2, summary="replication", statistic=compared(61, 50))]
    single = claim_confidence(one, assess(*one))
    combined = claim_confidence(two, assess(*two))
    assert single.direction is EffectDirection.INSUFFICIENT_EVIDENCE
    assert combined.value > single.value
    assert combined.direction is EffectDirection.IMPROVEMENT


def test_statistics_of_different_polarity_are_incomparable() -> None:
    harmful = compared(70, 10).evolve(polarity=OutcomePolarity.HARMFUL)
    evidence = [record(1, statistic=compared(90, 50)), record(2, summary="b", statistic=harmful)]
    confidence = claim_confidence(evidence, assess(*evidence))
    assert confidence.direction is EffectDirection.INCOMPARABLE
    assert confidence.value > 0.99


def test_identical_populations_show_no_difference() -> None:
    evidence = [record(1, statistic=compared(100, 100))]
    confidence = claim_confidence(evidence, assess(*evidence))
    assert confidence.value == 0.5
    assert confidence.direction is EffectDirection.NO_DIFFERENCE


def test_a_statistic_needs_a_positive_sample() -> None:
    with pytest.raises(ValidationError):
        Statistic.model_validate_json('{"sample_size": 0, "successes": 0}')


@pytest.mark.parametrize(
    ("polarity", "counts", "direction"),
    [
        (OutcomePolarity.BENEFICIAL, (90, 100, 50, 100), EffectDirection.IMPROVEMENT),
        (OutcomePolarity.BENEFICIAL, (50, 100, 90, 100), EffectDirection.DETERIORATION),
        (OutcomePolarity.HARMFUL, (70, 100, 10, 100), EffectDirection.DETERIORATION),
        (OutcomePolarity.HARMFUL, (10, 100, 70, 100), EffectDirection.IMPROVEMENT),
        (OutcomePolarity.NEUTRAL, (70, 100, 10, 100), EffectDirection.HIGHER),
        (OutcomePolarity.NEUTRAL, (10, 100, 70, 100), EffectDirection.LOWER),
        (OutcomePolarity.HARMFUL, (900, 1000, 3605, 4000), EffectDirection.NO_DIFFERENCE),
        (OutcomePolarity.HARMFUL, (4, 5, 3, 5), EffectDirection.INSUFFICIENT_EVIDENCE),
        (OutcomePolarity.HARMFUL, (1, 1, 0, 0), EffectDirection.INSUFFICIENT_EVIDENCE),
    ],
)
def test_effect_direction_follows_outcome_polarity(
    polarity: OutcomePolarity, counts: tuple[int, int, int, int], direction: EffectDirection
) -> None:
    assert effect_direction(*counts, polarity=polarity) is direction


def test_failure_and_success_claims_with_equal_rates_have_opposite_directions() -> None:
    success = record(1, statistic=compared(70, 10))
    failure = record(2, statistic=compared(70, 10).evolve(polarity=OutcomePolarity.HARMFUL))
    for_success = claim_confidence([success], assess(success))
    for_failure = claim_confidence([failure], assess(failure))
    assert for_success.value == for_failure.value
    assert for_success.direction is EffectDirection.IMPROVEMENT
    assert for_failure.direction is EffectDirection.DETERIORATION


def test_statistic_polarity_survives_serialization() -> None:
    evidence = record(1, statistic=compared(70, 10).evolve(polarity=OutcomePolarity.HARMFUL))
    restored = Evidence.model_validate_json(evidence.model_dump_json())
    assert restored.statistic is not None
    assert restored.statistic.polarity is OutcomePolarity.HARMFUL
    assert Statistic(sample_size=1, successes=1).polarity is OutcomePolarity.BENEFICIAL


def test_claim_confidence_from_pooled_statistics_is_the_wilson_lower_bound() -> None:
    evidence = [
        record(1),
        record(2, summary="second run", statistic=Statistic(sample_size=10, successes=10)),
        record(
            3,
            summary="fake",
            verification=VerificationStatus.REJECTED,
            statistic=Statistic(sample_size=100, successes=0),
        ),
        record(4, summary="text only", statistic=None),
    ]
    confidence = claim_confidence(evidence, assess(*evidence))
    low, high = wilson_interval(49, 50)
    assert confidence.method == "wilson_lower_bound"
    assert confidence.value == round(low, 6)
    assert confidence.uncertainty == round(high - low, 6)


def test_claim_confidence_without_statistics_is_credibility_weighted() -> None:
    evidence = [record(1, statistic=None, source_credibility=0.8)]
    assessment = assess(*evidence)
    confidence = claim_confidence(evidence, assessment)
    assert confidence.method == "credibility_weighted"
    assert confidence.value == 0.8
    assert confidence.uncertainty == round(1 - assessment.strength, 6)


def test_contradictions_lower_claim_confidence() -> None:
    support = record(1)
    against = record(2, relation=EvidenceRelation.CONTRADICTS, summary="did not recover")
    clean = claim_confidence([support], assess(support))
    contested = claim_confidence([support, against], assess(support, against))
    assert contested.value == pytest.approx(clean.value / 2, abs=1e-6)


async def test_recording_is_idempotent_and_triggers_reassessment(
    lw: LearnWeave, clock: Clock
) -> None:
    active = await active_procedure(lw, clock, evidence=False)
    request = RecordEvidenceRequest(scope=SCOPE, evidence=(item(subject_ids=(active.id,)),))

    first = await lw.evidence.record(request)
    clock.advance(hours=1)
    again = await lw.evidence.record(request)

    assert first.reassessed == again.reassessed == (active.id,)
    assert [e.id for e in first.evidence] == [e.id for e in again.evidence]
    assert again.evidence[0].recorded_at == first.evidence[0].recorded_at
    report = await lw.evidence.assess(AssessEvidenceRequest(scope=SCOPE, subject_id=active.id))
    assert [e.id for e in report.evidence] == [first.evidence[0].id]


async def test_overlapping_evidence_batches_keep_the_winners_timestamp(
    make: Factory, clock: Clock
) -> None:
    repository = RacingRepository()
    lw = await make(repository=repository)
    shared = item()
    unique = item(summary="Separate observation")
    first_attempt_at = clock()

    async def competitor() -> object:
        clock.advance(seconds=1)
        return await lw.evidence.record(RecordEvidenceRequest(scope=SCOPE, evidence=(shared,)))

    repository.race = (Evidence.KIND, competitor)
    result = await lw.evidence.record(
        RecordEvidenceRequest(scope=SCOPE, evidence=(shared, unique, shared))
    )
    won, added, repeated = result.evidence
    assert won == repeated
    assert won.recorded_at == clock()
    assert added.recorded_at == first_attempt_at
    report = await lw.evidence.assess(AssessEvidenceRequest(scope=SCOPE, subject_id="kn-1"))
    assert {e.id for e in report.evidence} == {won.id, added.id}
    assert report.assessment.duplicates_ignored == 0


@pytest.mark.parametrize("winner", ["different", "review-only"])
async def test_evidence_conflicting_with_a_different_winner_is_refused(
    make: Factory, winner: str
) -> None:
    class Hijacked(InMemoryRepository):
        """Commits a different record under the evidence id before the first evidence write."""

        armed = True

        @override
        async def commit(self, operations: Sequence[Operation]) -> None:
            if self.armed and any(op.kind == Evidence.KIND for op in operations):
                self.armed = False
                (evidence_id,) = {op.id for op in operations if op.kind == Evidence.KIND}
                rival: Record = (
                    Evidence.from_input(evidence_id, SCOPE, item(summary="Tampered"), NOW)
                    if winner == "different"
                    else PendingEvidenceReview(id=evidence_id, scope=SCOPE, subject_ids=("kn-2",))
                )
                await super().commit([Store.insert(rival)])
            await super().commit(operations)

    lw = await make(repository=Hijacked())

    with pytest.raises(ConflictError):
        await lw.evidence.record(RecordEvidenceRequest(scope=SCOPE, evidence=(item(),)))


async def test_pattern_analysis_source_name_alone_does_not_exclude_evidence(
    lw: LearnWeave, clock: Clock
) -> None:
    artifact = await active_procedure(lw, clock, evidence=False)
    result = await lw.evidence.record(
        RecordEvidenceRequest(
            scope=SCOPE,
            evidence=(
                item(
                    subject_ids=(artifact.id,),
                    provenance=provenance(ANALYSIS_SOURCE, SourceKind.EXTERNAL_SYSTEM),
                ),
            ),
        )
    )
    assert result.reassessed == (artifact.id,)
    updated = await current(lw, artifact.id)
    assert updated.evidence.supporting == artifact.evidence.supporting + 1


async def test_temporal_evidence_age_and_review_use_elapsed_time_across_offset_changes(
    lw: LearnWeave, clock: Clock
) -> None:
    try:
        eastern = ZoneInfo("America/New_York")
    except ZoneInfoNotFoundError:
        pytest.skip("IANA timezone data unavailable")
    artifact = await active_procedure(lw, clock, evidence=False)
    anchor = datetime(2026, 3, 7, 12, tzinfo=eastern)
    at = datetime(2026, 3, 8, 12, tzinfo=eastern)
    artifact = artifact.evolve(
        temporal=artifact.temporal.evolve(last_validated_at=anchor),
        evidence=artifact.evidence.evolve(newest_evidence_at=anchor),
    )
    profile = lw.config.temporal.profiles[artifact.volatility]

    freshness = assess_freshness(lw.config.temporal, artifact, at=at)
    renewed = schedule(lw.config.temporal, artifact, now=anchor)
    assert freshness.evidence_age_days == pytest.approx(23 / 24, abs=0.001)
    assert renewed.review_after == anchor.astimezone(UTC) + profile.review_interval
    evidence = record(1, observed_at=anchor)
    recency = assess_evidence([evidence], now=at, half_life=timedelta(days=1)).recency
    assert recency == pytest.approx(0.5 ** (23 / 24), abs=1e-6)


async def test_a_report_shows_exactly_the_evidence_it_counted(lw: LearnWeave) -> None:
    copy = {"subject_ids": ("kn-9",), "statistic": None, "origin_sources": ("lab-a",)}
    recorded = await lw.evidence.record(
        RecordEvidenceRequest(
            scope=SCOPE,
            evidence=(
                item(**copy, verification=VerificationStatus.UNVERIFIED),
                item(**copy, verification=VerificationStatus.VERIFIED),
                item(**copy, summary="fabricated", verification=VerificationStatus.REJECTED),
                item(**copy | {"summary": "replicated", "origin_sources": ("lab-b",)}),
            ),
        )
    )
    first, second, rejected, replicated = (e.id for e in recorded.evidence)

    report = await lw.evidence.assess(AssessEvidenceRequest(scope=SCOPE, subject_id="kn-9"))

    assert {e.id for e in report.evidence} == {min(first, second), replicated}
    (merged,) = (e for e in report.evidence if e.id != replicated)
    assert merged.verification is VerificationStatus.VERIFIED
    assert report.assessment.supporting == len(report.evidence)
    assert report.assessment.independent_sources == len(
        {source for e in report.evidence for source in e.origin_sources}
    )
    assert report.assessment.verified_share == 1
    assert report.confidence == claim_confidence(report.evidence, report.assessment)
    reasons = {e.evidence_id: (e.reason, e.duplicate_of) for e in report.excluded}
    assert reasons[rejected] == (ExclusionReason.REJECTED, None)
    duplicate = ({first, second} - {merged.id}).pop()
    assert reasons[duplicate] == (ExclusionReason.DUPLICATE, merged.id)
    assert len(report.excluded) == 2


async def test_assessment_uses_the_volatility_half_life(lw: LearnWeave, clock: Clock) -> None:
    old = item(observed_at=clock() - timedelta(days=30))
    result = await lw.evidence.record(RecordEvidenceRequest(scope=SCOPE, evidence=(old,)))
    assert result.reassessed == ()

    stable, volatile = [
        await lw.evidence.assess(
            AssessEvidenceRequest(scope=SCOPE, subject_id="kn-1", volatility=volatility)
        )
        for volatility in (Volatility.STABLE, Volatility.VOLATILE)
    ]
    assert stable.assessment.strength > volatile.assessment.strength
    assert stable.confidence == volatile.confidence
    assert stable.subject_id == "kn-1"
    missing = await lw.evidence.assess(AssessEvidenceRequest(scope=SCOPE, subject_id="nothing"))
    assert missing.evidence == ()
    assert missing.assessment.strength == 0


def test_recorded_evidence_must_name_its_subjects() -> None:
    item = EvidenceInput(
        type=EvidenceType.OBSERVATION,
        summary="seen once",
        provenance=provenance("sre"),
        observed_at=START,
    )

    with pytest.raises(ValidationError, match="at least one subject id"):
        RecordEvidenceRequest(scope=SCOPE, evidence=(item,))


@pytest.mark.parametrize(
    ("t", "df", "expected"),
    [
        (0.0, 4, 0.5),
        (2.0, 10, 0.963306),
        (-1.5, 3, 0.115292),
        (12.706205, 1, 0.975),
        (40.0, 30, 1.0),
    ],
)
def test_student_t_cdf_matches_reference_values(t: float, df: int, expected: float) -> None:
    assert student_t_cdf(t, df) == pytest.approx(expected, abs=1e-6)


@pytest.mark.parametrize(
    ("p", "df", "expected"), [(0.975, 1, 12.706205), (0.975, 5, 2.570582), (0.95, 30, 1.697261)]
)
def test_student_t_quantile_matches_reference_values(p: float, df: int, expected: float) -> None:
    assert student_t_quantile(p, df) == pytest.approx(expected, abs=1e-5)


def test_trend_evidence_confidence_is_a_t_test_never_a_binomial_interval() -> None:
    trend = fit_trend([0, 1, 2, 3, 4, 5], [1.0, 2.6, 2.4, 4.4, 4.6, 6.4])
    assert trend is not None
    evidence = record(1, statistic=None, trend=trend)

    confidence = claim_confidence([evidence], assess(evidence))

    assert confidence.method == "trend_t_test"
    assert confidence.value == pytest.approx(trend.confidence, abs=1e-6)
    assert assess(evidence).sample_size == 6
    noisy = fit_trend([0, 1, 2, 3, 4, 5], [5.0, 5.2, 4.9, 5.1, 4.8, 5.1])
    assert noisy is not None
    flat = record(2, statistic=None, trend=noisy)
    weak = claim_confidence([flat], assess(flat))
    assert weak.value < 0.9 < confidence.value


def test_evidence_is_about_a_rate_or_a_trend_not_both() -> None:
    trend = fit_trend([0, 1, 2], [1.0, 2.0, 3.5])

    with pytest.raises(ValidationError, match="not both"):
        item(trend=trend)


def test_a_trend_whose_every_reduced_fit_is_degenerate_is_not_robust() -> None:
    fit = fit_trend([0, 1, 1], [1.0, 2.0, 2.5])

    assert fit is not None
    assert not fit.robust
