"""Pattern discovery, analysis and lifecycle through the public facade."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any, override

import pytest
from pydantic import ValidationError

from learnweave import Components, LearnWeave
from learnweave.core import Condition
from learnweave.errors import (
    AccessDeniedError,
    ConflictError,
    InvalidRequestError,
    NotFoundError,
)
from learnweave.evidence import (
    AssessEvidenceRequest,
    EffectDirection,
    EvidenceReport,
    OutcomePolarity,
)
from learnweave.evidence.models import ANALYSIS_SOURCE, fit_trend
from learnweave.experiences import (
    ExperienceInput,
    ExperienceType,
    IngestExperiencesRequest,
    OutcomeInput,
    OutcomeStatus,
    VerificationStatus,
)
from learnweave.experiences.models import Metric
from learnweave.intelligence import (
    Detection,
    DiscoverPatternsRequest,
    ExplainPatternRequest,
    GetPatternRequest,
    ListPatternsRequest,
    Pattern,
    PatternDetector,
    PatternDraft,
    PatternHistoryRequest,
    PatternStatus,
    PatternType,
    RetirePatternRequest,
    StabilityAssessment,
    SupportStatistics,
)
from learnweave.knowledge import KnowledgeType
from tests.support import SCOPE, START, Clock, provenance, recovery, recovery_batch

if TYPE_CHECKING:
    from learnweave.intelligence import DetectionContext
    from tests.conftest import Factory
    from tests.support import ScriptedProvider


class Scripted(PatternDetector):
    """Returns whatever drafts the test assigns."""

    name = "scripted"

    def __init__(self, *drafts: PatternDraft) -> None:
        self.drafts = list(drafts)

    @override
    def detect(self, context: DetectionContext) -> list[PatternDraft]:
        return list(self.drafts)


def draft(key: str, **changes: object) -> PatternDraft:
    """A healthy, synthesizable draft identified by ``key``."""
    base = PatternDraft(
        signature=(key,),
        type=PatternType.FREQUENCY,
        subject=f"subject {key}",
        claim=f"Claim {key} held in 6 of 8 cases.",
        explanation=f"Counted {key} in 8 experiences.",
        representation={"key": key},
        experience_ids=tuple(f"exp-{key}-{i}" for i in range(6)),
        support=SupportStatistics(
            sample_size=8, matches=6, rate=0.75, independent_sources=3, sources=("a", "b", "c")
        ),
        stability=StabilityAssessment(early_rate=0.7, late_rate=0.8, drift=0.1, stable=True),
        detection=Detection(detector="scripted", method="script"),
        knowledge_type=KnowledgeType.BEHAVIORAL,
        first_observed=START,
        last_observed=START,
    )
    return base.evolve(**changes)


def support(**changes: object) -> SupportStatistics:
    return draft("x").support.evolve(**changes)


async def discover(lw: LearnWeave, **options: object) -> dict[str, list[str]]:
    result = await lw.patterns.discover(
        DiscoverPatternsRequest.model_validate({"scope": SCOPE, **options})
    )
    return {
        "created": list(result.created),
        "updated": list(result.updated),
        "unchanged": list(result.unchanged),
        "retired": list(result.retired),
    }


async def by_subject(lw: LearnWeave) -> dict[str, Pattern]:
    return {p.subject: p for p in await lw.patterns.list(ListPatternsRequest(scope=SCOPE))}


async def test_analysis_assigns_lifecycle_status_from_support_and_stability(
    make: Factory,
) -> None:
    detector = Scripted(
        draft("good"),
        draft("critical", critical=True, support=support(matches=1, independent_sources=1)),
        draft("unmapped-critical", critical=True, knowledge_type=None),
        draft("few", support=support(matches=2)),
        draft("lonely", support=support(independent_sources=1, sources=("a",))),
        draft(
            "drifting",
            stability=StabilityAssessment(early_rate=0.2, late_rate=0.9, drift=0.7, stable=False),
        ),
        draft("model", support=support(model_assisted_share=0.6)),
        draft("generated", support=support(model_derived_share=0.6)),
        draft("informative", knowledge_type=None),
    )
    lw = await make(detectors=(detector,))

    await discover(lw)
    found = await by_subject(lw)

    statuses = {subject.removeprefix("subject "): p.status for subject, p in found.items()}
    assert statuses == {
        "good": PatternStatus.ELIGIBLE_FOR_SYNTHESIS,
        "critical": PatternStatus.ELIGIBLE_FOR_SYNTHESIS,
        "unmapped-critical": PatternStatus.ACCEPTED,
        "few": PatternStatus.DETECTED,
        "lonely": PatternStatus.ANALYZED,
        "drifting": PatternStatus.ANALYZED,
        "model": PatternStatus.ANALYZED,
        "generated": PatternStatus.ANALYZED,
        "informative": PatternStatus.ACCEPTED,
    }
    assert found["subject few"].status_reason == "needs 5 matching experiences, has 2"
    assert "independent sources" in found["subject lonely"].status_reason
    assert "drift 0.70" in found["subject drifting"].status_reason
    assert "evaluated by a model" in found["subject model"].status_reason
    assert "produced by a model" in found["subject generated"].status_reason
    assert all(not p.causal for p in found.values())


async def test_every_pattern_version_records_derived_analysis_evidence(make: Factory) -> None:
    trend = fit_trend([0, 1, 2, 3], [1.0, 2.1, 2.9, 4.2])
    assert trend is not None
    detector = Scripted(
        draft("good"),
        draft("verified", support=support(verified_share=1.0)),
        draft("mostly", support=support(verified_share=0.95, model_assisted_share=0.05)),
        draft("sourceless", support=support(sources=())),
        draft("trend", support=support(trend=trend)),
    )
    lw = await make(detectors=(detector,))
    await discover(lw)
    found = await by_subject(lw)

    async def evidence(subject: str) -> list[object]:
        pattern = found[f"subject {subject}"]
        report = await lw.evidence.assess(AssessEvidenceRequest(scope=SCOPE, subject_id=pattern.id))
        (record,) = report.evidence
        assert record.id == f"{pattern.id}@v1:analysis"
        assert record.provenance.source_id == ANALYSIS_SOURCE
        return [record.verification, record.origin_sources, record.statistic, record.trend]

    good = await evidence("good")
    assert good[0] is VerificationStatus.UNVERIFIED
    assert good[1] == ("a", "b", "c")
    assert good[3] is None
    assert (await evidence("verified"))[0] is VerificationStatus.VERIFIED
    assert (await evidence("mostly"))[0] is VerificationStatus.UNVERIFIED
    assert (await evidence("sourceless"))[1] == (ANALYSIS_SOURCE,)
    trended = await evidence("trend")
    assert trended[2] is None
    assert trended[3] == trend


async def test_rediscovery_versions_changes_and_retires_unsupported_patterns(
    make: Factory, clock: Clock
) -> None:
    detector = Scripted(
        draft("stays"),
        draft("changes"),
        draft("vanishes"),
        draft("windowed"),
        draft("foreign", detection=Detection(detector="retired-detector", method="script")),
    )
    lw = await make(detectors=(detector,))
    first = await discover(lw)
    assert len(first["created"]) == 5
    ids = {p.subject.removeprefix("subject "): p.id for p in (await by_subject(lw)).values()}

    assert await discover(lw) == {
        "created": [],
        "updated": [],
        "unchanged": sorted(ids.values()),
        "retired": [],
    }

    clock.advance(hours=1)
    detector.drafts = [
        draft("stays"),
        draft("changes", support=support(matches=7)),
        draft("windowed"),
    ]
    second = await discover(lw)
    assert second["updated"] == [ids["changes"]]
    assert second["retired"] == [ids["vanishes"]]
    changed = await lw.patterns.get(GetPatternRequest(scope=SCOPE, pattern_id=ids["changes"]))
    assert changed.version == 2
    assert changed.detected_at < changed.updated_at
    retired = await lw.patterns.get(GetPatternRequest(scope=SCOPE, pattern_id=ids["vanishes"]))
    assert retired.status is PatternStatus.RETIRED
    assert retired.status_reason == "no longer supported by the current experiences"
    foreign = await lw.patterns.get(GetPatternRequest(scope=SCOPE, pattern_id=ids["foreign"]))
    assert foreign.status is PatternStatus.ELIGIBLE_FOR_SYNTHESIS

    detector.drafts = [draft("stays"), draft("changes", support=support(matches=7))]
    assert (await discover(lw, since=START))["retired"] == []
    assert (await discover(lw, retire_missing=False))["retired"] == []
    assert (await discover(lw))["retired"] == [ids["windowed"]]

    detector.drafts.append(draft("vanishes"))
    again = await discover(lw)
    assert again["updated"] == [ids["vanishes"]]
    assert again["retired"] == []
    revived = await lw.patterns.get(GetPatternRequest(scope=SCOPE, pattern_id=ids["vanishes"]))
    assert (revived.version, revived.status) == (3, PatternStatus.ELIGIBLE_FOR_SYNTHESIS)

    history = await lw.patterns.history(
        PatternHistoryRequest(scope=SCOPE, pattern_id=ids["vanishes"])
    )
    assert [p.status for p in history] == [
        PatternStatus.ELIGIBLE_FOR_SYNTHESIS,
        PatternStatus.RETIRED,
        PatternStatus.ELIGIBLE_FOR_SYNTHESIS,
    ]
    old = await lw.patterns.get(
        GetPatternRequest(scope=SCOPE, pattern_id=ids["vanishes"], version=2)
    )
    assert old.status is PatternStatus.RETIRED


async def test_patterns_can_be_retired_or_superseded_explicitly(make: Factory) -> None:
    detector = Scripted(draft("old"), draft("new"), draft("obsolete"))
    lw = await make(detectors=(detector,))
    await discover(lw)
    found = await by_subject(lw)
    old, new, obsolete = (found[f"subject {k}"] for k in ("old", "new", "obsolete"))

    with pytest.raises(NotFoundError):
        await lw.patterns.retire(
            RetirePatternRequest(
                scope=SCOPE,
                pattern_id=old.id,
                reason="replaced",
                actor="analyst",
                superseded_by="pat_missing",
            )
        )
    superseded = await lw.patterns.retire(
        RetirePatternRequest(
            scope=SCOPE, pattern_id=old.id, reason="replaced", actor="analyst", superseded_by=new.id
        )
    )
    assert (superseded.status, superseded.version) == (PatternStatus.SUPERSEDED, 2)
    retired = await lw.patterns.retire(
        RetirePatternRequest(
            scope=SCOPE, pattern_id=obsolete.id, reason="obsolete", actor="analyst"
        )
    )
    assert (retired.status, retired.status_reason) == (PatternStatus.RETIRED, "obsolete")
    with pytest.raises(InvalidRequestError):
        await lw.patterns.retire(
            RetirePatternRequest(scope=SCOPE, pattern_id=old.id, reason="again", actor="analyst")
        )
    for replacement in (new.id, obsolete.id):
        with pytest.raises(InvalidRequestError, match="different non-terminal"):
            await lw.patterns.retire(
                RetirePatternRequest(
                    scope=SCOPE,
                    pattern_id=new.id,
                    reason="loop",
                    actor="analyst",
                    superseded_by=replacement,
                )
            )
    with pytest.raises(AccessDeniedError, match="authenticated principal"):
        await lw.patterns.retire(
            RetirePatternRequest(
                scope=SCOPE,
                pattern_id=new.id,
                reason="spoofed",
                actor="analyst",
                principal="someone-else",
            )
        )
    report = await lw.evidence.assess(AssessEvidenceRequest(scope=SCOPE, subject_id=old.id))
    assert [e.id for e in report.evidence] == [f"{old.id}@v1:analysis"]


async def test_pattern_reads_filter_and_report_missing_records(make: Factory, clock: Clock) -> None:
    detector = Scripted(
        draft("a"),
        draft("b", type=PatternType.TREND),
        draft("c", support=support(matches=1)),
    )
    lw = await make(detectors=(detector,))
    await discover(lw)

    eligible = await lw.patterns.list(
        ListPatternsRequest(scope=SCOPE, statuses=frozenset({PatternStatus.ELIGIBLE_FOR_SYNTHESIS}))
    )
    assert sorted(p.subject for p in eligible) == ["subject a", "subject b"]
    trends = await lw.patterns.list(
        ListPatternsRequest(scope=SCOPE, types=frozenset({PatternType.TREND}))
    )
    assert [p.subject for p in trends] == ["subject b"]
    assert len(await lw.patterns.list(ListPatternsRequest(scope=SCOPE, limit=2))) == 2

    with pytest.raises(NotFoundError):
        await lw.patterns.get(GetPatternRequest(scope=SCOPE, pattern_id="pat_missing"))
    with pytest.raises(NotFoundError):
        await lw.patterns.get(GetPatternRequest(scope=SCOPE, pattern_id=eligible[0].id, version=9))
    with pytest.raises(NotFoundError):
        await lw.patterns.history(PatternHistoryRequest(scope=SCOPE, pattern_id="pat_missing"))
    with pytest.raises(NotFoundError):
        await lw.patterns.explain(ExplainPatternRequest(scope=SCOPE, pattern_id="pat_missing"))


def test_detector_names_must_be_unique() -> None:
    with pytest.raises(InvalidRequestError):
        LearnWeave(components=Components(detectors=(Scripted(), Scripted())))


async def test_recovery_experiences_yield_associations_never_causal_claims(lw: LearnWeave) -> None:
    await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=recovery_batch()))

    result = await discover(lw)

    patterns = await lw.patterns.list(ListPatternsRequest(scope=SCOPE))
    assert len(result["created"]) == len(patterns) == 2
    by_type = {p.type: p for p in patterns}
    procedure = by_type[PatternType.RECOVERY]
    assert procedure.status is PatternStatus.ELIGIBLE_FOR_SYNTHESIS
    assert procedure.support.matches == 13
    failing = by_type[PatternType.FAILURE]
    assert failing.status is PatternStatus.ANALYZED
    assert not failing.stability.stable
    assert not any(p.causal for p in patterns)

    explained = await lw.patterns.explain(
        ExplainPatternRequest(scope=SCOPE, pattern_id=procedure.id)
    )
    assert explained.model is None
    assert explained.fallback_reason == "no model provider is configured"
    assert "This is an association; it does not establish causation." in explained.caveats


async def test_a_higher_failure_rate_is_never_reported_as_an_improvement(lw: LearnWeave) -> None:
    experiences = [recovery(i, ok=i % 10 >= 7, context={"region": "eu"}) for i in range(20)]
    experiences += [recovery(100 + i, ok=i % 10 != 0, context={"region": "us"}) for i in range(20)]
    await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=experiences))
    await discover(lw)
    patterns = await lw.patterns.list(ListPatternsRequest(scope=SCOPE))

    def association(region: str) -> Pattern:
        return next(
            p
            for p in patterns
            if p.detection.detector == "outcome-association"
            and p.conditions == (Condition(attribute="region", value=region),)
        )

    failing, succeeding = association("eu"), association("us")
    assert failing.type is PatternType.FAILURE
    assert (failing.support.rate, failing.support.baseline_rate) == (0.7, 0.1)
    assert failing.support.polarity is OutcomePolarity.HARMFUL
    assert succeeding.support.polarity is OutcomePolarity.BENEFICIAL

    async def report(pattern: Pattern) -> EvidenceReport:
        return await lw.evidence.assess(AssessEvidenceRequest(scope=SCOPE, subject_id=pattern.id))

    failure_report, success_report = await report(failing), await report(succeeding)
    (record,) = failure_report.evidence
    assert record.statistic is not None
    assert record.statistic.polarity is OutcomePolarity.HARMFUL
    assert EvidenceReport.model_validate_json(failure_report.model_dump_json()) == failure_report
    assert failure_report.confidence.direction is EffectDirection.DETERIORATION
    assert failure_report.confidence.value > 0.95, "the failure claim itself is well supported"
    assert success_report.confidence.direction is EffectDirection.IMPROVEMENT


async def test_single_critical_occurrences_are_eligible_for_synthesis(lw: LearnWeave) -> None:
    experiences = [
        ExperienceInput(
            type=ExperienceType.EXECUTION,
            categories=frozenset({"safety"} if i == 9 else ()),
            description=f"press cycle {i}",
            occurred_at=START + timedelta(minutes=i),
            context={"machine": "press-1"},
            provenance=provenance(f"sensor-{i}"),
            outcome=OutcomeInput(
                status=OutcomeStatus.FAILURE if i == 9 else OutcomeStatus.SUCCESS,
                evaluator="plc",
                metrics=(
                    Metric(name="pressure", value=5000 if i == 9 else 100 + i % 3, unit="kPa"),
                ),
            ),
        )
        for i in range(10)
    ]
    await lw.experiences.ingest(
        IngestExperiencesRequest(scope=SCOPE, experiences=tuple(experiences))
    )

    await discover(lw)

    patterns = {p.type: p for p in await lw.patterns.list(ListPatternsRequest(scope=SCOPE))}
    anomaly, constraint = patterns[PatternType.ANOMALY], patterns[PatternType.CONSTRAINT]
    for pattern in (anomaly, constraint):
        assert pattern.support.matches == 1
        assert pattern.critical
        assert pattern.status is PatternStatus.ELIGIBLE_FOR_SYNTHESIS
        assert pattern.status_reason == "critical pattern; meaningful from few occurrences"
    assert anomaly.knowledge_type is KnowledgeType.FAILURE
    assert constraint.knowledge_type is KnowledgeType.CONSTRAINT


async def test_windowed_discovery_only_analyses_the_window(lw: LearnWeave) -> None:
    batch = (*recovery_batch(), recovery(500, at=START + timedelta(days=30)))
    await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=batch))

    result = await lw.patterns.discover(
        DiscoverPatternsRequest(scope=SCOPE, since=START + timedelta(days=20))
    )

    assert result.analysed_experiences == 1
    assert result.changed == ()


async def test_model_explains_patterns_but_deterministic_caveats_remain(
    assisted: LearnWeave, provider: ScriptedProvider
) -> None:
    await assisted.experiences.ingest(
        IngestExperiencesRequest(scope=SCOPE, experiences=recovery_batch())
    )
    await discover(assisted)
    (procedure,) = await assisted.patterns.list(
        ListPatternsRequest(scope=SCOPE, types=frozenset({PatternType.RECOVERY}))
    )
    provider.script(
        "explain_pattern",
        {"explanation": "Waiting and retrying usually fixes 503s.", "caveats": ["Small sample."]},
    )

    explained = await assisted.patterns.explain(
        ExplainPatternRequest(scope=SCOPE, pattern_id=procedure.id)
    )

    assert explained.explanation == "Waiting and retrying usually fixes 503s."
    assert explained.model is not None
    assert explained.model.task == "explain_pattern"
    assert explained.caveats[-1] == "Small sample."
    assert "This is an association; it does not establish causation." in explained.caveats


async def test_patterns_eligible_for_synthesis_need_a_knowledge_type(lw: LearnWeave) -> None:
    await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=recovery_batch()))
    await discover(lw)
    (pattern, *_) = await lw.patterns.list(ListPatternsRequest(scope=SCOPE))

    with pytest.raises(ValidationError, match="needs a knowledge type"):
        Pattern.model_validate(
            pattern.model_dump()
            | {"status": PatternStatus.ELIGIBLE_FOR_SYNTHESIS, "knowledge_type": None}
        )


async def test_discovery_rereads_history_when_an_experience_arrives_while_reading(
    lw: LearnWeave, monkeypatch: pytest.MonkeyPatch
) -> None:
    batch = recovery_batch()
    await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=batch))
    service = lw.patterns._patterns._experiences
    load = service.load
    late = [recovery(900, at=START + timedelta(days=1))]

    async def racing_load(*args: Any, **kwargs: Any) -> Any:
        population = await load(*args, **kwargs)
        if late:
            await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=late))
            late.clear()
        return population

    monkeypatch.setattr(service, "load", racing_load)
    result = await lw.patterns.discover(DiscoverPatternsRequest(scope=SCOPE))

    assert result.analysed_experiences == len(batch) + 1


async def test_discovery_gives_up_when_history_keeps_changing(
    lw: LearnWeave, monkeypatch: pytest.MonkeyPatch
) -> None:
    await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=recovery_batch()))
    service = lw.patterns._patterns._experiences
    load = service.load
    arrivals = iter(range(1000, 1010))

    async def racing_load(*args: Any, **kwargs: Any) -> Any:
        population = await load(*args, **kwargs)
        await lw.experiences.ingest(
            IngestExperiencesRequest(scope=SCOPE, experiences=[recovery(next(arrivals))])
        )
        return population

    monkeypatch.setattr(service, "load", racing_load)
    with pytest.raises(ConflictError, match="kept changing"):
        await lw.patterns.discover(DiscoverPatternsRequest(scope=SCOPE))
    assert not await lw.patterns.list(ListPatternsRequest(scope=SCOPE))
