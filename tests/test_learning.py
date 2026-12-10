"""Knowledge synthesis from eligible patterns and governed proposals."""

from __future__ import annotations

import contextlib
from datetime import timedelta
from itertools import count
from typing import TYPE_CHECKING, Any

import pytest

from learnweave import LearnWeaveConfig
from learnweave.config import GovernanceConfig, GovernancePolicy
from learnweave.core import SourceKind
from learnweave.core.models import ModelValidation, Provenance, RiskLevel, Volatility
from learnweave.errors import (
    InvalidRequestError,
    ModelIntegrationError,
    NotFoundError,
    StorageError,
)
from learnweave.evidence import AssessEvidenceRequest, RecordEvidenceRequest
from learnweave.evidence.models import (
    EvidenceInput,
    EvidenceRelation,
    EvidenceType,
    VerificationStatus,
)
from learnweave.governance import AuditTrailRequest, ReviewDecision, ReviewKnowledgeRequest
from learnweave.governance.policy import PolicyCheck, governance_changes, revised_status
from learnweave.intelligence import (
    DiscoverPatternsRequest,
    GetPatternRequest,
    PatternStatus,
    PatternType,
)
from learnweave.knowledge import (
    GetKnowledgeRequest,
    KnowledgeArtifact,
    KnowledgeHistoryRequest,
    KnowledgeStatus,
    KnowledgeType,
    ListKnowledgeRequest,
)
from learnweave.knowledge.models import CandidateState, SynthesisMethod
from learnweave.learning import (
    ListCandidatesRequest,
    ProposeKnowledgeRequest,
    SynthesizeKnowledgeRequest,
)
from tests.conftest import MODEL
from tests.support import SCOPE, START, RacingRepository, approve, provenance
from tests.test_assistant import ENTAILS, ScriptedNLI
from tests.test_patterns import Scripted, draft, support

if TYPE_CHECKING:
    from learnweave import LearnWeave
    from learnweave.intelligence import PatternDraft
    from learnweave.learning import SynthesisResult
    from tests.conftest import Factory
    from tests.support import Clock, ScriptedProvider

LENIENT = {"min_evidence_strength": 0.0, "min_independent_sources": 1, "min_confidence": 0.0}
POLICIES = (
    GovernancePolicy(
        name="manual",
        knowledge_types=frozenset({KnowledgeType.PREFERENCE}),
        require_human_review=False,
        **LENIENT,
    ),
    GovernancePolicy(
        name="blocked", min_risk=RiskLevel.CRITICAL, **{**LENIENT, "min_independent_sources": 50}
    ),
    GovernancePolicy(name="strict", min_risk=RiskLevel.HIGH, **LENIENT),
    GovernancePolicy(
        name="open",
        require_human_review=False,
        auto_activate=True,
        suspend_on_critical_contradiction=False,
        **LENIENT,
    ),
)
CONFIG = LearnWeaveConfig(governance=GovernanceConfig(policies=POLICIES))


class Harness:
    """A LearnWeave instance whose patterns are scripted by the test."""

    def __init__(self, lw: LearnWeave, detector: Scripted, clock: Clock) -> None:
        self.lw = lw
        self.detector = detector
        self.clock = clock

    async def synthesize(self, *drafts: PatternDraft, **options: object) -> SynthesisResult:
        self.clock.advance(hours=1)
        self.detector.drafts = list(drafts)
        await self.lw.patterns.discover(DiscoverPatternsRequest(scope=SCOPE))
        return await self.lw.learning.synthesize(
            SynthesizeKnowledgeRequest.model_validate({"scope": SCOPE, **options})
        )

    async def artifact(self, artifact_id: str) -> KnowledgeArtifact:
        return await self.lw.knowledge.get(
            GetKnowledgeRequest(scope=SCOPE, artifact_id=artifact_id)
        )

    async def only(self, *drafts: PatternDraft, **options: object) -> KnowledgeArtifact:
        result = await self.synthesize(*drafts, **options)
        (artifact_id,) = (*result.created, *result.revised)
        return await self.artifact(artifact_id)

    async def contradict(self, artifact_id: str, severity: RiskLevel = RiskLevel.HIGH) -> None:
        await self.lw.evidence.record(
            RecordEvidenceRequest(
                scope=SCOPE,
                evidence=(
                    EvidenceInput(
                        type=EvidenceType.OBSERVATION,
                        relation=EvidenceRelation.CONTRADICTS,
                        subject_ids=(artifact_id,),
                        summary="The claim failed in production",
                        provenance=provenance("incident-review", SourceKind.HUMAN),
                        observed_at=self.clock(),
                        severity=severity,
                    ),
                ),
            )
        )


