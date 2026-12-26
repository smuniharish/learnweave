"""Temporal intelligence: freshness, schedules and every reassessment path."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest

from learnweave import InvalidRequestError, LearnWeaveConfig
from learnweave.config import GovernanceConfig, GovernancePolicy, OperationLimits
from learnweave.core import RiskLevel
from learnweave.evidence import RecordEvidenceRequest
from learnweave.experiences import DeleteExperiencesRequest, IngestExperiencesRequest
from learnweave.governance import LifecycleAction, ReviewDecision
from learnweave.intelligence import ListPatternsRequest, PatternStatus, RetirePatternRequest
from learnweave.knowledge import FreshnessState, KnowledgeStatus, TemporalValidity
from learnweave.orchestration import RunLearningRequest
from learnweave.repositories import InMemoryRepository
from learnweave.repositories.base import Store
from learnweave.temporal import (
    DueReviewsRequest,
    FreshnessRequest,
    ReassessKnowledgeRequest,
    ReassessmentDecision,
    ReassessmentHistoryRequest,
    ReassessmentTrigger,
)
from learnweave.temporal.assessment import assess_freshness, schedule
from learnweave.temporal.service import ReassessmentSweep
from tests.support import SCOPE, START, active_procedure, current, recovery
from tests.test_governance import AUTO, change, contradiction, propose, review, support

if TYPE_CHECKING:
    from learnweave import LearnWeave
    from learnweave.temporal import Reassessment, ReassessmentResult
    from tests.conftest import Factory
    from tests.support import Clock

Decision = ReassessmentDecision
Trigger = ReassessmentTrigger
LENIENT = LearnWeaveConfig(
    governance=GovernanceConfig(
        policies=(GovernancePolicy(name="lenient", require_human_review=False),)
    )
)
"""Validates knowledge meeting policy without review, but does not activate it."""


@pytest.fixture
async def auto(make: Factory) -> LearnWeave:
    return await make(AUTO)


async def reassess(
    lw: LearnWeave, trigger: ReassessmentTrigger, *ids: str, **fields: Any
) -> ReassessmentResult:
    return await lw.temporal.reassess(
        ReassessKnowledgeRequest(
            scope=SCOPE,
            trigger=trigger,
            reason=f"{trigger.value} check",
            artifact_ids=frozenset(ids),
            **fields,
        )
    )


async def only(
    lw: LearnWeave, trigger: ReassessmentTrigger, artifact_id: str, **fields: Any
) -> Reassessment:
    (record,) = (await reassess(lw, trigger, artifact_id, **fields)).reassessments
    return record


async def history(lw: LearnWeave, artifact_id: str) -> tuple[Reassessment, ...]:
    return await lw.temporal.history(
        ReassessmentHistoryRequest(scope=SCOPE, artifact_id=artifact_id)
    )


async def test_schedule_renews_review_on_validation(auto: LearnWeave, clock: Clock) -> None:
    active = await propose(auto, clock())
    validated_at = clock()
    assert active.temporal.review_after == validated_at + timedelta(days=30)
    later = clock.advance(days=3)

    renewed = schedule(auto.config.temporal, active, now=later)

    assert renewed.last_validated_at == later
    assert renewed.review_after == later + timedelta(days=30)


@pytest.mark.parametrize(
    ("temporal", "at", "state", "review_due"),
    [
        ({}, 1, FreshnessState.FRESH, False),
        ({}, 31, FreshnessState.REVIEW_DUE, True),
        ({}, 100, FreshnessState.STALE, True),
        ({"review_after": None}, 100, FreshnessState.STALE, False),
        ({"expires_at": 10}, 11, FreshnessState.EXPIRED, False),
        ({"expires_at": 10}, 40, FreshnessState.EXPIRED, True),
        ({"valid_from": 5}, 1, FreshnessState.NOT_YET_VALID, False),
        ({"valid_until": 5}, 6, FreshnessState.NO_LONGER_VALID, False),
    ],
)
async def test_review_expiry_validity_and_decay_are_independent(
    auto: LearnWeave,
    clock: Clock,
    temporal: dict[str, int | None],
    at: int,
    state: FreshnessState,
    review_due: bool,
) -> None:
    now = clock()
    fields: dict[str, Any] = {
        "recorded_at": now,
        "last_validated_at": now,
        "review_after": now + timedelta(days=30),
    }
    fields |= {
        key: None if days is None else now + timedelta(days=days) for key, days in temporal.items()
    }
    artifact = (await propose(auto, now)).evolve(temporal=TemporalValidity(**fields))

    freshness = assess_freshness(auto.config.temporal, artifact, at=now + timedelta(days=at))

    assert freshness.state is state
    assert freshness.review_due is review_due
    assert ("scheduled review is due" in freshness.reasons) is review_due
    expected = (state is not FreshnessState.FRESH) + (
        review_due and state is not FreshnessState.REVIEW_DUE
    )
    assert len(freshness.reasons) == expected


async def test_unvalidated_freshness_ages_from_creation_not_latest_version(
    auto: LearnWeave, clock: Clock
) -> None:
    created = clock()
    artifact = await propose(auto, created)
    now = clock.advance(days=100)
    revised = artifact.evolve(
        temporal=TemporalValidity(recorded_at=now, last_validated_at=None, review_after=None)
    )

    freshness = assess_freshness(auto.config.temporal, revised, at=now)

    assert artifact.created_at == created
    assert freshness.state is FreshnessState.STALE


async def test_freshness_reports_decay_and_evidence_age(auto: LearnWeave, clock: Clock) -> None:
    active = await propose(auto, clock())
    clock.advance(days=90)

    now = await auto.temporal.freshness(FreshnessRequest(scope=SCOPE, artifact_id=active.id))
    earlier = await auto.temporal.freshness(
        FreshnessRequest(scope=SCOPE, artifact_id=active.id, at=clock() - timedelta(days=89))
    )
    unknown_age = assess_freshness(
        auto.config.temporal,
        active.evolve(evidence=active.evidence.evolve(newest_evidence_at=None)),
        at=clock(),
    )

    assert (now.state, now.decay_weight) == (FreshnessState.REVIEW_DUE, 0.5)
    assert now.evidence_age_days == pytest.approx(90.042, abs=1e-3)
    assert now.assessed_at == clock()
    assert earlier.state is FreshnessState.FRESH
    assert unknown_age.evidence_age_days is None


async def test_due_lists_usable_and_suspended_knowledge_most_decayed_first(
    auto: LearnWeave, clock: Clock
) -> None:
    due_active = await propose(auto, clock(), claim="Rotate keys early")
    suspended = await auto.governance.change(
        change(await propose(auto, clock(), claim="Pin TLS versions"), LifecycleAction.SUSPEND)
    )
    pending = await propose(auto, clock(), claim="Cap retries at three")
    await only(auto, Trigger.HUMAN, pending.id, require_review=True)
    clock.advance(days=20)
    recent = await propose(auto, clock(), claim="Warm caches")
    clock.advance(days=11)
    await propose(auto, clock(), claim="Fresh knowledge")

    due = await auto.temporal.due(DueReviewsRequest(scope=SCOPE))
    later = await auto.temporal.due(
        DueReviewsRequest(scope=SCOPE, at=clock() + timedelta(days=60), limit=1)
    )
    earlier = await auto.temporal.due(
        DueReviewsRequest(scope=SCOPE, at=clock() - timedelta(days=30))
    )

    assert {item.artifact_id for item in due} == {due_active.id, suspended.id}
    assert {item.status for item in due} == {KnowledgeStatus.ACTIVE, KnowledgeStatus.SUSPENDED}
    assert all(item.freshness.review_due for item in due)
    assert recent.id not in {item.artifact_id for item in due}
    (most_decayed,) = later
    assert most_decayed.artifact_id == min(due_active.id, suspended.id)
    assert most_decayed.freshness.state is FreshnessState.STALE
    assert earlier == ()


async def test_terminal_knowledge_is_skipped(auto: LearnWeave, clock: Clock) -> None:
    retired = await auto.governance.change(
        change(await propose(auto, clock()), LifecycleAction.RETIRE)
    )

    result = await reassess(auto, Trigger.HUMAN, retired.id)

    (record,) = result.reassessments
    assert record.decision is Decision.SKIPPED
    assert record.reasons[-1] == "knowledge is retired"
    assert (record.from_version, record.to_status) == (retired.version, KnowledgeStatus.RETIRED)
    assert result.changed == ()


async def test_knowledge_past_expiry_or_validity_expires(auto: LearnWeave, clock: Clock) -> None:
    now = clock()
    expiring = await propose(auto, now, claim="Use key v1", expires_at=now + timedelta(days=10))
    bounded = await propose(auto, now, claim="Use key v2", valid_until=now + timedelta(days=10))
    clock.advance(days=11)

    result = await reassess(auto, Trigger.TIME)

    assert sorted(result.changed) == sorted([expiring.id, bounded.id])
    for record in result.reassessments:
        assert (record.decision, record.to_status) == (Decision.EXPIRED, KnowledgeStatus.RETIRED)
        assert record.actor == "learnweave"
    assert (await current(auto, expiring.id)).status is KnowledgeStatus.RETIRED


async def test_knowledge_in_review_is_not_expired(lw: LearnWeave, clock: Clock) -> None:
    pending = await propose(lw, clock(), valid_until=clock() + timedelta(days=1))
    clock.advance(days=2)

    record = await only(lw, Trigger.TIME, pending.id)

    assert record.decision is Decision.UNCHANGED
    assert record.freshness.state is FreshnessState.NO_LONGER_VALID
    assert record.to_status is KnowledgeStatus.PENDING_REVIEW


async def test_critical_contradiction_suspends_usable_knowledge(
    auto: LearnWeave, clock: Clock
) -> None:
    active = await propose(auto, clock())

    await auto.evidence.record(contradiction(clock(), active.id))
    clock.advance(hours=1)
    again = await only(auto, Trigger.HUMAN, active.id)

    first, second = await history(auto, active.id)
    assert (first.trigger, first.decision) == (Trigger.EVIDENCE, Decision.SUSPENDED)
    assert first.reasons[-1] == "critical contradicting evidence"
    assert (first.from_status, first.to_status) == (
        KnowledgeStatus.ACTIVE,
        KnowledgeStatus.SUSPENDED,
    )
    assert second == again
    assert again.decision is Decision.UNCHANGED
    assert again.reasons[-1] == "remains suspended"


async def test_critical_contradiction_does_not_suspend_knowledge_in_review(
    lw: LearnWeave, clock: Clock
) -> None:
    pending = await propose(lw, clock())

    result = await lw.evidence.record(contradiction(clock(), pending.id))

    assert result.reassessed == (pending.id,)
    (record,) = await history(lw, pending.id)
    assert record.decision is not Decision.SUSPENDED
    assert (await current(lw, pending.id)).status in {
        KnowledgeStatus.PENDING_REVIEW,
        KnowledgeStatus.ASSESSED,
    }


async def test_suspended_knowledge_with_sound_evidence_awaits_a_governor(
    auto: LearnWeave, clock: Clock
) -> None:
    suspended = await auto.governance.change(
        change(await propose(auto, clock()), LifecycleAction.SUSPEND)
    )

    record = await only(auto, Trigger.HUMAN, suspended.id)

    assert record.decision is Decision.UNCHANGED
    assert record.reasons[-1] == "evidence meets policy; a governor may reactivate it"
    assert (await current(auto, suspended.id)).status is KnowledgeStatus.SUSPENDED


async def test_new_evidence_refreshes_suspended_knowledge_without_reactivating_it(
    auto: LearnWeave, clock: Clock
) -> None:
    suspended = await auto.governance.change(
        change(await propose(auto, clock()), LifecycleAction.SUSPEND)
    )
    now = clock.advance(days=1)

    await auto.evidence.record(
        RecordEvidenceRequest(
            scope=SCOPE, evidence=(support(now, subject=suspended.id, summary="rerun"),)
        )
    )

    (record,) = await history(auto, suspended.id)
    assert record.decision is Decision.EVIDENCE_UPDATED
    after = await current(auto, suspended.id)
    assert after.status is KnowledgeStatus.SUSPENDED
    assert after.evidence.supporting == suspended.evidence.supporting + 1


async def test_time_alone_is_not_new_evidence(auto: LearnWeave, clock: Clock) -> None:
    active = await propose(auto, clock())
    clock.advance(days=10)

    record = await only(auto, Trigger.TIME, active.id)

    assert record.decision is Decision.UNCHANGED
    assert record.from_version == record.to_version == active.version


async def test_dependency_changes_require_review_of_dependent_knowledge(
    auto: LearnWeave, clock: Clock
) -> None:
    now = clock()
    outdated = await propose(
        auto, now, claim="Use flag --fast", dependencies={"tool_version": "1.0"}
    )
    matching = await propose(
        auto, now, claim="Use flag --quick", dependencies={"tool_version": "2.0"}
    )
    independent = await propose(auto, now, claim="Rotate keys")

    result = await reassess(
        auto, Trigger.CHANGE, changes={"tool_version": "2.0", "region": "eu-west"}
    )

    decisions = {r.artifact_id: r for r in result.reassessments}
    assert set(decisions) == {outdated.id, matching.id}
    assert decisions[outdated.id].decision is Decision.REVIEW_REQUIRED
    assert decisions[outdated.id].to_status is KnowledgeStatus.PENDING_REVIEW
    assert "tool_version changed from '1.0' to '2.0'" in decisions[outdated.id].reasons
    assert decisions[matching.id].decision is Decision.UNCHANGED
    assert result.changed == (outdated.id,)
    assert (await current(auto, independent.id)).status is KnowledgeStatus.ACTIVE


async def test_changes_to_knowledge_without_declared_dependencies_require_review(
    auto: LearnWeave, clock: Clock
) -> None:
    active = await propose(auto, clock())

    record = await only(auto, Trigger.CHANGE, active.id, changes={"os": "linux-6"})

    assert record.decision is Decision.REVIEW_REQUIRED


async def test_a_person_can_require_review(auto: LearnWeave, clock: Clock) -> None:
    active = await propose(auto, clock())

    result = await reassess(
        auto, Trigger.HUMAN, active.id, require_review=True, principal="ops-lead"
    )

    (record,) = result.reassessments
    assert (record.decision, record.actor) == (Decision.REVIEW_REQUIRED, "ops-lead")
    assert (record.from_version, record.to_version) == (active.version, active.version + 1)
    assert result.changed == (active.id,)
    withdrawn = await current(auto, active.id)
    assert withdrawn.status is KnowledgeStatus.PENDING_REVIEW
    assert withdrawn.status_reason == "human check"


async def test_knowledge_whose_evidence_decayed_below_policy_requires_review(
    auto: LearnWeave, clock: Clock
) -> None:
    active = await propose(auto, clock())
    clock.advance(days=3650)

    record = await only(auto, Trigger.TIME, active.id)

    assert record.decision is Decision.REVIEW_REQUIRED
    assert record.freshness.state is FreshnessState.STALE
    assert any(reason.startswith("evidence strength") for reason in record.reasons)


async def test_newer_evidence_confirms_and_renews_validation(
    auto: LearnWeave, clock: Clock
) -> None:
    active = await propose(auto, clock())
    now = clock.advance(days=10)

    result = await auto.evidence.record(
        RecordEvidenceRequest(
            scope=SCOPE, evidence=(support(now, subject=active.id, summary="rerun"),)
        )
    )

    (record,) = await history(auto, active.id)
    assert result.reassessed == (active.id,)
    assert (record.trigger, record.decision) == (Trigger.EVIDENCE, Decision.CONFIRMED)
    assert record.reasons[-1] == "newer evidence confirms the knowledge"
    confirmed = await current(auto, active.id)
    assert confirmed.status is KnowledgeStatus.ACTIVE
    assert confirmed.temporal.last_validated_at == now
    assert confirmed.temporal.review_after == now + timedelta(days=30)


async def test_review_due_knowledge_stays_usable_with_a_warning(
    auto: LearnWeave, clock: Clock
) -> None:
    active = await propose(auto, clock())
    clock.advance(days=31)

    due = await only(auto, Trigger.TIME, active.id)

    assert due.decision is Decision.REVIEW_DUE
    assert due.from_version == due.to_version == active.version
    assert due.to_status is KnowledgeStatus.ACTIVE
    assert due.reasons[-1].startswith("no recent confirmation; stale does not mean false")
    after = await current(auto, active.id)
    assert after.temporal.review_after == active.temporal.review_after
    assert after.evidence == active.evidence


async def test_high_risk_knowledge_due_for_review_is_withdrawn(
    auto: LearnWeave, clock: Clock
) -> None:
    active = await propose(auto, clock(), risk=RiskLevel.HIGH)
    clock.advance(days=31)

    record = await only(auto, Trigger.TIME, active.id)

    assert record.decision is Decision.REVIEW_REQUIRED
    assert record.reasons[-1] == "high-risk knowledge without recent confirmation requires review"


@pytest.mark.parametrize(
    "trigger", [Trigger.TIME, Trigger.HUMAN, Trigger.EXTERNAL_EVENT, Trigger.POLICY]
)
async def test_unchanged_knowledge_keeps_its_version(
    auto: LearnWeave, clock: Clock, trigger: ReassessmentTrigger
) -> None:
    active = await propose(auto, clock())

    result = await reassess(auto, trigger)

    (record,) = result.reassessments
    assert (record.trigger, record.decision) == (trigger, Decision.UNCHANGED)
    assert record.reasons == (f"{trigger.value} check",)
    assert result.changed == ()
    assert (await current(auto, active.id)).version == active.version


async def test_knowledge_in_review_is_rerouted_when_evidence_changes(
    lw: LearnWeave, clock: Clock
) -> None:
    weak = await propose(lw, clock(), evidence=(support(clock(), sources=("lab-a",)),))
    assert weak.status is KnowledgeStatus.ASSESSED
    unchanged = await only(lw, Trigger.TIME, weak.id)
    clock.advance(hours=1)

    await lw.evidence.record(
        RecordEvidenceRequest(
            scope=SCOPE,
            evidence=(support(clock(), subject=weak.id, sources=("lab-b",), summary="replicated"),),
        )
    )

    assert unchanged.decision is Decision.UNCHANGED
    *_, record = await history(lw, weak.id)
    assert record.decision is Decision.REROUTED
    assert (record.from_status, record.to_status) == (
        KnowledgeStatus.ASSESSED,
        KnowledgeStatus.PENDING_REVIEW,
    )
    assert record.reasons[-1] == "meets policy default; human review required"


async def test_review_is_kept_when_requested_even_if_policy_would_validate(
    make: Factory, clock: Clock
) -> None:
    lw = await make(LENIENT)
    validated = await propose(lw, clock())
    assert validated.status is KnowledgeStatus.VALIDATED

    withdrawn = await only(lw, Trigger.HUMAN, validated.id, require_review=True)
    returned = await lw.governance.review(
        review(await current(lw, validated.id), ReviewDecision.RETURN)
    )
    kept = await only(lw, Trigger.HUMAN, validated.id, require_review=True)
    await lw.governance.review(review(await current(lw, validated.id), ReviewDecision.RETURN))
    revalidated = await only(lw, Trigger.HUMAN, validated.id)

    assert withdrawn.decision is Decision.REVIEW_REQUIRED
    assert returned.status is KnowledgeStatus.ASSESSED
    assert (kept.decision, kept.to_status) == (Decision.REROUTED, KnowledgeStatus.PENDING_REVIEW)
    assert (revalidated.decision, revalidated.to_status) == (
        Decision.REROUTED,
        KnowledgeStatus.VALIDATED,
    )


async def test_run_ignores_knowledge_that_no_longer_exists(auto: LearnWeave, clock: Clock) -> None:
    active = await propose(auto, clock())

    result = await auto.temporal._temporal.run(
        [active.evolve(id="kn-deleted"), active, active],
        Trigger.EXTERNAL_EVENT,
        "incident",
        actor="pager",
    )

    (record,) = result.reassessments
    assert (record.artifact_id, record.actor) == (active.id, "pager")


async def test_pattern_changes_trigger_reassessment(lw: LearnWeave, clock: Clock) -> None:
    active = await active_procedure(lw, clock, evidence=False)
    patterns = {p.status: p for p in await lw.patterns.list(ListPatternsRequest(scope=SCOPE))}
    eligible = patterns[PatternStatus.ELIGIBLE_FOR_SYNTHESIS]
    unstable = patterns[PatternStatus.ANALYZED]
    assert not unstable.stability.stable

    ignored = await lw.temporal._temporal.on_patterns(
        SCOPE, [eligible.id, "pat-missing", unstable.id], "ops"
    )
    await lw.patterns.retire(
        RetirePatternRequest(
            scope=SCOPE, pattern_id=eligible.id, reason="runbook changed", actor="ops"
        )
    )
    result = await lw.temporal._temporal.on_patterns(SCOPE, [eligible.id, eligible.id], "ops")

    assert ignored.reassessments == ()
    (record,) = result.reassessments
    assert (record.artifact_id, record.trigger) == (active.id, Trigger.EVIDENCE)
    assert record.decision is Decision.REVIEW_REQUIRED
    assert record.reasons[0] == "source pattern is retired: runbook changed"


async def test_drifting_source_pattern_withdraws_knowledge(lw: LearnWeave, clock: Clock) -> None:
    active = await active_procedure(lw, clock, evidence=False)
    clock.advance(days=1)
    late = tuple(
        recovery(200 + i, ok=i % 3 == 0, at=START + timedelta(days=1, hours=i)) for i in range(14)
    )
    await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=late))

    await lw.learning.run(RunLearningRequest(scope=SCOPE))

    *_, record = await history(lw, active.id)
    assert (record.trigger, record.decision) == (Trigger.DRIFT, Decision.REVIEW_REQUIRED)
    assert record.reasons[0].startswith("source pattern drifted")
    assert (await current(lw, active.id)).status is KnowledgeStatus.PENDING_REVIEW


async def test_deleting_source_experiences_requires_review(lw: LearnWeave, clock: Clock) -> None:
    active = await active_procedure(lw, clock, evidence=False)

    impact = await lw.experiences.delete(
        DeleteExperiencesRequest(
            scope=SCOPE,
            experience_ids=frozenset(active.source_experience_ids[:2]),
            reason="data_subject_request",
        )
    )

    assert impact.affected_patterns
    assert impact.affected_artifacts == (active.id,)
    assert impact.revised_patterns
    revised = await current(lw, active.id)
    assert (revised.status, revised.changed_by) == (
        KnowledgeStatus.PENDING_REVIEW,
        "learnweave-retention",
    )
    assert not set(active.source_experience_ids[:2]) & set(revised.source_experience_ids)


async def test_evidence_about_patterns_or_evidence_reaches_linked_knowledge(
    lw: LearnWeave, clock: Clock
) -> None:
    active = await active_procedure(lw, clock, evidence=False)
    pattern_id = active.source_pattern_ids[0].split("@")[0]
    evidence_id = active.evidence_ids[0]

    about_pattern = await lw.evidence.record(
        RecordEvidenceRequest(
            scope=SCOPE, evidence=(support(clock(), subject=pattern_id, summary="pattern check"),)
        )
    )
    clock.advance(hours=1)
    about_evidence = await lw.evidence.record(
        RecordEvidenceRequest(
            scope=SCOPE,
            evidence=(support(clock(), subject=evidence_id, summary="audit of the analysis"),),
            principal="auditor",
        )
    )

    assert about_pattern.reassessed == about_evidence.reassessed == (active.id,)
    *_, last = await history(lw, active.id)
    assert last.actor == "auditor"


async def test_history_is_oldest_first(auto: LearnWeave, clock: Clock) -> None:
    active = await propose(auto, clock())
    first = await only(auto, Trigger.TIME, active.id)
    clock.advance(days=1)
    second = await only(auto, Trigger.HUMAN, active.id)

    assert await history(auto, active.id) == (first, second)
    assert await history(auto, "kn-unknown") == ()


async def test_reassessing_everything_continues_in_bounded_batches(
    make: Factory, clock: Clock
) -> None:
    repository = InMemoryRepository()
    initial = await make(repository=repository)
    first = await active_procedure(initial, clock)
    second = await propose(initial, clock(), claim="Restart the worker after draining the queue")
    capped = await make(
        LearnWeaveConfig(limits=OperationLimits(max_reassessment_records=1)),
        repository=repository,
    )

    batches = [await reassess(capped, Trigger.POLICY) for _ in range(2)]

    assert [batch.complete for batch in batches] == [False, True]
    reassessed = [r.artifact_id for batch in batches for r in batch.reassessments]
    assert sorted(reassessed) == sorted([first.id, second.id])
    assert await Store(repository).get(ReassessmentSweep, SCOPE, Trigger.POLICY.value) is None
    again = await reassess(capped, Trigger.POLICY)
    assert (again.complete, len(again.reassessments)) == (False, 1)
    with pytest.raises(InvalidRequestError, match="max_reassessment_records"):
        await reassess(capped, Trigger.POLICY, first.id, second.id)
