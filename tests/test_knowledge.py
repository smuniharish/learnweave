"""Authoritative knowledge reads, bitemporal history, applicability and the ledger."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from learnweave import LearnWeaveConfig
from learnweave.config import GovernanceConfig, GovernancePolicy
from learnweave.core.models import Condition, ConditionOperator, SourceKind
from learnweave.core.resilience import ExternalCaller
from learnweave.core.runtime import AllowAllPolicy, Runtime
from learnweave.errors import ConflictError, InvalidTransitionError, NotFoundError
from learnweave.evaluation import RecordUsageRequest
from learnweave.evidence.models import EvidenceInput, EvidenceType, VerificationStatus
from learnweave.governance import (
    ChangeLifecycleRequest,
    LifecycleAction,
    SupersedeKnowledgeRequest,
)
from learnweave.knowledge import (
    Applicability,
    ApplicabilityRequest,
    GetKnowledgeRequest,
    KnowledgeAsOfRequest,
    KnowledgeHistoryRequest,
    KnowledgeStatus,
    KnowledgeType,
    ListKnowledgeRequest,
    UsageOutcome,
)
from learnweave.knowledge.applicability import assess_applicability
from learnweave.knowledge.ledger import Chain, KnowledgeLedger, Transition
from learnweave.knowledge.models import TemporalValidity
from learnweave.learning import ProposeKnowledgeRequest
from learnweave.repositories.base import Store
from learnweave.repositories.memory import InMemoryRepository
from learnweave.temporal import ReassessKnowledgeRequest, ReassessmentTrigger
from tests.support import SCOPE, START, approve, provenance

if TYPE_CHECKING:
    from learnweave import LearnWeave
    from learnweave.core.models import ContextValue
    from learnweave.knowledge.models import KnowledgeArtifact
    from tests.conftest import Factory
    from tests.support import Clock

REVIEWED = GovernancePolicy(
    name="reviewed", min_evidence_strength=0.0, min_independent_sources=1, min_confidence=0.0
)


@pytest.fixture
async def lw(make: Factory) -> LearnWeave:
    """Every proposal meets policy and waits for a human reviewer."""
    return await make(LearnWeaveConfig(governance=GovernanceConfig(policies=(REVIEWED,))))


CONDITIONS = (
    Condition(attribute="service", value="payments-api"),
    Condition(attribute="replicas", operator=ConditionOperator.GTE, value=2),
)


async def propose(
    lw: LearnWeave,
    claim: str = "Drain the node before patching it.",
    *,
    knowledge_type: KnowledgeType = KnowledgeType.PROCEDURAL,
    subject: str = "node patching",
) -> KnowledgeArtifact:
    sources = ("sre-1", "sre-2")
    return await lw.learning.propose(
        ProposeKnowledgeRequest(
            scope=SCOPE,
            claim=claim,
            knowledge_type=knowledge_type,
            subject=subject,
            explanation="Patching loaded nodes dropped requests.",
            conditions=CONDITIONS,
            evidence=tuple(
                EvidenceInput(
                    type=EvidenceType.EXPERIMENT,
                    subject_ids=("node-patching",),
                    summary=f"{source} reproduced dropped requests",
                    provenance=provenance(source, SourceKind.HUMAN),
                    source_credibility=0.9,
                    verification=VerificationStatus.VERIFIED,
                    reproducible=True,
                    observed_at=START,
                )
                for source in sources
            ),
            provenance=provenance("ops-lead", SourceKind.HUMAN),
        )
    )


async def test_knowledge_versions_are_readable_by_version_and_recording_time(
    lw: LearnWeave, clock: Clock
) -> None:
    proposed_at = clock()
    pending = await propose(lw)
    assert pending.status is KnowledgeStatus.PENDING_REVIEW
    clock.advance(days=1)
    active = await approve(lw, pending)
    assert active.status is KnowledgeStatus.ACTIVE

    def get(**options: object) -> GetKnowledgeRequest:
        return GetKnowledgeRequest.model_validate(
            {"scope": SCOPE, "artifact_id": pending.id, **options}
        )

    assert (await lw.knowledge.get(get())).version == active.version
    first = await lw.knowledge.get(get(version=1))
    assert (first.version, first.status) == (1, KnowledgeStatus.CANDIDATE)
    with pytest.raises(NotFoundError, match="version not found"):
        await lw.knowledge.get(get(version=99))
    with pytest.raises(NotFoundError):
        await lw.knowledge.get(GetKnowledgeRequest(scope=SCOPE, artifact_id="kn_missing"))

    history = await lw.knowledge.history(
        KnowledgeHistoryRequest(scope=SCOPE, artifact_id=pending.id)
    )
    assert [a.version for a in history] == list(range(1, active.version + 1))
    assert history[0].status is KnowledgeStatus.CANDIDATE
    assert history[-1].status is KnowledgeStatus.ACTIVE
    with pytest.raises(NotFoundError):
        await lw.knowledge.history(KnowledgeHistoryRequest(scope=SCOPE, artifact_id="kn_missing"))

    def as_of(at: object) -> KnowledgeAsOfRequest:
        return KnowledgeAsOfRequest.model_validate(
            {"scope": SCOPE, "artifact_id": pending.id, "recorded_at": at}
        )

    then = await lw.knowledge.as_of(as_of(proposed_at + timedelta(hours=1)))
    assert (then.version, then.status) == (pending.version, KnowledgeStatus.PENDING_REVIEW)
    now = await lw.knowledge.as_of(as_of(clock()))
    assert now.status is KnowledgeStatus.ACTIVE
    with pytest.raises(NotFoundError, match="did not exist"):
        await lw.knowledge.as_of(as_of(proposed_at - timedelta(seconds=1)))


async def test_every_version_records_when_it_entered_the_ledger(
    lw: LearnWeave, clock: Clock
) -> None:
    created = clock()
    pending = await propose(lw)
    replacement = await propose(lw, "Drain the node and wait for zero connections.")
    times = {"proposed": created}
    for step, change in (
        ("approved", None),
        ("suspended", LifecycleAction.SUSPEND),
        ("reactivated", LifecycleAction.REACTIVATE),
    ):
        clock.advance(hours=1)
        times[step] = clock()
        latest = await lw.knowledge.get(GetKnowledgeRequest(scope=SCOPE, artifact_id=pending.id))
        if change is None:
            await approve(lw, latest)
        else:
            await lw.governance.change(
                ChangeLifecycleRequest(
                    scope=SCOPE,
                    artifact_id=pending.id,
                    action=change,
                    actor="sre-lead",
                    principal="sre-lead",
                    reason=step,
                )
            )
    clock.advance(hours=1)
    times["reassessed"] = clock()
    await lw.temporal.reassess(
        ReassessKnowledgeRequest(
            scope=SCOPE,
            trigger=ReassessmentTrigger.HUMAN,
            reason="quarterly review",
            artifact_ids=frozenset({pending.id}),
            require_review=True,
        )
    )
    await approve(
        lw, await lw.knowledge.get(GetKnowledgeRequest(scope=SCOPE, artifact_id=pending.id))
    )
    await approve(lw, replacement)
    clock.advance(hours=1)
    times["superseded"] = clock()
    await lw.governance.supersede(
        SupersedeKnowledgeRequest(
            scope=SCOPE,
            artifact_id=pending.id,
            replacement_id=replacement.id,
            principal="sre-lead",
            reason="wait for connections",
        )
    )
    clock.advance(hours=-5)
    await lw.governance.change(
        ChangeLifecycleRequest(
            scope=SCOPE,
            artifact_id=replacement.id,
            action=LifecycleAction.SUSPEND,
            principal="sre-lead",
            reason="clock went backwards",
        )
    )

    history = await lw.knowledge.history(
        KnowledgeHistoryRequest(scope=SCOPE, artifact_id=pending.id)
    )
    recorded = [version.temporal.recorded_at for version in history]
    assert recorded == sorted(recorded)
    assert {v.temporal.valid_from for v in history} == {history[0].temporal.valid_from}
    by_status = {(v.status, v.temporal.recorded_at) for v in history}
    assert {
        (KnowledgeStatus.CANDIDATE, times["proposed"]),
        (KnowledgeStatus.PENDING_REVIEW, times["proposed"]),
        (KnowledgeStatus.ACTIVE, times["approved"]),
        (KnowledgeStatus.SUSPENDED, times["suspended"]),
        (KnowledgeStatus.ACTIVE, times["reactivated"]),
        (KnowledgeStatus.PENDING_REVIEW, times["reassessed"]),
        (KnowledgeStatus.SUPERSEDED, times["superseded"]),
    } <= by_status
    replaced = await lw.knowledge.history(
        KnowledgeHistoryRequest(scope=SCOPE, artifact_id=replacement.id)
    )
    assert replaced[-1].status is KnowledgeStatus.SUSPENDED
    assert replaced[-1].temporal.recorded_at == times["superseded"]

    async def at(moment: object) -> KnowledgeArtifact:
        return await lw.knowledge.as_of(
            KnowledgeAsOfRequest.model_validate(
                {"scope": SCOPE, "artifact_id": pending.id, "recorded_at": moment}
            )
        )

    with pytest.raises(NotFoundError, match="did not exist"):
        await at(created - timedelta(microseconds=1))
    same_instant = [v for v in history if v.temporal.recorded_at == created]
    assert len(same_instant) > 1
    assert (await at(created)).version == max(v.version for v in same_instant)
    for step, status in (
        ("approved", KnowledgeStatus.ACTIVE),
        ("suspended", KnowledgeStatus.SUSPENDED),
        ("reactivated", KnowledgeStatus.ACTIVE),
        ("reassessed", KnowledgeStatus.ACTIVE),
    ):
        between = await at(times[step] + timedelta(minutes=30))
        assert between.status is status
        assert between.temporal.recorded_at <= times[step] + timedelta(minutes=30)
        before = await at(times[step] - timedelta(microseconds=1))
        assert before.temporal.recorded_at < times[step]
    assert (await at(times["superseded"] + timedelta(days=365))).version == history[-1].version


async def test_knowledge_lists_filter_by_status_type_and_subject(
    lw: LearnWeave, clock: Clock
) -> None:
    patching = await propose(lw)
    clock.advance(hours=1)
    preference = await propose(
        lw, "Operators prefer maintenance on Tuesdays.", knowledge_type=KnowledgeType.PREFERENCE
    )
    clock.advance(hours=1)
    other = await propose(lw, "Rotate certificates monthly.", subject="certificates")
    clock.advance(hours=1)
    active = await approve(lw, patching)

    async def ids(**options: object) -> list[str]:
        request = ListKnowledgeRequest.model_validate({"scope": SCOPE, **options})
        return [a.id for a in await lw.knowledge.list(request)]

    assert await ids() == [active.id, other.id, preference.id]
    assert await ids(limit=1) == [active.id]
    assert await ids(statuses={KnowledgeStatus.ACTIVE}) == [active.id]
    assert await ids(types={KnowledgeType.PREFERENCE}) == [preference.id]
    assert await ids(subject="node patching") == [active.id, preference.id]
    assert await ids(subject="nothing") == []


async def test_applicability_of_current_knowledge_in_a_context(lw: LearnWeave) -> None:
    artifact = await propose(lw)

    async def check(context: dict[str, ContextValue]) -> Applicability:
        request = ApplicabilityRequest(scope=SCOPE, artifact_id=artifact.id, context=context)
        return (await lw.knowledge.applicability(request)).result

    assert await check({"service": "payments-api", "replicas": 3}) is Applicability.APPLICABLE
    assert await check({"service": "payments-api", "replicas": 1}) is Applicability.NOT_APPLICABLE
    assert await check({"service": "payments-api"}) is Applicability.UNKNOWN
    with pytest.raises(NotFoundError):
        await lw.knowledge.applicability(
            ApplicabilityRequest(scope=SCOPE, artifact_id="kn_missing", context={})
        )


def condition(operator: ConditionOperator, value: object = None) -> Condition:
    return Condition.model_validate({"attribute": "x", "operator": operator, "value": value})


Op = ConditionOperator


@pytest.mark.parametrize(
    ("rule", "context", "expected"),
    [
        (condition(Op.EXISTS), {"x": None}, "satisfied"),
        (condition(Op.EXISTS), {}, "violated"),
        (condition(Op.EQ, "a"), {}, "unknown"),
        (condition(Op.EQ, "a"), {"x": "a"}, "satisfied"),
        (condition(Op.EQ, "a"), {"x": "b"}, "violated"),
        (condition(Op.NE, "a"), {"x": "b"}, "satisfied"),
        (condition(Op.NE, "a"), {"x": "a"}, "violated"),
        (condition(Op.IN, ("a", "b")), {"x": "b"}, "satisfied"),
        (condition(Op.IN, ("a", "b")), {"x": "c"}, "violated"),
        (condition(Op.NOT_IN, ("a", "b")), {"x": "c"}, "satisfied"),
        (condition(Op.NOT_IN, ("a", "b")), {"x": "a"}, "violated"),
        (condition(Op.GT, 2), {"x": 2.5}, "satisfied"),
        (condition(Op.GTE, 2), {"x": 1}, "violated"),
        (condition(Op.LT, 2.5), {"x": 2}, "satisfied"),
        (condition(Op.LTE, 2), {"x": 3}, "violated"),
        (condition(Op.GT, 2), {"x": "3"}, "unknown"),
        (condition(Op.GT, 0), {"x": True}, "unknown"),
        (condition(Op.GT, True), {"x": 2}, "unknown"),
        (condition(Op.GT, "b"), {"x": 2}, "unknown"),
    ],
)
def test_conditions_are_satisfied_violated_or_unknown(
    rule: Condition, context: dict[str, ContextValue], expected: str
) -> None:
    assessment = assess_applicability((rule,), context)

    buckets = {
        "satisfied": assessment.satisfied,
        "violated": assessment.violated,
        "unknown": assessment.unknown,
    }
    assert {name: bool(items) for name, items in buckets.items()} == {
        name: name == expected for name in buckets
    }
    assert buckets[expected] == (rule.describe(),)


def test_a_violated_condition_outweighs_unknown_ones() -> None:
    rules = (condition(Op.EQ, "a"), Condition(attribute="y", value=1))

    assert assess_applicability(rules, {"x": "b"}).result is Applicability.NOT_APPLICABLE
    assert assess_applicability(rules, {"x": "a"}).result is Applicability.UNKNOWN
    assert assess_applicability(rules, {"x": "a", "y": 1}).result is Applicability.APPLICABLE
    assert assess_applicability((), {}).result is Applicability.APPLICABLE


def test_validity_must_end_after_it_starts() -> None:
    with pytest.raises(ValueError, match="valid_until must be after valid_from"):
        TemporalValidity(recorded_at=START, valid_from=START, valid_until=START)
    assert TemporalValidity(
        recorded_at=START, valid_from=START, valid_until=START + timedelta(days=1)
    ).valid_until


async def test_usage_is_recorded_against_a_knowledge_version(lw: LearnWeave) -> None:
    active = await approve(lw, await propose(lw))

    recorded = await lw.evaluation.record_usage(
        RecordUsageRequest(
            scope=SCOPE,
            artifact_id=active.id,
            artifact_version=active.version,
            consumer="patch-bot",
            outcome=UsageOutcome.SUCCESS,
        )
    )

    usage = recorded.usage
    assert (usage.artifact_id, usage.artifact_version) == (active.id, active.version)
    assert not recorded.review_triggered


@pytest.fixture
def ledger(clock: Clock) -> KnowledgeLedger:
    config = LearnWeaveConfig()
    runtime = Runtime(
        config=config,
        store=Store(InMemoryRepository()),
        clock=clock,
        caller=ExternalCaller(config.limits),
        access_policy=AllowAllPolicy(),
        event_sink=None,
    )
    return KnowledgeLedger(runtime)


async def candidate(lw: LearnWeave) -> KnowledgeArtifact:
    return (await propose(lw)).evolve(status=KnowledgeStatus.CANDIDATE, version=1)


async def test_ledger_enforces_lifecycle_transitions(
    ledger: KnowledgeLedger, lw: LearnWeave
) -> None:
    draft = await candidate(lw)
    stored = await ledger.write(draft, None, action="knowledge.proposed", actor="tester")
    assert stored.version == 1
    assert await ledger.get(SCOPE, draft.id) == stored

    with pytest.raises(InvalidTransitionError, match="cannot move from candidate to active"):
        await ledger.write(
            stored.evolve(status=KnowledgeStatus.ACTIVE), stored, action="x", actor="tester"
        )
    rejected = await ledger.write(
        stored.evolve(status=KnowledgeStatus.REJECTED), stored, action="reject", actor="tester"
    )
    with pytest.raises(InvalidTransitionError, match="in status rejected cannot change"):
        await ledger.write(rejected, rejected, action="edit", actor="tester")


async def test_ledger_chains_continue_one_artifact(ledger: KnowledgeLedger, lw: LearnWeave) -> None:
    stored = await ledger.write(await candidate(lw), None, action="proposed", actor="a")
    other = stored.evolve(id="kn_other", status=KnowledgeStatus.ASSESSED)
    with pytest.raises(InvalidTransitionError, match="must continue the same artifact"):
        await ledger.write(other, stored, action="assessed", actor="a")
    seen: list[int] = []

    async def recorder(previous: KnowledgeArtifact | None, current: KnowledgeArtifact) -> None:
        seen.append(current.version)

    ledger.subscribe(recorder)
    assessed = Transition(stored.evolve(status=KnowledgeStatus.ASSESSED), "assessed")
    # A chain without transitions stores and announces nothing.
    results = await ledger.commit([Chain(stored, ()), Chain(stored, (assessed,))], actor="a")
    assert [[item.version for item in chain] for chain in results] == [[], [2]]
    assert seen == [2]


async def test_ledger_detects_concurrent_writers(ledger: KnowledgeLedger, lw: LearnWeave) -> None:
    stored = await ledger.write(await candidate(lw), None, action="proposed", actor="a")
    assessed = stored.evolve(status=KnowledgeStatus.ASSESSED)
    await ledger.write(assessed, stored, action="assessed", actor="a")

    with pytest.raises(ConflictError, match="changed concurrently"):
        await ledger.write(assessed, stored, action="assessed", actor="b")
    assert [a.version for a in await ledger.history(SCOPE, stored.id)] == [1, 2]


async def test_failing_change_listeners_do_not_undo_the_change(
    ledger: KnowledgeLedger, lw: LearnWeave, caplog: pytest.LogCaptureFixture
) -> None:
    seen: list[tuple[int | None, int]] = []

    async def broken(previous: KnowledgeArtifact | None, current: KnowledgeArtifact) -> None:
        raise RuntimeError("index offline")

    async def recorder(previous: KnowledgeArtifact | None, current: KnowledgeArtifact) -> None:
        seen.append((None if previous is None else previous.version, current.version))

    ledger.subscribe(broken)
    ledger.subscribe(recorder)

    with caplog.at_level(logging.WARNING, logger="learnweave"):
        stored = await ledger.write(await candidate(lw), None, action="proposed", actor="a")

    assert await ledger.require(SCOPE, stored.id) == stored
    assert seen == [(None, 1)]
    assert "knowledge change listener failed" in caplog.text