@pytest.fixture
async def harness(make: Factory, clock: Clock) -> Harness:
    detector = Scripted()
    return Harness(await make(CONFIG, detectors=(detector,)), detector, clock)


async def test_eligible_patterns_become_knowledge_routed_by_policy(harness: Harness) -> None:
    drafts = (
        draft("routine"),
        draft("taste", knowledge_type=KnowledgeType.PREFERENCE),
        draft("risky", risk=RiskLevel.HIGH, type=PatternType.TREND),
        draft("dangerous", risk=RiskLevel.CRITICAL, type=PatternType.CONSTRAINT),
        draft("weak", support=support(matches=2)),
    )

    result = await harness.synthesize(*drafts)

    artifacts = {a.subject: a for a in [await harness.artifact(i) for i in result.created]}
    assert {s: a.status for s, a in artifacts.items()} == {
        "subject routine": KnowledgeStatus.ACTIVE,
        "subject taste": KnowledgeStatus.VALIDATED,
        "subject risky": KnowledgeStatus.PENDING_REVIEW,
        "subject dangerous": KnowledgeStatus.ASSESSED,
    }
    routine = artifacts["subject routine"]
    assert routine.status_reason == "activated automatically by policy open"
    assert routine.temporal.last_validated_at == harness.clock()
    assert routine.temporal.review_after is not None
    assert routine.category == "frequency"
    assert routine.provenance.source_kind is SourceKind.LEARNWEAVE
    assert routine.model is None
    assert routine.supersedes is None
    assert routine.claim == "Claim routine held in 6 of 8 cases."
    assert "policy requires 50" in artifacts["subject dangerous"].status_reason
    assert artifacts["subject risky"].policy == "strict"

    candidates = await harness.lw.learning.candidates(ListCandidatesRequest(scope=SCOPE))
    methods = {c.claim.split()[1]: c.method for c in candidates}
    assert methods == {
        "routine": SynthesisMethod.FREQUENCY_ANALYSIS,
        "taste": SynthesisMethod.FREQUENCY_ANALYSIS,
        "risky": SynthesisMethod.TREND_ANALYSIS,
        "dangerous": SynthesisMethod.DETERMINISTIC_RULE,
    }
    assert all(c.state is CandidateState.ACCEPTED for c in candidates)
    assert {c.artifact_id for c in candidates} == set(result.created)

    again = await harness.lw.learning.synthesize(SynthesizeKnowledgeRequest(scope=SCOPE))
    assert (again.created, again.revised) == ((), ())
    assert sorted(again.unchanged) == sorted(result.created)


async def test_candidates_are_listed_newest_first_with_filters(harness: Harness) -> None:
    await harness.synthesize(draft("first"))
    await harness.synthesize(draft("first"), draft("second"))

    listed = await harness.lw.learning.candidates(ListCandidatesRequest(scope=SCOPE))
    assert [c.claim for c in listed] == [
        "Claim second held in 6 of 8 cases.",
        "Claim first held in 6 of 8 cases.",
    ]
    limited = await harness.lw.learning.candidates(ListCandidatesRequest(scope=SCOPE, limit=1))
    assert [c.claim for c in limited] == [listed[0].claim]
    rejected = await harness.lw.learning.candidates(
        ListCandidatesRequest(scope=SCOPE, states=frozenset({CandidateState.REJECTED}))
    )
    assert rejected == ()


