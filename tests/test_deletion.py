"""Deleting experiences: pattern recomputation, knowledge reassessment, idempotency and rollback."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, override

import pytest
from pydantic import ValidationError

from learnweave import LearnWeaveConfig
from learnweave.config import OperationLimits
from learnweave.consumption import ExclusionReason as RetrievalExclusion
from learnweave.consumption import RetrieveKnowledgeRequest
from learnweave.core.runtime import EventSink
from learnweave.errors import InvalidRequestError, StorageError
from learnweave.evidence import AssessEvidenceRequest, ExcludedEvidence, ExclusionReason
from learnweave.experiences import (
    CorrectExperienceRequest,
    DeletedExperience,
    DeleteExperiencesRequest,
    DeletionReason,
    Experience,
    ExperienceInput,
    IngestExperiencesRequest,
    VerifyErasureRequest,
)
from learnweave.experiences.models import deletion_actor
from learnweave.governance import ReviewDecision, ReviewKnowledgeRequest
from learnweave.intelligence import (
    Detection,
    DiscoverPatternsRequest,
    ListPatternsRequest,
    PatternDetector,
    PatternDraft,
    PatternHistoryRequest,
    PatternStatus,
    PatternType,
    RetirePatternRequest,
    StabilityAssessment,
    SupportStatistics,
)
from learnweave.intelligence.models import MembershipRole, PatternMembership
from learnweave.knowledge import KnowledgeStatus, KnowledgeType
from learnweave.learning import SynthesizeKnowledgeRequest
from learnweave.orchestration import RunKind, RunLearningRequest, RunStatus
from learnweave.repositories.base import Store
from learnweave.repositories.memory import InMemoryRepository
from learnweave.repositories.sqlite import SQLiteRepository
from learnweave.temporal import ReassessmentHistoryRequest, ReassessmentTrigger
from tests.support import (
    BAD_STEPS,
    GOOD_STEPS,
    OTHER_SCOPE,
    RECOVERY_CONTEXT,
    SCOPE,
    START,
    active_procedure,
    approve,
    current,
    pending_procedure,
    recovery,
)
from tests.test_governance import propose, support

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from learnweave import LearnWeave
    from learnweave.core.runtime import LearnWeaveEvent
    from learnweave.experiences import DeletionImpact
    from learnweave.intelligence import DetectionContext, Pattern
    from learnweave.repositories.base import Operation
    from tests.conftest import Factory
    from tests.support import Clock


@pytest.fixture
async def stored(make: Factory) -> tuple[LearnWeave, Store, InMemoryRepository]:
    repository = InMemoryRepository()
    return await make(repository=repository), Store(repository), repository


async def patterns(lw: LearnWeave) -> dict[str, Pattern]:
    found = await lw.patterns.list(ListPatternsRequest(scope=SCOPE))
    return {pattern.id: pattern for pattern in found}


async def procedure_pattern(lw: LearnWeave) -> Pattern:
    return next(
        p
        for p in (await patterns(lw)).values()
        if p.type is PatternType.RECOVERY and p.representation.get("steps") == list(GOOD_STEPS)
    )


async def delete(
    lw: LearnWeave, *ids: str, scope=SCOPE, reason: str = "data_subject_request"
) -> DeletionImpact:
    return await lw.experiences.delete(
        DeleteExperiencesRequest(scope=scope, experience_ids=frozenset(ids), reason=reason)
    )


def assert_nothing_references(found: dict[str, Pattern], deleted: Sequence[str]) -> None:
    for pattern in found.values():
        if pattern.status in {PatternStatus.RETIRED, PatternStatus.SUPERSEDED}:
            continue
        referenced = set(pattern.experience_ids) | set(pattern.counter_experience_ids)
        assert not referenced & set(deleted), pattern.id


async def test_deleting_one_source_recomputes_the_pattern_from_survivors(
    stored: tuple[LearnWeave, Store, InMemoryRepository],
) -> None:
    lw, store, _ = stored
    artifact = await pending_procedure(lw)
    before = await procedure_pattern(lw)
    target = before.experience_ids[0]

    impact = await delete(lw, target)

    after = await procedure_pattern(lw)
    assert before.id in impact.affected_patterns
    assert before.id in impact.revised_patterns
    assert after.version == before.version + 1
    assert target not in after.experience_ids
    assert after.support.matches == before.support.matches - 1
    assert after.status is PatternStatus.ELIGIBLE_FOR_SYNTHESIS
    assert after.evidence_ids == (f"{after.id}@v{after.version}:analysis",)
    assert_nothing_references(await patterns(lw), [target])
    assert artifact.id in impact.affected_artifacts
    history = await lw.patterns.history(PatternHistoryRequest(scope=SCOPE, pattern_id=before.id))
    assert [p.version for p in history][-2:] == [before.version, after.version]
    (tombstone,) = await store.find(DeletedExperience, SCOPE)
    assert (tombstone.id, tombstone.resolved, tombstone.reason) == (
        target,
        True,
        "data_subject_request",
    )
    assert before.id in tombstone.affected_patterns
    assert "payments" not in str(tombstone.model_dump())


async def test_deleting_a_comparison_experience_recomputes_the_baseline(
    stored: tuple[LearnWeave, Store, InMemoryRepository],
) -> None:
    lw, store, _ = stored
    await pending_procedure(lw)
    before = await procedure_pattern(lw)
    linked = await store.find(PatternMembership, SCOPE, field="pattern", value=before.id)
    target = next(
        member.experience_id for member in linked if member.role is MembershipRole.COMPARISON
    )
    assert target not in before.experience_ids + before.counter_experience_ids

    impact = await delete(lw, target)

    after = await procedure_pattern(lw)
    assert before.id in impact.revised_patterns
    assert after.support.baseline_size == before.support.baseline_size - 1
    assert after.experience_ids == before.experience_ids
    assert not await store.find(PatternMembership, SCOPE, field="experience", value=target)


async def test_deletion_withdraws_knowledge_linked_only_through_evidence(
    lw: LearnWeave, clock: Clock
) -> None:
    ingested = await lw.experiences.ingest(
        IngestExperiencesRequest(scope=SCOPE, experiences=(recovery(0),))
    )
    target = ingested.items[0].experience_id
    pending = await propose(lw, clock(), evidence=(support(clock(), experience_refs=(target,)),))
    active = await approve(lw, pending)
    assert active.source_experience_ids == ()
    request = RetrieveKnowledgeRequest(scope=SCOPE, query=active.claim)
    assert (await lw.knowledge.retrieve(request)).items

    impact = await delete(lw, target)

    assert impact.affected_artifacts == (active.id,)
    reassessed = await current(lw, active.id)
    assert reassessed.status is not KnowledgeStatus.ACTIVE
    assert reassessed.evidence.supporting == 0
    assert not (await lw.knowledge.retrieve(request)).items


async def test_deleting_every_source_retires_the_pattern_and_blocks_synthesis(
    lw: LearnWeave,
) -> None:
    await pending_procedure(lw)
    pattern = await procedure_pattern(lw)

    impact = await delete(lw, *pattern.experience_ids, *pattern.counter_experience_ids)

    retired = (await patterns(lw))[pattern.id]
    assert pattern.id in impact.retired_patterns
    assert retired.status is PatternStatus.RETIRED
    assert retired.status_reason == "supporting experiences were deleted: data_subject_request"
    with pytest.raises(InvalidRequestError, match="not eligible"):
        await lw.learning.synthesize(
            SynthesizeKnowledgeRequest(scope=SCOPE, pattern_ids=frozenset({pattern.id}))
        )
    result = await lw.learning.synthesize(SynthesizeKnowledgeRequest(scope=SCOPE))
    assert pattern.id not in {*result.skipped, *result.created, *result.revised}


class Overlapping(PatternDetector):
    """Two patterns over overlapping windows of the same experiences."""

    name = "overlapping"

    @override
    def detect(self, context: DetectionContext) -> list[PatternDraft]:
        refs = [view.experience.id for view in context.views]
        return [self._draft("early", refs, refs[:8]), self._draft("late", refs, refs[4:])]

    @staticmethod
    def _draft(key: str, refs: list[str], matched: list[str]) -> PatternDraft:
        return PatternDraft(
            signature=(key,),
            type=PatternType.FREQUENCY,
            subject=f"window {key}",
            claim=f"Window {key} held in {len(matched)} of {len(refs)} cases.",
            explanation=f"Counted window {key}.",
            representation={"key": key},
            experience_ids=tuple(matched),
            support=SupportStatistics(
                sample_size=len(refs),
                matches=len(matched),
                rate=len(matched) / len(refs),
                independent_sources=3,
                sources=("a", "b", "c"),
            ),
            stability=StabilityAssessment(early_rate=0.7, late_rate=0.7, drift=0.0, stable=True),
            detection=Detection(detector="overlapping", method="window"),
            knowledge_type=KnowledgeType.BEHAVIORAL,
            first_observed=START,
            last_observed=START,
        )


async def test_experience_shared_by_several_patterns_updates_all_of_them(make: Factory) -> None:
    lw = await make(detectors=(Overlapping(),))
    await lw.experiences.ingest(
        IngestExperiencesRequest(scope=SCOPE, experiences=tuple(recovery(i) for i in range(12)))
    )
    await lw.patterns.discover(DiscoverPatternsRequest(scope=SCOPE))
    found = await patterns(lw)
    early, late = sorted(found.values(), key=lambda p: p.subject)
    (shared,) = set(early.experience_ids[4:5]) & set(late.experience_ids)
    only_late = late.experience_ids[-1]

    impact = await delete(lw, shared, only_late)

    assert set(impact.affected_patterns) == {early.id, late.id}
    assert set(impact.revised_patterns) == {early.id, late.id}
    after = await patterns(lw)
    assert after[early.id].version == early.version + 1
    assert after[late.id].support.matches == late.support.matches - 2
    assert after[early.id].experience_ids[:4] == early.experience_ids[:4]
    assert_nothing_references(after, [shared, only_late])


async def test_linked_knowledge_is_withdrawn_and_stale_evidence_stops_counting(
    lw: LearnWeave, clock: Clock
) -> None:
    active = await active_procedure(lw, clock, evidence=False)
    analysis = active.evidence_ids[0]
    pattern_id = active.source_pattern_ids[0].split("@")[0]
    (alternative,) = [
        pattern.id
        for pattern in (await patterns(lw)).values()
        if pattern.representation.get("steps") == list(BAD_STEPS)
    ]
    clock.advance(minutes=1)

    impact = await delete(lw, active.source_experience_ids[0])

    assert impact.affected_artifacts == (active.id,)
    assert set(impact.revised_patterns) == {pattern_id, alternative}
    withdrawn = await current(lw, active.id)
    assert withdrawn.status is KnowledgeStatus.PENDING_REVIEW
    assert withdrawn.changed_by == "learnweave-retention"
    assert active.source_experience_ids[0] not in withdrawn.source_experience_ids
    assert analysis not in withdrawn.evidence_ids
    assert withdrawn.source_pattern_ids != active.source_pattern_ids
    report = await lw.evidence.assess(AssessEvidenceRequest(scope=SCOPE, subject_id=pattern_id))
    assert ExcludedEvidence(evidence_id=analysis, reason=ExclusionReason.WITHDRAWN) in (
        report.excluded
    )
    assert analysis not in {evidence.id for evidence in report.evidence}
    assert report.evidence
    assert (await approve(lw, withdrawn)).status is KnowledgeStatus.ACTIVE


async def test_knowledge_whose_pattern_is_retired_is_reassessed_for_review(
    lw: LearnWeave, clock: Clock
) -> None:
    active = await active_procedure(lw, clock, evidence=False)
    pattern_id = active.source_pattern_ids[0].split("@")[0]
    clock.advance(minutes=1)

    impact = await delete(lw, *active.source_experience_ids)

    assert impact.retired_patterns == (pattern_id,)
    withdrawn = await current(lw, active.id)
    assert withdrawn.status is KnowledgeStatus.PENDING_REVIEW
    assert withdrawn.source_pattern_ids == active.source_pattern_ids
    (record,) = (
        await lw.temporal.history(ReassessmentHistoryRequest(scope=SCOPE, artifact_id=active.id))
    )[-1:]
    assert (record.trigger, record.actor) == (ReassessmentTrigger.POLICY, "learnweave-retention")
    assert record.reasons[0] == "source experiences were deleted: data_subject_request"


async def test_rejected_knowledge_is_not_rebuilt_by_a_deletion(lw: LearnWeave) -> None:
    pending = await pending_procedure(lw)
    rejected = await lw.governance.review(
        ReviewKnowledgeRequest(
            scope=SCOPE,
            artifact_id=pending.id,
            expected_version=pending.version,
            decision=ReviewDecision.REJECT,
            principal="sre-lead",
            reason="not our runbook",
        )
    )

    impact = await delete(lw, pending.source_experience_ids[0])

    assert impact.affected_artifacts == (pending.id,)
    assert impact.revised_patterns
    assert await current(lw, pending.id) == rejected


async def test_repeating_a_deletion_changes_nothing(
    stored: tuple[LearnWeave, Store, InMemoryRepository],
) -> None:
    lw, store, _ = stored
    await pending_procedure(lw)
    pattern = await procedure_pattern(lw)
    target = pattern.experience_ids[0]
    await delete(lw, target)
    state = await patterns(lw)

    again = await delete(lw, target, reason="other")

    assert (again.deleted, again.not_found, again.already_deleted) == ((), (), (target,))
    assert (again.affected_patterns, again.affected_artifacts) == ((), ())
    assert await patterns(lw) == state
    (tombstone,) = await store.find(DeletedExperience, SCOPE)
    assert tombstone.reason == "data_subject_request"


async def test_deletion_in_another_scope_touches_nothing(lw: LearnWeave) -> None:
    await pending_procedure(lw)
    before = await patterns(lw)
    pattern = await procedure_pattern(lw)

    impact = await delete(lw, *pattern.experience_ids, scope=OTHER_SCOPE)

    assert impact.deleted == ()
    assert set(impact.not_found) == set(pattern.experience_ids)
    assert await patterns(lw) == before


async def test_failed_commit_rolls_back_the_deletion_and_pattern_changes(
    stored: tuple[LearnWeave, Store, InMemoryRepository], monkeypatch: pytest.MonkeyPatch
) -> None:
    lw, store, repository = stored
    await pending_procedure(lw)
    before = await patterns(lw)
    target = (await procedure_pattern(lw)).experience_ids[0]
    commit = repository.commit

    async def failing(operations: Sequence[Operation]) -> None:
        raise StorageError("disk full")

    monkeypatch.setattr(repository, "commit", failing)
    with pytest.raises(StorageError):
        await delete(lw, target)
    monkeypatch.setattr(repository, "commit", commit)

    assert await store.get(Experience, SCOPE, target) is not None
    assert await store.find(DeletedExperience, SCOPE) == []
    assert await patterns(lw) == before
    assert (await delete(lw, target)).deleted == (target,)


async def test_interrupted_reassessment_resumes_on_repeat(
    stored: tuple[LearnWeave, Store, InMemoryRepository], monkeypatch: pytest.MonkeyPatch
) -> None:
    lw, store, _ = stored
    artifact = await pending_procedure(lw)
    target = (await procedure_pattern(lw)).experience_ids[0]
    retention = lw.experiences._experiences._impact

    async def crash(*args: object) -> None:
        raise RuntimeError("process killed")

    monkeypatch.setattr(retention, "reassess", crash)
    with pytest.raises(RuntimeError):
        await delete(lw, target)
    monkeypatch.undo()

    (tombstone,) = await store.find(DeletedExperience, SCOPE)
    assert not tombstone.resolved
    assert_nothing_references(await patterns(lw), [target])

    resumed = await delete(lw, target)

    assert resumed.already_deleted == (target,)
    assert artifact.id in resumed.affected_artifacts
    assert resumed.affected_patterns == tombstone.affected_patterns
    (tombstone,) = await store.find(DeletedExperience, SCOPE)
    assert tombstone.resolved


async def test_interrupted_deletion_blocks_retrieval_until_reassessed(
    make: Factory, tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "retention.db"
    lw = await make(repository=SQLiteRepository(path))
    active = await active_procedure(lw, clock, evidence=False)
    request = RetrieveKnowledgeRequest(scope=SCOPE, query=active.claim, context=RECOVERY_CONTEXT)
    assert any(
        item.artifact.id == active.id for item in (await lw.knowledge.retrieve(request)).items
    )
    target = active.source_experience_ids[0]
    clock.advance(seconds=1)

    async def crash(*args: object) -> None:
        raise StorageError("reassessment unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(lw.experiences._experiences._impact, "reassess", crash)
        with pytest.raises(StorageError, match="reassessment unavailable"):
            await delete(lw, target)

    await lw.close()
    restarted = await make(repository=SQLiteRepository(path))
    blocked = await restarted.knowledge.retrieve(request)
    assert not blocked.items
    assert [(item.artifact_id, item.reason) for item in blocked.excluded] == [
        (active.id, RetrievalExclusion.REASSESSMENT_PENDING)
    ]
    assert (await delete(restarted, target)).already_deleted == (target,)
    rebuilt = await current(restarted, active.id)
    assert rebuilt.status is KnowledgeStatus.PENDING_REVIEW
    await approve(restarted, rebuilt)
    assert any(
        item.artifact.id == active.id
        for item in (await restarted.knowledge.retrieve(request)).items
    )


async def test_correction_withdraws_old_pattern_support_until_full_run(
    lw: LearnWeave, clock: Clock
) -> None:
    active = await active_procedure(lw, clock, evidence=False)
    pattern = await procedure_pattern(lw)
    target = active.source_experience_ids[0]
    read = RetrieveKnowledgeRequest(scope=SCOPE, query=active.claim, context=RECOVERY_CONTEXT)

    correction = await lw.experiences.correct(
        CorrectExperienceRequest(
            scope=SCOPE,
            experience_id=target,
            replacement=recovery(200, at=START),
            reason="correct the original incident record",
        )
    )
    pending = (await patterns(lw))[pattern.id]
    assert pending.status is PatternStatus.PENDING_REASSESSMENT
    blocked = await lw.knowledge.retrieve(read)
    assert not blocked.items
    assert any(item.reason is RetrievalExclusion.REASSESSMENT_PENDING for item in blocked.excluded)

    await lw.patterns.discover(DiscoverPatternsRequest(scope=SCOPE, since=START))
    assert (await patterns(lw))[pattern.id] == pending

    result = await lw.learning.run(RunLearningRequest(scope=SCOPE, kind=RunKind.HISTORICAL))
    assert result.status is RunStatus.COMPLETED
    revised = (await patterns(lw))[pattern.id]
    assert revised.status is PatternStatus.ELIGIBLE_FOR_SYNTHESIS
    assert target not in revised.experience_ids
    assert correction.experience.id in revised.experience_ids
    assert revised.version_id in (await current(lw, active.id)).source_pattern_ids


async def test_synthesis_skips_patterns_relying_on_deleted_experiences(
    stored: tuple[LearnWeave, Store, InMemoryRepository], clock: Clock
) -> None:
    lw, store, _ = stored
    await lw.experiences.ingest(
        IngestExperiencesRequest(scope=SCOPE, experiences=tuple(recovery(i) for i in range(12)))
    )
    await lw.patterns.discover(DiscoverPatternsRequest(scope=SCOPE))
    pattern = await procedure_pattern(lw)
    # Simulates a deletion whose pattern recomputation another process has not committed yet.
    tombstone = DeletedExperience(
        id=pattern.experience_ids[0],
        scope=SCOPE,
        deleted_at=clock(),
        reason="data_subject_request",
        actor="dpo",
    )
    await store.commit([Store.put(tombstone, expected_revision=0)])

    result = await lw.learning.synthesize(SynthesizeKnowledgeRequest(scope=SCOPE))

    assert result.skipped == {
        pattern.id: "the pattern relies on deleted experiences; discover patterns again"
    }
    assert result.created == ()


async def test_reingested_experience_counts_again_and_can_be_deleted_again(
    stored: tuple[LearnWeave, Store, InMemoryRepository], clock: Clock
) -> None:
    lw, store, _ = stored
    await pending_procedure(lw)
    target = (await procedure_pattern(lw)).experience_ids[0]
    original = await store.get(Experience, SCOPE, target)
    assert original is not None
    assert original.external_id is not None
    index = int(original.external_id.removeprefix("run-"))
    await delete(lw, target)
    clock.advance(minutes=5)

    await lw.experiences.ingest(
        IngestExperiencesRequest(scope=SCOPE, experiences=(recovery(index, ok=index != 3),))
    )
    await lw.learning.run(RunLearningRequest(scope=SCOPE))

    assert target in (await procedure_pattern(lw)).experience_ids
    result = await lw.learning.synthesize(SynthesizeKnowledgeRequest(scope=SCOPE))
    assert not result.skipped

    clock.advance(minutes=5)
    again = await delete(lw, target, reason="retention_expired")
    assert again.deleted == (target,)
    (tombstone,) = await store.find(DeletedExperience, SCOPE)
    assert (tombstone.reason, tombstone.resolved) == ("retention_expired", True)
    assert target not in (await procedure_pattern(lw)).experience_ids


async def test_deleting_a_correction_restores_the_original_as_support(lw: LearnWeave) -> None:
    await pending_procedure(lw)
    pattern = await procedure_pattern(lw)
    original = pattern.experience_ids[0]
    corrected = await lw.experiences.correct(
        CorrectExperienceRequest(
            scope=SCOPE,
            experience_id=original,
            replacement=recovery(500),
            reason="wrong run number",
        )
    )
    await lw.learning.run(RunLearningRequest(scope=SCOPE))
    with_correction = await procedure_pattern(lw)
    assert original not in with_correction.experience_ids
    correction = corrected.experience.id

    await delete(lw, correction)

    restored = await procedure_pattern(lw)
    assert original in restored.experience_ids
    assert correction not in restored.experience_ids


async def test_retired_patterns_are_left_as_they_are(lw: LearnWeave) -> None:
    await pending_procedure(lw)
    pattern = await procedure_pattern(lw)
    retired = await lw.patterns.retire(
        RetirePatternRequest(scope=SCOPE, pattern_id=pattern.id, reason="obsolete", actor="sre")
    )

    impact = await delete(lw, pattern.experience_ids[0])

    assert pattern.id in impact.affected_patterns
    assert pattern.id not in {*impact.revised_patterns, *impact.retired_patterns}
    assert (await patterns(lw))[pattern.id] == retired


SENSITIVE = "Jane Roe, MRN 99812"
REQUESTER = "jane.roe@example.com"


async def test_deletion_records_keep_no_erased_content_or_personal_identifiers(
    stored: tuple[LearnWeave, Store, InMemoryRepository], caplog: pytest.LogCaptureFixture
) -> None:
    lw, store, repository = stored
    await pending_procedure(lw)
    source = (await procedure_pattern(lw)).experience_ids[0]
    personal = recovery(900).model_copy(
        update={"description": f"Recovered for {SENSITIVE}", "external_id": "run-900"}
    )
    (ingested,) = (
        await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=(personal,)))
    ).items
    assert SENSITIVE in repr(list(repository._records.values()))
    caplog.set_level(logging.DEBUG)

    impact = await lw.experiences.delete(
        DeleteExperiencesRequest(
            scope=SCOPE,
            experience_ids=frozenset({source, ingested.experience_id}),
            reason=DeletionReason.DATA_SUBJECT_REQUEST,
            principal=REQUESTER,
        )
    )

    assert set(impact.deleted) == {source, ingested.experience_id}
    remaining = repr(list(repository._records.values()))
    for secret in (SENSITIVE, REQUESTER, "Recovered for"):
        assert secret not in remaining
        assert secret not in caplog.text
    tombstones = await store.find(DeletedExperience, SCOPE)
    assert {t.reason for t in tombstones} == {DeletionReason.DATA_SUBJECT_REQUEST}
    assert {t.actor for t in tombstones} == {deletion_actor(REQUESTER)}
    assert deletion_actor(REQUESTER).startswith("pseudonym:")
    assert set(DeletedExperience.model_fields) == {
        "id",
        "scope",
        "deleted_at",
        "reason",
        "actor",
        "affected_patterns",
        "affected_pattern_versions",
        "affected_artifacts",
        "pending_patterns",
        "resolved",
    }


class Events(EventSink):
    def __init__(self) -> None:
        self.published: list[LearnWeaveEvent] = []

    @override
    async def publish(self, event: LearnWeaveEvent) -> None:
        self.published.append(event)


async def test_sqlite_deletion_erases_content_and_announces_it_without_content(
    make: Factory, tmp_path: Path
) -> None:
    path = tmp_path / "lw.db"
    events = Events()
    lw = await make(repository=SQLiteRepository(path), event_sink=events)
    personal = recovery(900).model_copy(
        update={"description": f"Recovered for {SENSITIVE}", "external_id": "run-900"}
    )
    (ingested,) = (
        await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=(personal,)))
    ).items

    def on_disk() -> bytes:
        return b"".join(file.read_bytes() for file in tmp_path.glob("lw.db*"))

    assert SENSITIVE.encode() in on_disk()

    await delete(lw, ingested.experience_id)
    await delete(lw, ingested.experience_id)

    assert SENSITIVE.encode() not in on_disk()
    assert b"Recovered for" not in on_disk()
    (event,) = [e for e in events.published if e.type == "experience.deleted"]
    assert (event.scope, event.subject_id) == (SCOPE, ingested.experience_id)
    assert event.data == {"reason": "data_subject_request"}
    assert "Recovered" not in event.model_dump_json()


@pytest.mark.parametrize("reason", ["Jane Roe asked us to forget her diagnosis", "", "gdpr"])
def test_deletion_requires_a_reason_code_not_free_text(reason: str) -> None:
    with pytest.raises(ValidationError):
        DeleteExperiencesRequest(scope=SCOPE, experience_ids=frozenset({"exp_1"}), reason=reason)


@pytest.mark.parametrize(
    ("principal", "actor"),
    [(None, "learnweave"), ("dpo", "dpo"), ("svc:retention-job", "svc:retention-job")],
)
def test_pseudonymous_principals_are_kept_for_accountability(
    principal: str | None, actor: str
) -> None:
    assert deletion_actor(principal) == actor
    assert deletion_actor("a@b.example") == deletion_actor("a@b.example")
    assert deletion_actor("a@b.example") != deletion_actor("c@b.example")


class Marked(PatternDetector):
    """One pattern supported by every experience whose description is marked."""

    name = "marked"

    @override
    def detect(self, context: DetectionContext) -> list[PatternDraft]:
        refs = [view.experience.id for view in context.views]
        matched = [
            view.experience.id for view in context.views if "marked" in view.experience.description
        ]
        if not matched:
            return []
        return [
            PatternDraft(
                signature=("marked",),
                type=PatternType.FREQUENCY,
                subject="marked runs",
                claim=f"{len(matched)} of {len(refs)} runs were marked.",
                explanation="Counted marked runs.",
                representation={"key": "marked"},
                experience_ids=tuple(matched),
                support=SupportStatistics(
                    sample_size=len(refs),
                    matches=len(matched),
                    rate=len(matched) / len(refs),
                    independent_sources=3,
                    sources=("a", "b", "c"),
                ),
                stability=StabilityAssessment(
                    early_rate=0.5, late_rate=0.5, drift=0.0, stable=True
                ),
                detection=Detection(detector="marked", method="count"),
                knowledge_type=KnowledgeType.BEHAVIORAL,
                first_observed=START,
                last_observed=START,
            )
        ]


def long_history(newer: int) -> tuple[ExperienceInput, ...]:
    """Three marked runs, older than ``newer`` unmarked runs."""
    marked = [
        recovery(i).evolve(description=f"marked run {i}", external_id=f"marked-{i}")
        for i in range(3)
    ]
    return (*marked, *(recovery(10 + i) for i in range(newer)))


async def history_with_pattern(
    make: Factory, repository: InMemoryRepository, newer: int = 10
) -> tuple[list[str], Pattern]:
    """Ingest a long history and discover the marked pattern with unbounded limits."""
    lw = await make(repository=repository, detectors=(Marked(),))
    result = await lw.experiences.ingest(
        IngestExperiencesRequest(scope=SCOPE, experiences=long_history(newer))
    )
    await lw.patterns.discover(DiscoverPatternsRequest(scope=SCOPE))
    (pattern,) = (await patterns(lw)).values()
    return [item.experience_id for item in result.items], pattern


def bounded(**limits: int) -> LearnWeaveConfig:
    return LearnWeaveConfig(limits=OperationLimits.model_validate(limits))


async def test_survivors_older_than_the_run_limit_keep_the_pattern_alive(make: Factory) -> None:
    repository = InMemoryRepository()
    ids, pattern = await history_with_pattern(make, repository)
    lw = await make(bounded(max_records_per_run=4), repository=repository, detectors=(Marked(),))

    impact = await delete(lw, ids[0])

    # The newest four runs hold no marked run: judging the pattern on them would retire it.
    after = (await patterns(lw))[pattern.id]
    assert impact.revised_patterns == (pattern.id,)
    assert (impact.retired_patterns, impact.pending_patterns) == ((), ())
    assert after.status is not PatternStatus.RETIRED
    assert after.experience_ids == tuple(ids[1:3])
    assert after.support.sample_size == len(ids) - 1


@pytest.mark.parametrize("newer", [8, 9, 10])
async def test_survivors_are_read_across_full_partial_and_empty_pages(
    make: Factory, monkeypatch: pytest.MonkeyPatch, newer: int
) -> None:
    monkeypatch.setattr("learnweave.experiences.service._LOAD_PAGE", 3)
    repository = PagingRepository()
    ids, pattern = await history_with_pattern(make, repository, newer)
    lw = await make(bounded(max_records_per_run=2), repository=repository, detectors=(Marked(),))
    repository.limits.clear()

    impact = await delete(lw, ids[0])

    after = (await patterns(lw))[pattern.id]
    assert impact.revised_patterns == (pattern.id,)
    assert after.experience_ids == tuple(ids[1:3])
    assert after.support.sample_size == len(ids) - 1
    # Every survivor is read in pages no larger than the page size.
    assert max(repository.limits, default=0) == 3
    assert len(repository.limits) >= (len(ids) - 1) // 3


class PagingRepository(InMemoryRepository):
    """Records experience page sizes and can fail the Nth experience page."""

    def __init__(self) -> None:
        super().__init__()
        self.limits: list[int] = []
        self.fail_at: int | None = None

    @override
    async def page(self, kind: str, *args: Any, **kwargs: Any) -> Any:
        if kind == Experience.KIND:
            self.limits.append(kwargs["limit"])
            if self.fail_at is not None and len(self.limits) == self.fail_at:
                self.fail_at = None
                raise StorageError("connection lost")
        return await super().page(kind, *args, **kwargs)


async def test_a_pagination_failure_commits_nothing_and_the_deletion_can_be_retried(
    make: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("learnweave.experiences.service._LOAD_PAGE", 3)
    repository = PagingRepository()
    ids, pattern = await history_with_pattern(make, repository)
    lw = await make(repository=repository, detectors=(Marked(),))
    store = Store(repository)
    repository.limits.clear()
    repository.fail_at = 3

    with pytest.raises(StorageError):
        await delete(lw, ids[0])

    assert await store.get(Experience, SCOPE, ids[0]) is not None
    assert await store.find(DeletedExperience, SCOPE) == []
    assert (await patterns(lw))[pattern.id] == pattern
    impact = await delete(lw, ids[0])
    assert (impact.deleted, impact.revised_patterns) == ((ids[0],), (pattern.id,))


async def test_an_incomplete_history_leaves_patterns_pending_until_a_complete_retry(
    make: Factory,
) -> None:
    repository = InMemoryRepository()
    store = Store(repository)
    ids, pattern = await history_with_pattern(make, repository)
    capped = await make(
        bounded(max_reassessment_records=4), repository=repository, detectors=(Marked(),)
    )

    impact = await delete(capped, ids[0])

    assert impact.deleted == (ids[0],)
    assert impact.pending_patterns == (pattern.id,)
    assert (impact.revised_patterns, impact.retired_patterns) == ((), ())
    pending = (await patterns(capped))[pattern.id]
    assert pending.status is PatternStatus.PENDING_REASSESSMENT
    assert pending.version == pattern.version + 1
    assert "more than 4 experiences survive" in pending.status_reason
    assert pending.evidence_ids == pattern.evidence_ids
    (tombstone,) = await store.find(DeletedExperience, SCOPE)
    assert (tombstone.pending_patterns, tombstone.resolved) == ((pattern.id,), False)
    result = await capped.learning.synthesize(SynthesizeKnowledgeRequest(scope=SCOPE))
    assert pattern.id not in {*result.created, *result.revised}

    # Repeating under the same bound changes nothing and keeps the pattern pending.
    again = await delete(capped, ids[0])
    assert (again.already_deleted, again.pending_patterns) == ((ids[0],), (pattern.id,))
    assert (await patterns(capped))[pattern.id] == pending

    lw = await make(repository=repository, detectors=(Marked(),))
    retried = await delete(lw, ids[0])

    assert retried.revised_patterns == (pattern.id,)
    assert retried.pending_patterns == ()
    after = (await patterns(lw))[pattern.id]
    assert after.status is not PatternStatus.PENDING_REASSESSMENT
    assert after.experience_ids == tuple(ids[1:3])
    assert after.evidence_ids == (f"{after.id}@v{after.version}:analysis",)
    (tombstone,) = await store.find(DeletedExperience, SCOPE)
    assert (tombstone.pending_patterns, tombstone.resolved) == ((), True)

    settled = await delete(lw, ids[0])
    assert (settled.revised_patterns, settled.pending_patterns) == ((), ())
    assert (await patterns(lw))[pattern.id] == after


async def test_discovery_over_part_of_the_history_neither_retires_nor_settles_patterns(
    make: Factory,
) -> None:
    repository = InMemoryRepository()
    ids, pattern = await history_with_pattern(make, repository)
    capped = await make(
        bounded(max_reassessment_records=4), repository=repository, detectors=(Marked(),)
    )
    await delete(capped, ids[0])
    partial = await make(
        bounded(max_records_per_run=4), repository=repository, detectors=(Marked(),)
    )

    result = await partial.patterns.discover(DiscoverPatternsRequest(scope=SCOPE))

    assert (result.complete, result.analysed_experiences, result.retired) == (False, 4, ())
    assert (await patterns(partial))[pattern.id].status is PatternStatus.PENDING_REASSESSMENT

    lw = await make(repository=repository, detectors=(Marked(),))
    complete = await lw.patterns.discover(DiscoverPatternsRequest(scope=SCOPE))

    assert complete.complete
    assert complete.updated == (pattern.id,)
    after = (await patterns(lw))[pattern.id]
    assert after.status is not PatternStatus.PENDING_REASSESSMENT
    assert after.experience_ids == tuple(ids[1:3])


async def test_patterns_settled_by_discovery_are_not_versioned_again_by_a_retry(
    make: Factory,
) -> None:
    repository = InMemoryRepository()
    store = Store(repository)
    ids, pattern = await history_with_pattern(make, repository)
    capped = await make(
        bounded(max_reassessment_records=4), repository=repository, detectors=(Marked(),)
    )
    await delete(capped, ids[0])
    pending = (await patterns(capped))[pattern.id]

    # A second deletion under the same bound keeps the already pending pattern as it is.
    second = await delete(capped, ids[1])

    assert second.pending_patterns == (pattern.id,)
    assert (await patterns(capped))[pattern.id] == pending

    lw = await make(repository=repository, detectors=(Marked(),))
    await lw.patterns.discover(DiscoverPatternsRequest(scope=SCOPE))
    settled = (await patterns(lw))[pattern.id]
    assert settled.status is not PatternStatus.PENDING_REASSESSMENT

    retried = await delete(lw, ids[0], ids[1])

    assert (retried.revised_patterns, retried.pending_patterns) == ((), ())
    assert (await patterns(lw))[pattern.id] == settled
    assert all(tombstone.resolved for tombstone in await store.find(DeletedExperience, SCOPE))


async def test_retired_patterns_stay_retired_when_the_history_is_incomplete(
    make: Factory,
) -> None:
    repository = InMemoryRepository()
    ids, pattern = await history_with_pattern(make, repository)
    capped = await make(
        bounded(max_reassessment_records=4), repository=repository, detectors=(Marked(),)
    )
    retired = await capped.patterns.retire(
        RetirePatternRequest(scope=SCOPE, pattern_id=pattern.id, reason="obsolete", actor="sre")
    )

    impact = await delete(capped, ids[0])

    assert pattern.id in impact.affected_patterns
    assert impact.pending_patterns == ()
    assert (await patterns(capped))[pattern.id] == retired


async def test_deletion_erases_withdrawn_knowledge_from_the_retrieval_index(
    lw: LearnWeave, clock: Clock
) -> None:
    active = await active_procedure(lw, clock, evidence=False)
    deleted = active.source_experience_ids

    impact = await delete(lw, *deleted)

    assert impact.index_erasure_pending == ()
    # A purge reports documents it still found; the deletion already erased them.
    assert await lw._index.purge(SCOPE, [active.id]) == ()
    report = await lw.experiences.verify_erasure(
        VerifyErasureRequest(scope=SCOPE, experience_id=deleted[0])
    )
    assert report.complete
    assert (report.source_records, report.index_residue) == (0, ())
    assert "backups and replicas of the storage" in report.unverified


async def test_failed_index_erasure_keeps_the_deletion_unresolved_until_repeated(
    lw: LearnWeave, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    active = await active_procedure(lw, clock, evidence=False)
    deleted = active.source_experience_ids
    engine = lw._index._engine

    async def unavailable(request: object) -> None:
        raise RuntimeError("index unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(engine, "purge", unavailable)
        impact = await delete(lw, *deleted)
        assert impact.index_erasure_pending == (active.id,)
        report = await lw.experiences.verify_erasure(
            VerifyErasureRequest(scope=SCOPE, experience_id=deleted[0])
        )
        assert (report.resolved, report.index_unverified, report.complete) == (False, True, False)

    retried = await delete(lw, *deleted)

    assert retried.already_deleted == tuple(sorted(deleted))
    assert retried.index_erasure_pending == ()
    report = await lw.experiences.verify_erasure(
        VerifyErasureRequest(scope=SCOPE, experience_id=deleted[0])
    )
    assert report.complete


async def test_erasure_check_reports_an_experience_that_was_never_deleted(
    lw: LearnWeave, clock: Clock
) -> None:
    active = await active_procedure(lw, clock, evidence=False)

    report = await lw.experiences.verify_erasure(
        VerifyErasureRequest(scope=SCOPE, experience_id=active.source_experience_ids[0])
    )

    assert (report.tombstone, report.complete) == (False, False)
    assert report.source_records >= 1


async def test_deletion_rereads_survivors_when_the_history_changes_meanwhile(
    lw: LearnWeave, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    active = await active_procedure(lw, clock, evidence=False)
    service = lw.experiences._experiences
    survivors = service.survivors
    calls: list[int] = []

    async def racing(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        found = await survivors(*args, **kwargs)
        if len(calls) == 1:
            await lw.experiences.ingest(
                IngestExperiencesRequest(scope=SCOPE, experiences=[recovery(700)])
            )
        return found

    monkeypatch.setattr(service, "survivors", racing)
    impact = await delete(lw, active.source_experience_ids[0])

    assert len(calls) == 2
    assert impact.deleted == (active.source_experience_ids[0],)
