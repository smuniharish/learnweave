"""Complete pattern-to-experience dependencies, beyond the bounded presentation references."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, override

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from learnweave import Components, LearnWeave, LearnWeaveConfig
from learnweave.config import OperationLimits
from learnweave.errors import ConflictError, StorageError
from learnweave.evidence import AssessEvidenceRequest, ExclusionReason
from learnweave.evidence.models import analysis_evidence_id, withdrawn
from learnweave.experiences import (
    DeletedExperience,
    DeleteExperiencesRequest,
    ExperienceInput,
    IngestExperiencesRequest,
)
from learnweave.experiences.models import Deletions, deletions
from learnweave.intelligence import (
    Detection,
    DiscoverPatternsRequest,
    ListPatternsRequest,
    PatternDetector,
    PatternDraft,
    PatternStatus,
    PatternType,
    StabilityAssessment,
    SupportStatistics,
)
from learnweave.intelligence.models import MAX_REFERENCES, MembershipRole, PatternMembership
from learnweave.knowledge import KnowledgeType
from learnweave.repositories.base import Store
from learnweave.repositories.memory import InMemoryRepository
from learnweave.repositories.sqlite import SQLiteRepository
from tests.support import OTHER_SCOPE, SCOPE, START, provenance, recovery

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from learnweave.core.models import Scope
    from learnweave.experiences import DeletionImpact
    from learnweave.intelligence import DetectionContext, Pattern
    from learnweave.repositories.base import Operation, Repository
    from tests.conftest import Factory

LARGE = MAX_REFERENCES + 50


class Tagged(PatternDetector):
    """Pattern ``<key>`` is supported by runs tagged ``<key>+`` and contradicted by ``<key>-``."""

    name = "tagged"

    @override
    def detect(self, context: DetectionContext) -> list[PatternDraft]:
        drafts = []
        for key in ("a", "b", "c"):
            support = self._tagged(context, f"{key}+")
            counter = self._tagged(context, f"{key}-")
            if support:
                drafts.append(self._draft(key, support, counter))
        return drafts

    @staticmethod
    def _tagged(context: DetectionContext, tag: str) -> tuple[str, ...]:
        return tuple(
            view.experience.id
            for view in context.views
            if tag in view.experience.description.split()
        )

    @staticmethod
    def _draft(key: str, support: tuple[str, ...], counter: tuple[str, ...]) -> PatternDraft:
        size = len(support) + len(counter)
        return PatternDraft(
            signature=(key,),
            type=PatternType.FREQUENCY,
            subject=f"tag {key}",
            claim=f"Tag {key} held in {len(support)} of {size} runs.",
            explanation=f"Counted tag {key}.",
            representation={"key": key},
            experience_ids=support,
            counter_experience_ids=counter,
            support=SupportStatistics(
                sample_size=size,
                matches=len(support),
                rate=len(support) / size,
                independent_sources=3,
                sources=("a", "b", "c"),
            ),
            stability=StabilityAssessment(early_rate=0.5, late_rate=0.5, drift=0.0, stable=True),
            detection=Detection(detector="tagged", method="count"),
            knowledge_type=KnowledgeType.BEHAVIORAL,
            first_observed=START,
            last_observed=START,
        )


def run(index: int, *tags: str) -> ExperienceInput:
    return recovery(index).evolve(
        description=f"run {index} {' '.join(tags)}", external_id=f"tagged-{index}"
    )


async def ingest(
    lw: LearnWeave, runs: Sequence[ExperienceInput], scope: Scope = SCOPE
) -> list[str]:
    ids: list[str] = []
    for start in range(0, len(runs), 500):
        result = await lw.experiences.ingest(
            IngestExperiencesRequest(scope=scope, experiences=tuple(runs[start : start + 500]))
        )
        ids.extend(item.experience_id for item in result.items)
    return ids


async def patterns(lw: LearnWeave, scope: Scope = SCOPE) -> dict[str, Pattern]:
    found = await lw.patterns.list(ListPatternsRequest(scope=scope))
    return {pattern.subject: pattern for pattern in found}


async def delete(lw: LearnWeave, *ids: str, scope: Scope = SCOPE) -> DeletionImpact:
    return await lw.experiences.delete(
        DeleteExperiencesRequest(
            scope=scope, experience_ids=frozenset(ids), reason="data_subject_request"
        )
    )


async def members(store: Store, pattern: Pattern) -> dict[MembershipRole, set[str]]:
    found: dict[MembershipRole, set[str]] = {role: set() for role in MembershipRole}
    for record in await store.find(
        PatternMembership, pattern.scope, field="pattern", value=pattern.id
    ):
        found[record.role].add(record.experience_id)
    return found


class Corpus:
    """``a``: LARGE supporting and LARGE contradicting runs; ``b`` shares some; ``c`` is unrelated."""

    def __init__(self, ids: list[str]) -> None:
        self.ids = ids
        self.support = ids[:LARGE]
        self.counter = ids[LARGE : 2 * LARGE]
        self.shared = ids[2 * LARGE : 2 * LARGE + 6]
        self.unrelated = ids[2 * LARGE + 6 :]


def corpus_runs() -> list[ExperienceInput]:
    runs = [run(i, "a+") for i in range(LARGE)]
    runs += [run(LARGE + i, "a-") for i in range(LARGE)]
    runs += [run(2 * LARGE + i, "a+", "b+") for i in range(6)]
    runs += [run(2 * LARGE + 6 + i, "c+") for i in range(4)]
    return runs


type Backend = Callable[[], Repository]


@pytest.fixture(params=["memory", "sqlite"])
def backend(request: pytest.FixtureRequest, tmp_path: Path) -> Backend:
    if request.param == "memory":
        repository = InMemoryRepository()
        return lambda: repository
    return lambda: SQLiteRepository(tmp_path / "lw.db")


@pytest.fixture
async def corpus(make: Factory, backend: Backend) -> tuple[LearnWeave, Store, Corpus]:
    repository = backend()
    lw = await make(repository=repository, detectors=(Tagged(),))
    ids = await ingest(lw, corpus_runs())
    await lw.patterns.discover(DiscoverPatternsRequest(scope=SCOPE))
    return lw, Store(repository), Corpus(ids)


def assert_excludes(pattern: Pattern, deleted: Sequence[str]) -> None:
    assert not set(deleted) & {*pattern.experience_ids, *pattern.counter_experience_ids}


async def test_memberships_record_every_experience_while_references_stay_bounded(
    corpus: tuple[LearnWeave, Store, Corpus],
) -> None:
    lw, store, data = corpus
    a = (await patterns(lw))["tag a"]

    assert len(a.experience_ids) == len(a.counter_experience_ids) == MAX_REFERENCES
    assert a.members_indexed
    assert not a.membership_incomplete
    assert await members(store, a) == {
        MembershipRole.SUPPORTING: {*data.support, *data.shared},
        MembershipRole.CONTRADICTING: set(data.counter),
        MembershipRole.COMPARISON: set(),
    }


@pytest.mark.parametrize("role", ["support", "counter"])
async def test_deleting_an_experience_beyond_the_reference_window_revises_the_pattern(
    corpus: tuple[LearnWeave, Store, Corpus], role: str
) -> None:
    lw, store, data = corpus
    before = await patterns(lw)
    a = before["tag a"]
    target = getattr(data, role)[-1]
    assert target not in {*a.experience_ids, *a.counter_experience_ids}

    impact = await delete(lw, target)

    after = await patterns(lw)
    assert impact.affected_patterns == impact.revised_patterns == (a.id,)
    revised = after["tag a"]
    assert revised.version == a.version + 1
    assert revised.support.sample_size == a.support.sample_size - 1
    expected = a.support.matches - (role == "support")
    assert revised.support.matches == expected
    assert target not in set().union(*(await members(store, revised)).values())
    assert revised.evidence_ids == (analysis_evidence_id(a.id, revised.version),)
    assert after["tag b"] == before["tag b"]
    assert after["tag c"] == before["tag c"]
    (tombstone,) = await store.find(DeletedExperience, SCOPE)
    assert tombstone.affected_pattern_versions == (a.version_id,)
    report = await lw.evidence.assess(AssessEvidenceRequest(scope=SCOPE, subject_id=a.id))
    assert {(item.evidence_id, item.reason) for item in report.excluded} >= {
        (a.evidence_ids[0], ExclusionReason.WITHDRAWN)
    }
    assert revised.evidence_ids[0] in {item.id for item in report.evidence}


async def test_deleting_several_experiences_revises_every_dependent_pattern(
    corpus: tuple[LearnWeave, Store, Corpus],
) -> None:
    lw, store, data = corpus
    before = await patterns(lw)
    targets = (data.support[-2], data.counter[-3], data.shared[0], data.shared[1])

    impact = await delete(lw, *targets)

    a, b = before["tag a"], before["tag b"]
    assert set(impact.affected_patterns) == set(impact.revised_patterns) == {a.id, b.id}
    after = await patterns(lw)
    assert after["tag a"].support.sample_size == a.support.sample_size - 4
    assert after["tag a"].support.matches == a.support.matches - 3
    assert after["tag b"].support.matches == b.support.matches - 2
    assert after["tag c"] == before["tag c"]
    for pattern in (after["tag a"], after["tag b"]):
        assert_excludes(pattern, targets)
        assert not set(targets) & set().union(*(await members(store, pattern)).values())
    tombstones = {t.id: t for t in await store.find(DeletedExperience, SCOPE)}
    assert set(tombstones[data.shared[0]].affected_patterns) == {a.id, b.id}
    assert tombstones[data.support[-2]].affected_patterns == (a.id,)


async def test_repeating_a_deletion_is_idempotent(
    corpus: tuple[LearnWeave, Store, Corpus],
) -> None:
    lw, store, data = corpus
    await delete(lw, data.counter[-1])
    state = await patterns(lw)
    memberships = await store.find(PatternMembership, SCOPE)

    again = await delete(lw, data.counter[-1])

    assert again.already_deleted == (data.counter[-1],)
    assert (again.affected_patterns, again.revised_patterns) == ((), ())
    assert await patterns(lw) == state
    assert await store.find(PatternMembership, SCOPE) == memberships


async def test_patterns_and_memberships_survive_a_restart(make: Factory, tmp_path: Path) -> None:
    path = tmp_path / "lw.db"
    first = await make(repository=SQLiteRepository(path), detectors=(Tagged(),))
    data = Corpus(await ingest(first, corpus_runs()))
    await first.patterns.discover(DiscoverPatternsRequest(scope=SCOPE))
    a = (await patterns(first))["tag a"]
    await first.close()

    reopened = SQLiteRepository(path)
    lw = await make(repository=reopened, detectors=(Tagged(),))
    impact = await delete(lw, data.support[-1])

    assert impact.revised_patterns == (a.id,)
    await lw.close()
    async with SQLiteRepository(path) as repository:
        store = Store(repository)
        revised = await store.get(type(a), SCOPE, a.id)
        assert revised is not None
        assert revised.version == a.version + 1
        found = await members(store, revised)
    assert data.support[-1] not in found[MembershipRole.SUPPORTING]
    assert len(found[MembershipRole.SUPPORTING]) == LARGE + 5


async def test_deletions_in_one_scope_never_affect_another(make: Factory) -> None:
    lw = await make(detectors=(Tagged(),))
    mine = await ingest(lw, [run(i, "a+") for i in range(4)])
    theirs = await ingest(lw, [run(i, "a+") for i in range(4)], scope=OTHER_SCOPE)
    await lw.patterns.discover(DiscoverPatternsRequest(scope=SCOPE))
    await lw.patterns.discover(DiscoverPatternsRequest(scope=OTHER_SCOPE))
    other = await patterns(lw, OTHER_SCOPE)

    impact = await delete(lw, mine[0])

    assert impact.revised_patterns == ((await patterns(lw))["tag a"].id,)
    assert await patterns(lw, OTHER_SCOPE) == other
    assert (await delete(lw, theirs[0])).not_found == (theirs[0],)


async def test_an_interrupted_deletion_commits_nothing_and_can_be_retried(
    make: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = InMemoryRepository()
    store = Store(repository)
    lw = await make(repository=repository, detectors=(Tagged(),))
    data = Corpus(await ingest(lw, corpus_runs()))
    await lw.patterns.discover(DiscoverPatternsRequest(scope=SCOPE))
    before = await patterns(lw)
    memberships = await store.find(PatternMembership, SCOPE)
    commit = repository.commit

    async def failing(operations: Sequence[Operation]) -> None:
        raise StorageError("disk full")

    monkeypatch.setattr(repository, "commit", failing)
    with pytest.raises(StorageError):
        await delete(lw, data.support[-1])
    monkeypatch.setattr(repository, "commit", commit)

    assert await patterns(lw) == before
    assert await store.find(PatternMembership, SCOPE) == memberships
    retried = await delete(lw, data.support[-1])
    assert retried.revised_patterns == (before["tag a"].id,)
    assert_excludes((await patterns(lw))["tag a"], [data.support[-1]])


async def test_concurrent_deletions_never_lose_an_update(
    corpus: tuple[LearnWeave, Store, Corpus],
) -> None:
    lw, store, data = corpus
    targets = [data.support[-1], data.counter[-1], data.support[-4]]

    results = await asyncio.gather(*(delete(lw, ref) for ref in targets), return_exceptions=True)

    for ref, result in zip(targets, results, strict=True):
        if isinstance(result, ConflictError):
            await delete(lw, ref)
        else:
            assert not isinstance(result, BaseException), result
    a = (await patterns(lw))["tag a"]
    assert a.support.sample_size == 2 * LARGE + 6 - 3
    found = await members(store, a)
    assert not set(targets) & (
        found[MembershipRole.SUPPORTING] | found[MembershipRole.CONTRADICTING]
    )
    assert all(t.resolved for t in await store.find(DeletedExperience, SCOPE))


async def test_an_incomplete_history_leaves_the_pattern_pending_until_a_complete_retry(
    make: Factory,
) -> None:
    repository = InMemoryRepository()
    store = Store(repository)
    lw = await make(repository=repository, detectors=(Tagged(),))
    data = Corpus(await ingest(lw, corpus_runs()))
    await lw.patterns.discover(DiscoverPatternsRequest(scope=SCOPE))
    a = (await patterns(lw))["tag a"]
    capped = await make(
        LearnWeaveConfig(limits=OperationLimits(max_reassessment_records=10)),
        repository=repository,
        detectors=(Tagged(),),
    )

    impact = await delete(capped, data.counter[-1])

    assert a.id in impact.pending_patterns
    pending = (await patterns(capped))["tag a"]
    assert pending.status is PatternStatus.PENDING_REASSESSMENT
    assert pending.evidence_ids == a.evidence_ids

    retried = await delete(lw, data.counter[-1])

    assert a.id in retried.revised_patterns
    assert retried.pending_patterns == ()
    after = (await patterns(lw))["tag a"]
    assert after.status is not PatternStatus.PENDING_REASSESSMENT
    assert data.counter[-1] not in (await members(store, after))[MembershipRole.CONTRADICTING]
    (tombstone,) = await store.find(DeletedExperience, SCOPE)
    assert tombstone.resolved
    # The analysis of every version that held the experience is withdrawn, the new one counts.
    report = await lw.evidence.assess(AssessEvidenceRequest(scope=SCOPE, subject_id=a.id))
    assert {item.id for item in report.evidence} == {after.evidence_ids[0]}


async def legacy(store: Store, pattern: Pattern) -> Pattern:
    """Store a version of ``pattern`` as written before membership tracking.

    Such versions are unindexed and their digest covers the truncated references.
    """
    old = pattern.evolve(
        version=pattern.version + 1, members_indexed=False, content_digest="truncated"
    )
    stored = await store.find(PatternMembership, SCOPE, field="pattern", value=pattern.id)
    await store.commit(
        [
            Store.put(old, expected_revision=pattern.version),
            *(Store.delete(PatternMembership, SCOPE, record.id) for record in stored),
        ]
    )
    return old


async def test_truncated_patterns_stored_before_membership_tracking_are_reassessed(
    corpus: tuple[LearnWeave, Store, Corpus],
) -> None:
    lw, store, data = corpus
    a = await legacy(store, (await patterns(lw))["tag a"])
    c = (await patterns(lw))["tag c"]
    assert a.membership_incomplete

    impact = await delete(lw, data.unrelated[0])

    # Its references were truncated, so any deletion may concern it; it is rebuilt complete.
    assert set(impact.affected_patterns) == {a.id, c.id}
    rebuilt = (await patterns(lw))["tag a"]
    assert rebuilt.members_indexed
    assert not rebuilt.membership_incomplete
    assert rebuilt.version == a.version + 1
    assert len((await members(store, rebuilt))[MembershipRole.CONTRADICTING]) == LARGE

    later = await delete(lw, data.counter[-1])

    assert later.affected_patterns == (a.id,)


async def test_complete_legacy_patterns_are_found_through_their_references(
    make: Factory,
) -> None:
    repository = InMemoryRepository()
    store = Store(repository)
    lw = await make(repository=repository, detectors=(Tagged(),))
    ids = await ingest(lw, [run(i, "a+") for i in range(4)] + [run(9, "c+")])
    await lw.patterns.discover(DiscoverPatternsRequest(scope=SCOPE))
    a = await legacy(store, (await patterns(lw))["tag a"])
    assert not a.membership_incomplete

    impact = await delete(lw, ids[0])

    assert impact.affected_patterns == impact.revised_patterns == (a.id,)
    assert (await members(store, (await patterns(lw))["tag a"]))[MembershipRole.SUPPORTING] == set(
        ids[1:4]
    )


async def test_rediscovery_brings_memberships_in_line_with_the_pattern(make: Factory) -> None:
    repository = InMemoryRepository()
    store = Store(repository)
    lw = await make(repository=repository, detectors=(Tagged(),))
    ids = await ingest(lw, [run(i, "a+") for i in range(4)])
    await lw.patterns.discover(DiscoverPatternsRequest(scope=SCOPE))
    more = await ingest(lw, [run(10, "a-"), run(11, "a+")])

    await lw.patterns.discover(DiscoverPatternsRequest(scope=SCOPE))

    a = (await patterns(lw))["tag a"]
    assert await members(store, a) == {
        MembershipRole.SUPPORTING: {*ids, more[1]},
        MembershipRole.CONTRADICTING: {more[0]},
        MembershipRole.COMPARISON: set(),
    }


@settings(max_examples=10, deadline=None)
@given(
    st.lists(st.sampled_from(["a+", "a-", "b+"]), min_size=2, max_size=12).flatmap(
        lambda tags: st.tuples(
            st.just(tags),
            st.sets(st.integers(min_value=1, max_value=len(tags)), min_size=1),
        )
    )
)
def test_any_deleted_experience_is_found_and_never_counted(
    case: tuple[list[str], set[int]],
) -> None:
    tags, positions = case
    asyncio.run(_delete_and_check(["a+", *tags], positions))


async def _delete_and_check(tags: list[str], positions: set[int]) -> None:
    async with LearnWeave(components=Components(detectors=(Tagged(),))) as lw:
        ids = await ingest(lw, [run(i, tag) for i, tag in enumerate(tags)])
        await lw.patterns.discover(DiscoverPatternsRequest(scope=SCOPE))
        before = await patterns(lw)
        targets = [ids[i] for i in positions]
        store = lw.experiences._experiences._store

        impact = await delete(lw, *targets)

        dependent = {
            pattern.id
            for pattern in before.values()
            if set(targets) & {*pattern.experience_ids, *pattern.counter_experience_ids}
        }
        assert set(impact.affected_patterns) == dependent
        for pattern in (await patterns(lw)).values():
            if pattern.status is not PatternStatus.RETIRED:
                assert_excludes(pattern, targets)
                assert not set(targets) & set().union(*(await members(store, pattern)).values())


def test_analysis_evidence_of_deleted_pattern_versions_is_withdrawn() -> None:
    from learnweave.evidence.models import ANALYSIS_SOURCE, Evidence

    deleted = Deletions(experiences={}, pattern_versions={"pat-1": 2})
    analysis = Evidence.model_construct(
        id=analysis_evidence_id("pat-1", 2),
        provenance=provenance(ANALYSIS_SOURCE),
        experience_refs=(),
        recorded_at=START,
    )

    assert deleted.depended("pat-1", 1)
    assert deleted.depended("pat-1", 2)
    assert not deleted.depended("pat-1", 3)
    assert not deleted.depended("pat-2", 1)
    assert withdrawn(analysis, deleted)
    assert not withdrawn(analysis.model_copy(update={"id": "pat-1@v3:analysis"}), deleted)
    assert not withdrawn(analysis.model_copy(update={"id": "pat-1:analysis"}), deleted)
    assert not withdrawn(analysis.model_copy(update={"provenance": provenance("chaos")}), deleted)


async def test_deletions_collects_the_newest_version_per_pattern(make: Factory) -> None:
    lw = await make()
    store = lw.experiences._experiences._store
    tombstones = [
        DeletedExperience(
            id=f"exp-{i}",
            scope=SCOPE,
            deleted_at=START,
            reason="data_subject_request",
            actor="dpo",
            affected_pattern_versions=versions,
        )
        for i, versions in enumerate([("pat-1@v2", "pat-2@v1"), ("pat-1@v4",), ("pat-1@v3",)])
    ]
    await store.commit([Store.put(item, expected_revision=0) for item in tombstones])

    found = await deletions(store, SCOPE)

    assert found.pattern_versions == {"pat-1": 4, "pat-2": 1}
    assert set(found.experiences) == {"exp-0", "exp-1", "exp-2"}