async def test_synthesis_can_target_specific_eligible_patterns(harness: Harness) -> None:
    harness.detector.drafts = [draft("a"), draft("b"), draft("few", support=support(matches=1))]
    discovered = await harness.lw.patterns.discover(DiscoverPatternsRequest(scope=SCOPE))
    patterns = {
        p.subject: p
        for p in [
            await harness.lw.patterns.get(GetPatternRequest(scope=SCOPE, pattern_id=i))
            for i in discovered.created
        ]
    }
    chosen = patterns["subject b"]

    result = await harness.lw.learning.synthesize(
        SynthesizeKnowledgeRequest(scope=SCOPE, pattern_ids=frozenset({chosen.id}))
    )
    (artifact_id,) = result.created
    assert (await harness.artifact(artifact_id)).source_pattern_ids == (chosen.version_id,)

    with pytest.raises(NotFoundError):
        await harness.lw.learning.synthesize(
            SynthesizeKnowledgeRequest(scope=SCOPE, pattern_ids=frozenset({"pat_missing"}))
        )
    few = patterns["subject few"]
    assert few.status is PatternStatus.DETECTED
    with pytest.raises(InvalidRequestError, match="not eligible for synthesis"):
        await harness.lw.learning.synthesize(
            SynthesizeKnowledgeRequest(scope=SCOPE, pattern_ids=frozenset({few.id}))
        )


async def test_rejected_knowledge_is_superseded_by_a_newer_pattern_version(
    harness: Harness,
) -> None:
    risky = draft("risky", risk=RiskLevel.HIGH)
    pending = await harness.only(risky)
    rejected = await harness.lw.governance.review(
        ReviewKnowledgeRequest(
            scope=SCOPE,
            artifact_id=pending.id,
            expected_version=pending.version,
            decision=ReviewDecision.REJECT,
            principal="lead",
            reason="not convincing",
        )
    )
    assert rejected.status is KnowledgeStatus.REJECTED
    assert (await harness.synthesize(risky)).unchanged == (pending.id,)

    successor = await harness.only(draft("risky", risk=RiskLevel.HIGH, support=support(matches=7)))

    assert successor.id != pending.id
    assert successor.supersedes == pending.id
    assert successor.status is KnowledgeStatus.PENDING_REVIEW


async def test_revisions_keep_usable_knowledge_only_while_policy_allows(harness: Harness) -> None:
    active = await harness.only(draft("x"))
    assert active.status is KnowledgeStatus.ACTIVE

    kept = await harness.only(
        draft("x", claim="Claim x held in 7 of 8 cases.", support=support(matches=7))
    )
    assert (kept.id, kept.version, kept.status) == (
        active.id,
        active.version + 1,
        KnowledgeStatus.ACTIVE,
    )
    assert kept.status_reason == "revised from a newer pattern version; still meets policy"
    assert kept.claim == "Claim x held in 7 of 8 cases."

    reviewed = await harness.only(
        draft("x", risk=RiskLevel.HIGH, claim="Claim x held in 8 of 8 cases.")
    )
    assert reviewed.status is KnowledgeStatus.PENDING_REVIEW
    assert reviewed.status_reason == "revision changed claim, risk, policy; review required"
    assert reviewed.policy == "strict"

    routed = await harness.only(
        draft("x", risk=RiskLevel.HIGH, claim="Claim x held in 5 of 8 cases.")
    )
    assert routed.status is KnowledgeStatus.PENDING_REVIEW
    assert routed.status_reason == "meets policy strict; human review required"


async def test_risk_escalation_with_unchanged_wording_requires_review(
    harness: Harness,
) -> None:
    active = await harness.only(draft("x"))

    revised = await harness.only(draft("x", risk=RiskLevel.HIGH, support=support(matches=7)))

    assert (revised.id, revised.claim) == (active.id, active.claim)
    assert revised.status is KnowledgeStatus.PENDING_REVIEW
    assert revised.risk is RiskLevel.HIGH
    assert revised.status_reason == "revision changed risk, policy; review required"


