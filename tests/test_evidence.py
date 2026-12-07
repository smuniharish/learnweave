"""Evidence records, assessment and claim confidence."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError

from learnweave.core import Provenance, SourceKind
from learnweave.core.models import CollectionMethod, ModelProvenance, RiskLevel, Volatility
from learnweave.evidence import (
    AssessEvidenceRequest,
    Evidence,
    EvidenceGrade,
    EvidenceInput,
    EvidenceRelation,
    EvidenceType,
    RecordEvidenceRequest,
    Statistic,
)
from learnweave.evidence.models import (
    assess_evidence,
    claim_confidence,
    difference_confidence,
    wilson_interval,
)
from learnweave.experiences import VerificationStatus
from tests.support import SCOPE, START, active_procedure, provenance

if TYPE_CHECKING:
    from learnweave import LearnWeave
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


def test_difference_confidence() -> None:
    assert difference_confidence(10, 10, 10, 10) == 0.5
    assert difference_confidence(0, 10, 0, 10) == 0.5
    assert difference_confidence(39, 40, 5, 40) > 0.99
    assert difference_confidence(5, 10, 5, 10) == 0.5
    assert difference_confidence(5, 40, 39, 40) == difference_confidence(39, 40, 5, 40)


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