async def test_approved_knowledge_returns_to_review_when_only_volatility_changes(
    harness: Harness,
) -> None:
    risky = draft("r", risk=RiskLevel.HIGH)
    active = await approve(harness.lw, await harness.only(risky))
    assert active.status is KnowledgeStatus.ACTIVE

    revised = await harness.only(
        risky.evolve(volatility=Volatility.VOLATILE, support=support(matches=7))
    )

    assert (revised.id, revised.claim, revised.representation) == (
        active.id,
        active.claim,
        active.representation,
    )
    assert revised.status is KnowledgeStatus.PENDING_REVIEW
    assert revised.status_reason == "revision changed volatility; review required"


async def test_risk_reduction_into_a_policy_without_review_keeps_knowledge_usable(
    harness: Harness,
) -> None:
    active = await approve(harness.lw, await harness.only(draft("r", risk=RiskLevel.HIGH)))

    reduced = await harness.only(draft("r", risk=RiskLevel.LOW, support=support(matches=7)))

    assert reduced.id == active.id
    assert (reduced.status, reduced.policy) == (KnowledgeStatus.ACTIVE, "open")


@pytest.mark.parametrize(
    ("field", "change"),
    [
        ("risk", {"risk": RiskLevel.HIGH}),
        ("volatility", {"volatility": Volatility.VOLATILE}),
        ("dependencies", {"dependencies": {"runtime": "python 3.13"}}),
        ("conditions", {"conditions": ({"attribute": "region", "value": "eu"},)}),
        ("knowledge_type", {"knowledge_type": KnowledgeType.PROCEDURAL}),
        ("policy", {"policy": "strict"}),
        ("valid_from", {"temporal": {"valid_from": START + timedelta(days=1)}}),
        ("valid_until", {"temporal": {"valid_until": START + timedelta(days=9)}}),
        ("expires_at", {"temporal": {"expires_at": START + timedelta(days=9)}}),
    ],
)
async def test_every_governance_significant_change_returns_active_knowledge_to_review(
    harness: Harness, field: str, change: dict[str, object]
) -> None:
    active = await harness.only(draft("x"))
    if "temporal" in change:
        change = {"temporal": active.temporal.evolve(**change["temporal"])}  # type: ignore[arg-type]
    revised = active.evolve(**change)
    reviewing = GovernancePolicy(name="strict", **LENIENT)
    check = PolicyCheck(reviewing, active.evidence, active.confidence, failures=())

    assert governance_changes(active, revised) == (field,)
    assert revised_status(active, revised, check) == (
        KnowledgeStatus.PENDING_REVIEW,
        f"revision changed {field}; review required",
    )
    assert revised_status(active, active.evolve(explanation="reworded"), check) == (
        KnowledgeStatus.ACTIVE,
        "revised; still meets policy",
    )
    failing = PolicyCheck(reviewing, active.evidence, active.confidence, failures=("too weak",))
    assert revised_status(active, active, failing) == (KnowledgeStatus.PENDING_REVIEW, "too weak")


async def test_critical_contradictions_suspend_revised_knowledge(harness: Harness) -> None:
    active = await harness.only(draft("x"))
    await harness.contradict(active.id)
    assert (await harness.artifact(active.id)).status is KnowledgeStatus.ACTIVE

    suspended = await harness.only(draft("x", risk=RiskLevel.HIGH, support=support(matches=7)))
    assert suspended.status is KnowledgeStatus.SUSPENDED
    assert suspended.status_reason == "critical contradicting evidence"

    still = await harness.only(draft("x", risk=RiskLevel.CRITICAL, support=support(matches=8)))
    assert still.status is KnowledgeStatus.SUSPENDED
    assert "policy requires 50" in still.status_reason

    review = await harness.only(draft("x", risk=RiskLevel.HIGH, support=support(matches=6)))
    assert review.status is KnowledgeStatus.PENDING_REVIEW
    assert review.status_reason == "revision changed risk, policy; review required"


async def test_active_knowledge_failing_a_stricter_policy_goes_back_to_review(
    harness: Harness,
) -> None:
    active = await harness.only(draft("x"))

    revised = await harness.only(draft("x", risk=RiskLevel.CRITICAL, support=support(matches=7)))

    assert revised.id == active.id
    assert revised.status is KnowledgeStatus.PENDING_REVIEW


async def test_opposite_outcomes_for_the_same_steps_are_flagged_as_contradictions(
    harness: Harness,
) -> None:
    def procedure(key: str, polarity: dict[str, object], steps: list[str]) -> PatternDraft:
        return draft(key, subject="restart on 503", representation={**polarity, "steps": steps})

    works = procedure("works", {"polarity": "success"}, ["restart"])
    other_steps = procedure("other", {"polarity": "failure"}, ["wait"])
    neutral = procedure("neutral", {"polarity": "mixed", "outcome": "unknown"}, ["restart"])
    plain = draft("plain", subject="restart on 503")
    first = await harness.synthesize(works, other_steps, neutral, plain)
    assert len(first.created) == 4

    breaks = procedure("breaks", {"outcome": "failure"}, ["restart"])
    contradicting = await harness.only(works, other_steps, neutral, plain, breaks)

    works_id = next(
        a.id
        for a in [await harness.artifact(i) for i in first.created]
        if a.representation.get("polarity") == "success"
    )
    assert contradicting.contradicts == (works_id,)
    candidates = await harness.lw.learning.candidates(ListCandidatesRequest(scope=SCOPE, limit=1))
    assert candidates[0].contradictions == (works_id,)
    assert [(await harness.artifact(i)).contradicts for i in first.created] == [()] * 4


async def test_model_wording_is_used_only_when_it_preserves_the_numbers(
    make: Factory, clock: Clock, provider: ScriptedProvider
) -> None:
    detector = Scripted()
    lw = await make(
        LearnWeaveConfig(model=MODEL, governance=GovernanceConfig(policies=POLICIES)),
        model_provider=provider,
        detectors=(detector,),
    )
    harness = Harness(lw, detector, clock)
    provider.script("draft_claim", {"claim": "In 6 of 8 recorded cases claim x held."})

    worded = await harness.only(draft("x", type=PatternType.SEQUENCE), model_wording=True)

    assert worded.claim == "In 6 of 8 recorded cases claim x held."
    assert worded.model is not None
    assert worded.model.task == "draft_claim"
    (candidate,) = await lw.learning.candidates(ListCandidatesRequest(scope=SCOPE))
    assert candidate.method is SynthesisMethod.HYBRID
    assert candidate.model == worded.model

    plain = await harness.only(draft("y", type=PatternType.RECOVERY))
    assert plain.claim == "Claim y held in 6 of 8 cases."
    assert plain.model is None


async def test_model_wording_checked_by_entailment_records_the_verifier(
    make: Factory, clock: Clock, provider: ScriptedProvider
) -> None:
    detector = Scripted()
    nli = ScriptedNLI(ENTAILS, ENTAILS)
    lw = await make(
        LearnWeaveConfig(model=MODEL, governance=GovernanceConfig(policies=POLICIES)),
        model_provider=provider,
        claim_entailment=nli,
        detectors=(detector,),
    )
    provider.script("draft_claim", {"claim": "In 6 of 8 recorded cases claim x held."})

    worded = await Harness(lw, detector, clock).only(draft("x"), model_wording=True)

    assert worded.claim == "In 6 of 8 recorded cases claim x held."
    assert worded.model is not None
    assert worded.model.verified_by == "scripted-nli"
    assert len(nli.pairs) == 2


@pytest.mark.parametrize(
    "response",
    [
        ModelIntegrationError("model", "provider unavailable", retryable=False),
        {"claim": "Claim x usually held."},
        {"claim": ""},
        {"claim": "Claim x held in 6 of 8 cases.", "certainty": "high"},
    ],
    ids=["provider-error", "numbers-dropped", "empty", "unexpected-field"],
)
async def test_invalid_model_wording_falls_back_to_the_detector_claim(
    make: Factory, clock: Clock, provider: ScriptedProvider, response: dict[str, str] | Exception
) -> None:
    detector = Scripted()
    lw = await make(
        LearnWeaveConfig(model=MODEL, governance=GovernanceConfig(policies=POLICIES)),
        model_provider=provider,
        detectors=(detector,),
    )
    provider.script("draft_claim", response)

    artifact = await Harness(lw, detector, clock).only(draft("x"), model_wording=True)

    assert artifact.claim == "Claim x held in 6 of 8 cases."
    assert artifact.model is None
    (candidate,) = await lw.learning.candidates(ListCandidatesRequest(scope=SCOPE))
    assert candidate.method is SynthesisMethod.FREQUENCY_ANALYSIS


async def test_rejected_model_wording_is_recorded_on_the_candidate_and_audited(
    make: Factory, clock: Clock, provider: ScriptedProvider
) -> None:
    detector = Scripted()
    lw = await make(
        LearnWeaveConfig(model=MODEL, governance=GovernanceConfig(policies=POLICIES)),
        model_provider=provider,
        detectors=(detector,),
    )
    provider.script("draft_claim", {"claim": "Claim x held in 7 of 8 cases."})

    await Harness(lw, detector, clock).only(draft("x"), model_wording=True)

    (candidate,) = await lw.learning.candidates(ListCandidatesRequest(scope=SCOPE))
    assert candidate.model is None
    assert candidate.rejected_model is not None
    assert candidate.rejected_model.validation is ModelValidation.REJECTED
    assert "7" in (candidate.rejected_model.validation_detail or "")
    pattern_id = candidate.source_pattern_ids[0].split("@")[0]
    trail = await lw.governance.audit_trail(AuditTrailRequest(scope=SCOPE, subject_id=pattern_id))
    (event,) = [e for e in trail if e.action == "knowledge.wording_rejected"]
    assert event.actor == "learnweave-synthesis"
    assert event.details["model"] == candidate.rejected_model.model


async def test_model_wording_without_a_configured_model_keeps_the_detector_claim(
    harness: Harness,
) -> None:
    artifact = await harness.only(draft("x"), model_wording=True)

    assert (artifact.claim, artifact.model) == ("Claim x held in 6 of 8 cases.", None)


def observation(source: str, *, verified: bool = True) -> EvidenceInput:
    return EvidenceInput(
        type=EvidenceType.OBSERVATION,
        subject_ids=("runbook-review",),
        summary=f"{source} confirmed the runbook step",
        provenance=provenance(source, SourceKind.HUMAN),
        verification=VerificationStatus.VERIFIED if verified else VerificationStatus.UNVERIFIED,
        observed_at=START,
    )


def proposal(**changes: object) -> ProposeKnowledgeRequest:
    base: dict[str, object] = {
        "scope": SCOPE,
        "claim": "Drain the node before patching it.",
        "knowledge_type": KnowledgeType.PROCEDURAL,
        "subject": "node patching",
        "explanation": "Patching a loaded node dropped requests.",
        "evidence": (observation("sre-1"), observation("sre-2")),
        "provenance": provenance("ops-lead", SourceKind.HUMAN),
        "risk": RiskLevel.LOW,
    }
    return ProposeKnowledgeRequest.model_validate({**base, **changes})


async def test_proposals_are_governed_like_synthesized_knowledge(harness: Harness) -> None:
    lw = harness.lw
    active = await lw.learning.propose(proposal())
    assert active.status is KnowledgeStatus.ACTIVE
    assert active.changed_by == "ops-lead"
    assert active.temporal.last_validated_at is not None
    assert len(active.evidence_ids) == 2
    (candidate,) = await lw.learning.candidates(ListCandidatesRequest(scope=SCOPE))
    assert candidate.method is SynthesisMethod.HUMAN_AUTHORED
    assert candidate.artifact_id == active.id

    repeated = await lw.learning.propose(proposal())
    assert (repeated.id, repeated.version) == (active.id, active.version)
    with pytest.raises(InvalidRequestError, match="already been proposed"):
        await lw.learning.propose(proposal(explanation="A different rationale."))

    reused = await lw.learning.propose(
        proposal(
            claim="Cordon the node before patching it.",
            evidence=(observation("sre-1"),),
            evidence_ids=active.evidence_ids[:1],
            principal="change-board",
            knowledge_type=KnowledgeType.PREFERENCE,
        )
    )
    assert reused.evidence_ids == active.evidence_ids[:1]
    assert reused.changed_by == "change-board"
    assert reused.status is KnowledgeStatus.VALIDATED

    pending = await lw.learning.propose(
        proposal(claim="Patch nodes one rack at a time.", risk=RiskLevel.HIGH)
    )
    assert pending.status is KnowledgeStatus.PENDING_REVIEW

    with pytest.raises(NotFoundError, match="referenced evidence"):
        await lw.learning.propose(proposal(claim="Unknown support.", evidence_ids=("evd_missing",)))


async def test_a_proposal_racing_an_identical_one_returns_the_winner(make: Factory) -> None:
    repository = RacingRepository()
    lw = await make(repository=repository)
    won: list[KnowledgeArtifact] = []

    async def competitor() -> None:
        won.append(await lw.learning.propose(proposal()))

    repository.race = (KnowledgeArtifact.KIND, competitor)
    proposed = await lw.learning.propose(proposal())
    assert proposed == won[0]
    history = await lw.knowledge.history(
        KnowledgeHistoryRequest(scope=SCOPE, artifact_id=proposed.id)
    )
    assert [item.version for item in history] == list(range(1, proposed.version + 1))


async def test_proposals_without_enough_independent_sources_stay_assessed(
    make: Factory,
) -> None:
    lw = await make()

    artifact = await lw.learning.propose(
        proposal(
            evidence=(observation("sre-1"),),
            valid_from=START,
            valid_until=START + timedelta(days=30),
        )
    )

    assert artifact.status is KnowledgeStatus.ASSESSED
    assert "independent sources" in artifact.status_reason
    assert artifact.temporal.valid_until == START + timedelta(days=30)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        (
            {"provenance": Provenance(source_id="gpt", source_kind=SourceKind.MODEL)},
            "model-derived content cannot be proposed",
        ),
        ({"evidence": ()}, "requires evidence"),
        (
            {"valid_from": START, "valid_until": START},
            "valid_until must be after valid_from",
        ),
    ],
    ids=["model-authored", "no-evidence", "empty-validity"],
)
def test_invalid_proposals_are_rejected(changes: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        proposal(**changes)


async def test_inline_proposal_evidence_is_about_the_proposed_knowledge(
    harness: Harness,
) -> None:
    lw = harness.lw
    unattached = observation("sre-1").model_copy(update={"subject_ids": ()})

    active = await lw.learning.propose(proposal(evidence=(unattached,)))

    report = await lw.evidence.assess(AssessEvidenceRequest(scope=SCOPE, subject_id=active.id))
    (record,) = report.evidence
    assert active.evidence_ids == (record.id,)
    assert record.subject_ids == (active.id,)


class FailAt:
    """Fails the ``n``-th store commit once, then lets every commit through."""

    def __init__(self, lw: LearnWeave, n: int, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls = 0
        self.failed = False
        store = lw._store
        commit = store.commit

        async def failing(operations: Any) -> None:
            self.calls += 1
            if self.calls == n:
                self.failed = True
                raise StorageError("storage unavailable")
            await commit(operations)

        monkeypatch.setattr(store, "commit", failing)


async def snapshot(lw: LearnWeave) -> list[tuple[object, ...]]:
    """Every artifact version and the audit trail of each, ignoring timestamps."""
    state: list[tuple[object, ...]] = []
    for artifact in await lw.knowledge.list(ListKnowledgeRequest(scope=SCOPE)):
        history = await lw.knowledge.history(
            KnowledgeHistoryRequest(scope=SCOPE, artifact_id=artifact.id)
        )
        trail = await lw.governance.audit_trail(
            AuditTrailRequest(scope=SCOPE, subject_id=artifact.id)
        )
        state.append(
            (
                artifact.id,
                tuple((v.version, v.status, v.status_reason) for v in history),
                tuple(sorted(e.action for e in trail)),
            )
        )
    candidates = await lw.learning.candidates(ListCandidatesRequest(scope=SCOPE))
    state.append(tuple(sorted((c.id, c.artifact_id) for c in candidates)))
    return sorted(state, key=repr)


SYNTHESIZED = (draft("routine"), draft("risky", risk=RiskLevel.HIGH))


async def test_a_failed_synthesis_write_is_recovered_by_retrying(
    make: Factory, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected = None
    for n in count(0):
        detector = Scripted()
        harness = Harness(await make(CONFIG, detectors=(detector,)), detector, clock)
        if expected is None:
            await harness.synthesize(*SYNTHESIZED)
            expected = await snapshot(harness.lw)
            continue
        harness.detector.drafts = list(SYNTHESIZED)
        await harness.lw.patterns.discover(DiscoverPatternsRequest(scope=SCOPE))
        fault = FailAt(harness.lw, n, monkeypatch)
        with contextlib.suppress(StorageError):
            await harness.lw.learning.synthesize(SynthesizeKnowledgeRequest(scope=SCOPE))
        if not fault.failed:
            break
        retried = await harness.lw.learning.synthesize(SynthesizeKnowledgeRequest(scope=SCOPE))
        assert retried.resumed == ()
        assert await snapshot(harness.lw) == expected, f"after a failure at commit {n}"
        again = await harness.lw.learning.synthesize(SynthesizeKnowledgeRequest(scope=SCOPE))
        assert (again.created, again.revised, again.resumed) == ((), (), ())
        assert await snapshot(harness.lw) == expected
    assert n > 2


async def test_a_failed_proposal_write_is_recovered_by_retrying(
    make: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected = None
    for n in count(0):
        lw = await make(CONFIG)
        if expected is None:
            await lw.learning.propose(proposal(risk=RiskLevel.HIGH))
            expected = await snapshot(lw)
            continue
        fault = FailAt(lw, n, monkeypatch)
        with contextlib.suppress(StorageError):
            await lw.learning.propose(proposal(risk=RiskLevel.HIGH))
        if not fault.failed:
            break
        retried = await lw.learning.propose(proposal(risk=RiskLevel.HIGH))
        assert retried.status is KnowledgeStatus.PENDING_REVIEW
        assert await snapshot(lw) == expected, f"after a failure at commit {n}"
    assert n > 2


async def test_knowledge_left_as_a_candidate_resumes_governance_on_retry(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A candidate whose routing never committed is assessed and routed on retry."""
    from learnweave.learning.service import LearningService

    monkeypatch.setattr(LearningService, "_routing", lambda self, artifact, check: ())
    result = await harness.synthesize(draft("routine"), draft("risky", risk=RiskLevel.HIGH))
    proposed = await harness.lw.learning.propose(proposal(risk=RiskLevel.HIGH))
    assert proposed.status is KnowledgeStatus.CANDIDATE
    monkeypatch.undo()
    stalled = {artifact_id: await harness.artifact(artifact_id) for artifact_id in result.created}
    assert {a.status for a in stalled.values()} == {KnowledgeStatus.CANDIDATE}

    resumed = await harness.lw.learning.synthesize(SynthesizeKnowledgeRequest(scope=SCOPE))

    assert sorted(resumed.resumed) == sorted(result.created)
    assert (resumed.created, resumed.revised, resumed.unchanged) == ((), (), ())
    statuses = {
        (await harness.artifact(i)).subject: (await harness.artifact(i)).status
        for i in result.created
    }
    assert statuses == {
        "subject routine": KnowledgeStatus.ACTIVE,
        "subject risky": KnowledgeStatus.PENDING_REVIEW,
    }
    again = await harness.lw.learning.synthesize(SynthesizeKnowledgeRequest(scope=SCOPE))
    assert sorted(again.unchanged) == sorted(result.created)
    assert again.resumed == ()

    proposal_resumed = await harness.lw.learning.propose(proposal(risk=RiskLevel.HIGH))
    assert proposal_resumed.status is KnowledgeStatus.PENDING_REVIEW
    trail = await harness.lw.governance.audit_trail(
        AuditTrailRequest(scope=SCOPE, subject_id=proposed.id)
    )
    assert [e.action for e in trail] == [
        "knowledge.proposed",
        "knowledge.assessed",
        "knowledge.pending_review",
    ]
    assert (await harness.lw.learning.propose(proposal(risk=RiskLevel.HIGH))) == proposal_resumed
