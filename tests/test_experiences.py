"""Experience management: ingestion, corrections, observations, outcomes and deletion."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from datetime import timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, override

import pytest
from pydantic import ValidationError

from learnweave import LearnWeaveConfig
from learnweave.config import OperationLimits
from learnweave.core import SourceKind
from learnweave.core.runtime import AuditEvent
from learnweave.errors import ConflictError, InvalidRequestError, NotFoundError
from learnweave.experiences import (
    CorrectExperienceRequest,
    DeleteExperiencesRequest,
    EvaluationMethod,
    Experience,
    ExperienceInput,
    ExperienceType,
    ExternalReference,
    GetExperienceRequest,
    IngestExperiencesRequest,
    IngestStatus,
    InterpretExperienceRequest,
    ListExperiencesRequest,
    Metric,
    Observation,
    ObservationBasis,
    ObservationCategory,
    ObservationInput,
    Outcome,
    OutcomeInput,
    OutcomeStatus,
    RecordObservationRequest,
    RecordOutcomeRequest,
    VerificationStatus,
    VerifyObservationRequest,
)
from learnweave.repositories import InMemoryRepository, SQLiteRepository
from learnweave.repositories.base import Store
from tests.support import (
    GOOD_STEPS,
    OTHER_SCOPE,
    SCOPE,
    START,
    RacingRepository,
    pending_procedure,
    provenance,
    recovery,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Sequence

    from learnweave import LearnWeave
    from learnweave.experiences import ExperienceView
    from learnweave.repositories.base import Operation
    from tests.conftest import Factory
    from tests.support import Clock, ScriptedProvider

HUMAN = provenance("reviewer", SourceKind.HUMAN)


def plain(description: str = "deployed service", **changes: object) -> ExperienceInput:
    return ExperienceInput.model_validate(
        {
            "type": ExperienceType.EXECUTION,
            "description": description,
            "occurred_at": START,
            "provenance": provenance(),
            **changes,
        }
    )


async def ingest_one(lw: LearnWeave, item: ExperienceInput, scope: object = SCOPE) -> str:
    result = await lw.experiences.ingest(
        IngestExperiencesRequest.model_validate({"scope": scope, "experiences": (item,)})
    )
    (created,) = result.items
    assert created.status is IngestStatus.CREATED
    return created.experience_id


async def view(lw: LearnWeave, experience_id: str) -> ExperienceView:
    return await lw.experiences.get(GetExperienceRequest(scope=SCOPE, experience_id=experience_id))


async def audits(store: Store, subject_id: str) -> list[AuditEvent]:
    return await store.find(AuditEvent, SCOPE, field="subject", value=subject_id)


@pytest.fixture
async def stored(make: Factory) -> tuple[LearnWeave, Store]:
    repository = InMemoryRepository()
    return await make(repository=repository), Store(repository)


# --- input validation ---------------------------------------------------------------------


def test_machine_observations_cannot_start_verified() -> None:
    model = provenance("llm", SourceKind.MODEL)
    with pytest.raises(ValidationError, match="cannot start verified"):
        ObservationInput(
            category=ObservationCategory.INFERENCE,
            basis=ObservationBasis.INFERRED,
            description="probably a timeout",
            verification=VerificationStatus.VERIFIED,
        )
    with pytest.raises(ValidationError, match="cannot start verified"):
        ObservationInput(
            category=ObservationCategory.FACTUAL,
            description="latency was high",
            verification=VerificationStatus.VERIFIED,
            provenance=model,
        )
    assert (
        ObservationInput(
            category=ObservationCategory.FACTUAL, description="seen", provenance=model
        ).verification
        is VerificationStatus.UNVERIFIED
    )
    assert (
        ObservationInput(
            category=ObservationCategory.FACTUAL,
            description="seen",
            verification=VerificationStatus.VERIFIED,
            provenance=HUMAN,
        ).provenance
        == HUMAN
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"categories": frozenset({"Not-Lower"})},
        {"description": ""},
        {"occurred_at": START.replace(tzinfo=None)},
        {"external_id": "bad id"},
        {"steps": ("  ",)},
        {"metadata": {"secret": "x"}},
        {
            "outcome": {
                "status": "success",
                "evaluator": "e",
                "metrics": [{"name": "x", "value": float("nan")}],
            }
        },
    ],
)
def test_experience_input_is_validated(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        plain(**changes)


def test_request_validation() -> None:
    with pytest.raises(ValidationError, match="a model cannot change verification status"):
        VerifyObservationRequest(
            scope=SCOPE,
            observation_id="obs_1",
            verification=VerificationStatus.VERIFIED,
            verifier=provenance("llm", SourceKind.MODEL),
            reason="looks right",
        )
    with pytest.raises(ValidationError, match="requires a reason"):
        RecordOutcomeRequest(
            scope=SCOPE,
            experience_id="exp_1",
            outcome=OutcomeInput(status=OutcomeStatus.SUCCESS, evaluator="e"),
            supersedes="out_1",
        )
    with pytest.raises(ValidationError):
        IngestExperiencesRequest(scope=SCOPE, experiences=())
    with pytest.raises(ValidationError):
        DeleteExperiencesRequest(
            scope=SCOPE, experience_ids=frozenset(), reason="data_subject_request"
        )


# --- ingestion ----------------------------------------------------------------------------


async def test_ingest_is_idempotent_and_detects_conflicts(lw: LearnWeave) -> None:
    first = await lw.experiences.ingest(
        IngestExperiencesRequest(scope=SCOPE, experiences=(recovery(1), plain(), plain()))
    )
    assert [item.status for item in first.items] == [
        IngestStatus.CREATED,
        IngestStatus.CREATED,
        IngestStatus.DUPLICATE,
    ]
    assert first.items[1].experience_id == first.items[2].experience_id
    assert first.created == 2

    conflicting = recovery(1).evolve(description="A different story under the same run id")
    again = await lw.experiences.ingest(
        IngestExperiencesRequest(scope=SCOPE, experiences=(recovery(1), conflicting, plain()))
    )
    assert [(i.position, i.status) for i in again.items] == [
        (0, IngestStatus.DUPLICATE),
        (1, IngestStatus.CONFLICT),
        (2, IngestStatus.DUPLICATE),
    ]
    assert {i.experience_id for i in again.items} == {i.experience_id for i in first.items}
    assert again.created == 0
    stored = await view(lw, first.items[0].experience_id)
    assert stored.experience.description == recovery(1).description


@pytest.mark.parametrize("identical", [True, False])
async def test_concurrent_sqlite_ingestion_classifies_collision_and_keeps_unrelated_items(
    make: Factory, tmp_path: Path, identical: bool
) -> None:
    barrier = asyncio.Barrier(2)

    class CoordinatedRepository(SQLiteRepository):
        first_batch = True

        @override
        async def commit(self, operations: Sequence[Operation]) -> None:
            if self.first_batch and any(op.kind == Experience.KIND for op in operations):
                self.first_batch = False
                await barrier.wait()
            await super().commit(operations)

    path = tmp_path / "concurrent-ingest.db"
    first = await make(repository=CoordinatedRepository(path), clock=lambda: START)
    second = await make(
        repository=CoordinatedRepository(path), clock=lambda: START + timedelta(seconds=1)
    )
    shared = recovery(1)
    different = shared if identical else shared.evolve(description="different report")

    left, right = await asyncio.gather(
        first.experiences.ingest(
            IngestExperiencesRequest(scope=SCOPE, experiences=(shared, recovery(2)))
        ),
        second.experiences.ingest(
            IngestExperiencesRequest(scope=SCOPE, experiences=(different, recovery(3)))
        ),
    )

    other = IngestStatus.DUPLICATE if identical else IngestStatus.CONFLICT
    assert {left.items[0].status, right.items[0].status} == {IngestStatus.CREATED, other}
    assert left.items[0].experience_id == right.items[0].experience_id
    assert left.items[1].status is right.items[1].status is IngestStatus.CREATED
    results = await first.experiences.list(ListExperiencesRequest(scope=SCOPE))
    assert len(results) == 3
    assert all(item.outcome is not None for item in results)


async def test_an_ingest_conflict_without_a_concurrent_winner_is_raised(make: Factory) -> None:
    class Refusing(InMemoryRepository):
        @override
        async def commit(self, operations: Sequence[Operation]) -> None:
            if any(op.kind == Experience.KIND for op in operations):
                raise ConflictError("a related record changed")
            await super().commit(operations)

    lw = await make(repository=Refusing())

    with pytest.raises(ConflictError, match="related record"):
        await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=(plain(),)))


_INGEST_IN_PROCESS = """
import asyncio, sys
from pathlib import Path
from learnweave import Components, LearnWeave
from learnweave.experiences import IngestExperiencesRequest
from learnweave.repositories import SQLiteRepository
from tests.support import SCOPE
from tests.test_experiences import plain

async def main():
    lw = LearnWeave(components=Components(repository=SQLiteRepository(Path(sys.argv[1]))))
    await lw.start()
    item = plain(categories=frozenset({"feedback", "preference"}))
    result = await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=(item,)))
    await lw.close()
    print(result.items[0].status.value)

asyncio.run(main())
"""


def test_ingest_is_idempotent_across_processes_with_different_hash_seeds(
    tmp_path: Path,
) -> None:
    # Seeds 0 and 1 iterate {"feedback", "preference"} in opposite orders.
    database = tmp_path / "seeded.db"
    statuses = [
        subprocess.run(  # noqa: S603 - runs this interpreter on a fixed script
            [sys.executable, "-c", _INGEST_IN_PROCESS, str(database)],
            cwd=Path(__file__).parent.parent,
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        for seed in ("0", "1")
    ]
    assert statuses == [IngestStatus.CREATED.value, IngestStatus.DUPLICATE.value]


async def test_conflict_within_one_batch_keeps_the_first(lw: LearnWeave) -> None:
    conflicting = recovery(1).evolve(steps=("something else",))
    result = await lw.experiences.ingest(
        IngestExperiencesRequest(scope=SCOPE, experiences=(recovery(1), conflicting))
    )
    assert [i.status for i in result.items] == [IngestStatus.CREATED, IngestStatus.CONFLICT]
    assert (await view(lw, result.items[0].experience_id)).experience.steps == recovery(1).steps


async def test_ingest_enforces_batch_limit(make: Factory) -> None:
    lw = await make(LearnWeaveConfig(limits=OperationLimits(max_batch_size=1)))
    with pytest.raises(InvalidRequestError, match="max_batch_size"):
        await lw.experiences.ingest(
            IngestExperiencesRequest(scope=SCOPE, experiences=(recovery(1), recovery(2)))
        )
    assert await lw.experiences.list(ListExperiencesRequest(scope=SCOPE)) == ()


async def test_ingest_records_observations_and_outcome(lw: LearnWeave, clock: Clock) -> None:
    sensor = provenance("probe-7", SourceKind.SENSOR)
    item = plain(
        categories=frozenset({"performance"}),
        payload={"region": "eu", "attempts": [1, 2]},
        context={"service": "payments-api", "error_code": 503},
        actor_ref="agent-1",
        execution_ref="trace-9",
        metadata={"ticket": "OPS-1", "note": None},
        observations=(
            ObservationInput(category=ObservationCategory.ERROR, description="503 returned"),
            ObservationInput(
                category=ObservationCategory.MEASUREMENT,
                description="latency",
                values={"ms": 812},
                provenance=sensor,
            ),
        ),
        outcome=OutcomeInput(
            status=OutcomeStatus.PARTIAL,
            evaluator="http-monitor",
            method=EvaluationMethod.METRIC_BASED,
            metrics=(Metric(name="latency", value=812.0, unit="ms"),),
            summary="slow but served",
        ),
    )
    experience_id = await ingest_one(lw, item)
    current = await view(lw, experience_id)
    experience = current.experience
    assert experience.recorded_at == clock()
    assert experience.observation_refs == (f"{experience_id}:obs:0", f"{experience_id}:obs:1")
    assert experience.outcome_ref == f"{experience_id}:out:0"
    assert [o.provenance for o in current.observations] == [item.provenance, sensor]
    assert all(o.experience_id == experience_id for o in current.observations)
    assert current.outcome is not None
    assert current.outcome.status is OutcomeStatus.PARTIAL
    assert current.outcome.provenance == item.provenance
    assert current.is_current
    with pytest.raises(ValidationError):
        experience.description = "rewritten"  # type: ignore[misc]


async def test_scopes_are_isolated(lw: LearnWeave) -> None:
    mine = await ingest_one(lw, recovery(1))
    theirs = await ingest_one(lw, recovery(1), OTHER_SCOPE)
    assert mine != theirs
    with pytest.raises(NotFoundError):
        await lw.experiences.get(GetExperienceRequest(scope=OTHER_SCOPE, experience_id=mine))
    listed = await lw.experiences.list(ListExperiencesRequest(scope=OTHER_SCOPE))
    assert [v.experience.id for v in listed] == [theirs]


# --- corrections --------------------------------------------------------------------------


async def test_corrections_preserve_the_original(
    stored: tuple[LearnWeave, Store], clock: Clock
) -> None:
    lw, store = stored
    original_id = await ingest_one(lw, recovery(1))
    clock.advance(hours=1)
    replacement = recovery(1).evolve(steps=("wait for 5 seconds", "retry"))
    corrected = await lw.experiences.correct(
        CorrectExperienceRequest(
            scope=SCOPE, experience_id=original_id, replacement=replacement, reason="wrong wait"
        )
    )
    assert corrected.experience.corrects == original_id
    assert corrected.experience.correction_reason == "wrong wait"
    assert corrected.experience.steps == ("wait for 5 seconds", "retry")
    assert corrected.outcome is not None
    assert corrected.is_current

    original = await view(lw, original_id)
    assert original.experience == (await view(lw, original_id)).experience
    assert original.experience.steps == recovery(1).steps
    assert original.corrected_by == corrected.experience.id
    assert not original.is_current

    listed = await lw.experiences.list(ListExperiencesRequest(scope=SCOPE))
    assert [v.experience.id for v in listed] == [corrected.experience.id]
    everything = await lw.experiences.list(
        ListExperiencesRequest(scope=SCOPE, include_corrected=True)
    )
    assert {v.experience.id for v in everything} == {original_id, corrected.experience.id}

    (audit,) = await audits(store, original_id)
    assert (audit.action, audit.actor, audit.reason) == (
        "experience.corrected",
        "agent-1",
        "wrong wait",
    )
    assert audit.details == {"correction_id": corrected.experience.id}

    with pytest.raises(InvalidRequestError, match="already corrected"):
        await lw.experiences.correct(
            CorrectExperienceRequest(
                scope=SCOPE, experience_id=original_id, replacement=replacement, reason="again"
            )
        )
    newer = await lw.experiences.correct(
        CorrectExperienceRequest(
            scope=SCOPE,
            experience_id=corrected.experience.id,
            replacement=replacement.evolve(steps=("retry",)),
            reason="simplified",
            principal="sre-lead",
        )
    )
    (audit,) = await audits(store, corrected.experience.id)
    assert audit.actor == "sre-lead"
    assert newer.experience.corrects == corrected.experience.id


async def test_correcting_a_missing_experience_fails(lw: LearnWeave) -> None:
    with pytest.raises(NotFoundError):
        await lw.experiences.correct(
            CorrectExperienceRequest(
                scope=SCOPE, experience_id="exp_missing", replacement=plain(), reason="typo"
            )
        )


@pytest.mark.parametrize(
    ("item", "problem"),
    [
        (
            {
                "observations": (
                    ObservationInput(
                        category=ObservationCategory.ERROR,
                        description="the request timed out",
                        verification=VerificationStatus.VERIFIED,
                    ),
                )
            },
            "agent_generated observations cannot start verified",
        ),
        (
            {
                "outcome": OutcomeInput(
                    status=OutcomeStatus.SUCCESS, evaluator="x", method=EvaluationMethod.HUMAN
                )
            },
            "a human evaluation cannot have agent_generated provenance",
        ),
    ],
    ids=["verified-observation", "human-evaluation"],
)
def test_inherited_provenance_is_checked_like_explicit_provenance(
    item: dict[str, Any], problem: str
) -> None:
    with pytest.raises(ValidationError, match=problem):
        plain(**item)


@pytest.fixture
async def contested(make: Factory) -> tuple[LearnWeave, RacingRepository]:
    repository = RacingRepository()
    return await make(repository=repository), repository


@pytest.mark.parametrize("same", [True, False], ids=["identical", "different"])
async def test_a_correction_racing_another_keeps_one_branch(
    contested: tuple[LearnWeave, RacingRepository], clock: Clock, same: bool
) -> None:
    lw, repository = contested
    original_id = await ingest_one(lw, recovery(1))
    request = CorrectExperienceRequest(
        scope=SCOPE,
        experience_id=original_id,
        replacement=recovery(1).evolve(steps=("retry",)),
        reason="wrong wait",
    )
    won: list[ExperienceView] = []

    async def competitor() -> None:
        clock.advance(minutes=1)
        reason = request.reason if same else "a different fix"
        won.append(await lw.experiences.correct(request.evolve(reason=reason)))

    repository.race = (Experience.KIND, competitor)
    if same:
        assert await lw.experiences.correct(request) == won[0]
    else:
        with pytest.raises(InvalidRequestError, match="already corrected"):
            await lw.experiences.correct(request)
    original = await view(lw, original_id)
    assert original.corrected_by == won[0].experience.id


@pytest.mark.parametrize("same", [True, False], ids=["identical", "different"])
async def test_a_verification_racing_another_keeps_one_decision(
    contested: tuple[LearnWeave, RacingRepository], clock: Clock, same: bool
) -> None:
    lw, repository = contested
    experience_id = await ingest_one(lw, plain())
    inferred = await lw.experiences.record_observation(
        RecordObservationRequest(
            scope=SCOPE,
            experience_id=experience_id,
            observation=ObservationInput(
                category=ObservationCategory.INFERENCE,
                basis=ObservationBasis.INFERRED,
                description="the cache was cold",
            ),
        )
    )
    request = VerifyObservationRequest(
        scope=SCOPE,
        observation_id=inferred.id,
        verification=VerificationStatus.VERIFIED,
        verifier=HUMAN,
        principal="reviewer",
        reason="confirmed in cache metrics",
    )
    won: list[Observation] = []

    async def competitor() -> None:
        clock.advance(minutes=1)
        decision = request if same else request.evolve(verification=VerificationStatus.DISPUTED)
        won.append(await lw.experiences.verify_observation(decision))

    repository.race = (Observation.KIND, competitor)
    if same:
        assert await lw.experiences.verify_observation(request) == won[0]
        # Repeating the decision later returns it too.
        assert await lw.experiences.verify_observation(request) == won[0]
    else:
        with pytest.raises(InvalidRequestError, match="already superseded"):
            await lw.experiences.verify_observation(request)
    assert [o.id for o in (await view(lw, experience_id)).observations] == [won[0].id]


# --- observations -------------------------------------------------------------------------


async def test_observation_source_time_survives_reload_and_verification(
    make: Factory, tmp_path: Path, clock: Clock
) -> None:
    path = tmp_path / "observations.db"
    lw = await make(repository=SQLiteRepository(path))
    observed_at = START.astimezone(timezone(timedelta(hours=-5))) + timedelta(minutes=10)
    item = plain(
        observations=(
            ObservationInput(
                category=ObservationCategory.MEASUREMENT,
                description="deploy latency",
                observed_at=observed_at,
            ),
            ObservationInput(category=ObservationCategory.FACTUAL, description="time unknown"),
        )
    )
    experience_id = await ingest_one(lw, item)
    initial_recorded_at = clock()
    await lw.close()

    restarted = await make(repository=SQLiteRepository(path))
    original = await view(restarted, experience_id)
    measured, unknown = original.observations
    assert original.experience.occurred_at == START
    assert measured.observed_at == observed_at
    assert measured.recorded_at == initial_recorded_at
    assert unknown.observed_at is None
    clock.advance(hours=1)
    verified = await restarted.experiences.verify_observation(
        VerifyObservationRequest(
            scope=SCOPE,
            observation_id=measured.id,
            verification=VerificationStatus.VERIFIED,
            verifier=HUMAN,
            principal="reviewer",
            reason="confirmed in deployment metrics",
        )
    )
    assert verified.observed_at == observed_at
    assert verified.recorded_at == clock()
    assert original.experience.recorded_at == initial_recorded_at


async def test_observation_producer_cannot_verify_its_own_observation(lw: LearnWeave) -> None:
    experience_id = await ingest_one(
        lw,
        plain(
            observations=(
                ObservationInput(
                    category=ObservationCategory.MEASUREMENT,
                    description="initial probe reading",
                    provenance=HUMAN,
                ),
            )
        ),
    )
    (observation,) = (await view(lw, experience_id)).observations

    with pytest.raises(InvalidRequestError, match="independent source"):
        await lw.experiences.verify_observation(
            VerifyObservationRequest(
                scope=SCOPE,
                observation_id=observation.id,
                verification=VerificationStatus.VERIFIED,
                verifier=HUMAN,
                principal="reviewer",
                reason="checked",
            )
        )

    assert (await view(lw, experience_id)).observations == (observation,)


async def test_observations_are_verified_by_supersession(
    stored: tuple[LearnWeave, Store], clock: Clock
) -> None:
    lw, store = stored
    experience_id = await ingest_one(lw, plain())
    inferred = await lw.experiences.record_observation(
        RecordObservationRequest(
            scope=SCOPE,
            experience_id=experience_id,
            observation=ObservationInput(
                category=ObservationCategory.INFERENCE,
                basis=ObservationBasis.INFERRED,
                description="the cache was cold",
            ),
        )
    )
    assert inferred.provenance == plain().provenance
    assert inferred.verification is VerificationStatus.UNVERIFIED

    clock.advance(minutes=5)
    verified = await lw.experiences.verify_observation(
        VerifyObservationRequest(
            scope=SCOPE,
            observation_id=inferred.id,
            verification=VerificationStatus.VERIFIED,
            verifier=HUMAN,
            principal="reviewer",
            reason="confirmed in cache metrics",
        )
    )
    assert verified.id != inferred.id
    assert (verified.supersedes, verified.basis) == (inferred.id, ObservationBasis.DERIVED)
    assert (verified.recorded_at, verified.reason) == (clock(), "confirmed in cache metrics")
    assert [o.id for o in (await view(lw, experience_id)).observations] == [verified.id]
    assert await store.get(Observation, SCOPE, inferred.id) == inferred
    (audit,) = await audits(store, inferred.id)
    assert (audit.action, audit.actor) == ("observation.verified", "reviewer")
    assert audit.details == {
        "replacement_id": verified.id,
        "verifier": "reviewer",
        "verifier_kind": "human",
    }

    with pytest.raises(InvalidRequestError, match="already superseded"):
        await lw.experiences.verify_observation(
            VerifyObservationRequest(
                scope=SCOPE,
                observation_id=inferred.id,
                verification=VerificationStatus.DISPUTED,
                verifier=HUMAN,
                principal="reviewer",
                reason="second thoughts",
            )
        )
    disputed = await lw.experiences.verify_observation(
        VerifyObservationRequest(
            scope=SCOPE,
            observation_id=verified.id,
            verification=VerificationStatus.DISPUTED,
            verifier=HUMAN,
            principal="reviewer",
            reason="metrics were wrong",
        )
    )
    assert (disputed.basis, disputed.verification) == (
        ObservationBasis.DERIVED,
        VerificationStatus.DISPUTED,
    )


async def test_inferred_observation_rejection_keeps_basis(lw: LearnWeave) -> None:
    experience_id = await ingest_one(
        lw,
        plain(
            observations=(
                ObservationInput(
                    category=ObservationCategory.INFERENCE,
                    basis=ObservationBasis.INFERRED,
                    description="guess",
                ),
            )
        ),
    )
    rejected = await lw.experiences.verify_observation(
        VerifyObservationRequest(
            scope=SCOPE,
            observation_id=f"{experience_id}:obs:0",
            verification=VerificationStatus.REJECTED,
            verifier=HUMAN,
            principal="reviewer",
            reason="not true",
        )
    )
    assert rejected.basis is ObservationBasis.INFERRED


async def test_observations_require_existing_records(lw: LearnWeave) -> None:
    with pytest.raises(NotFoundError, match="experience not found"):
        await lw.experiences.record_observation(
            RecordObservationRequest(
                scope=SCOPE,
                experience_id="exp_missing",
                observation=ObservationInput(category=ObservationCategory.FACTUAL, description="x"),
            )
        )
    with pytest.raises(NotFoundError, match="observation not found"):
        await lw.experiences.verify_observation(
            VerifyObservationRequest(
                scope=SCOPE,
                observation_id="obs_missing",
                verification=VerificationStatus.VERIFIED,
                verifier=HUMAN,
                principal="reviewer",
                reason="checked",
            )
        )


# --- outcomes -----------------------------------------------------------------------------


async def test_outcomes_have_one_canonical_version(
    stored: tuple[LearnWeave, Store], clock: Clock
) -> None:
    lw, store = stored
    experience_id = await ingest_one(lw, plain())
    success = OutcomeInput(status=OutcomeStatus.SUCCESS, evaluator="ci")
    with pytest.raises(InvalidRequestError, match="no outcome to supersede"):
        await lw.experiences.record_outcome(
            RecordOutcomeRequest(
                scope=SCOPE,
                experience_id=experience_id,
                outcome=success,
                supersedes="out_ghost",
                reason="fix",
            )
        )
    first = await lw.experiences.record_outcome(
        RecordOutcomeRequest(scope=SCOPE, experience_id=experience_id, outcome=success)
    )
    assert first.provenance == plain().provenance
    assert await audits(store, first.id) == []

    failure = OutcomeInput(status=OutcomeStatus.FAILURE, evaluator="qa-team")
    with pytest.raises(InvalidRequestError, match="must supersede the canonical outcome"):
        await lw.experiences.record_outcome(
            RecordOutcomeRequest(scope=SCOPE, experience_id=experience_id, outcome=failure)
        )
    clock.advance(minutes=1)
    second = await lw.experiences.record_outcome(
        RecordOutcomeRequest(
            scope=SCOPE,
            experience_id=experience_id,
            outcome=failure,
            supersedes=first.id,
            reason="the deploy was rolled back",
        )
    )
    assert (second.supersedes, second.reason) == (first.id, "the deploy was rolled back")
    canonical = (await view(lw, experience_id)).outcome
    assert canonical == second
    assert await store.get(Outcome, SCOPE, first.id) == first
    (audit,) = await audits(store, first.id)
    assert (audit.action, audit.actor) == ("outcome.corrected", "qa-team")

    third = await lw.experiences.record_outcome(
        RecordOutcomeRequest(
            scope=SCOPE,
            experience_id=experience_id,
            outcome=success,
            supersedes=second.id,
            reason="rollback was unrelated",
            principal="sre-lead",
        )
    )
    (audit,) = await audits(store, second.id)
    assert audit.actor == "sre-lead"
    assert (await view(lw, experience_id)).outcome == third
    with pytest.raises(InvalidRequestError):
        await lw.experiences.record_outcome(
            RecordOutcomeRequest(
                scope=SCOPE,
                experience_id=experience_id,
                outcome=success,
                supersedes=first.id,
                reason="stale",
            )
        )


async def test_an_outcome_racing_another_keeps_the_first(
    contested: tuple[LearnWeave, RacingRepository],
) -> None:
    lw, repository = contested
    experience_id = await ingest_one(lw, plain())
    request = RecordOutcomeRequest(
        scope=SCOPE,
        experience_id=experience_id,
        outcome=OutcomeInput(status=OutcomeStatus.SUCCESS, evaluator="ci"),
    )
    won: list[Outcome] = []

    async def competitor() -> None:
        failure = OutcomeInput(status=OutcomeStatus.FAILURE, evaluator="qa-team")
        won.append(await lw.experiences.record_outcome(request.evolve(outcome=failure)))

    repository.race = (Outcome.KIND, competitor)
    with pytest.raises(InvalidRequestError, match="concurrent request already recorded"):
        await lw.experiences.record_outcome(request)
    assert (await view(lw, experience_id)).outcome == won[0]


async def test_outcome_requires_existing_experience(lw: LearnWeave) -> None:
    with pytest.raises(NotFoundError):
        await lw.experiences.record_outcome(
            RecordOutcomeRequest(
                scope=SCOPE,
                experience_id="exp_missing",
                outcome=OutcomeInput(status=OutcomeStatus.SUCCESS, evaluator="ci"),
            )
        )


# --- listing and loading ------------------------------------------------------------------


async def test_list_filters_and_orders_newest_first(lw: LearnWeave) -> None:
    items = (
        recovery(1),
        recovery(2),
        recovery(3),
        plain(
            "feedback given",
            type=ExperienceType.FEEDBACK,
            occurred_at=START + timedelta(hours=10),
            observations=(
                ObservationInput(category=ObservationCategory.FEEDBACK, description="ok"),
            ),
        ),
    )
    result = await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=items))
    ids = [item.experience_id for item in result.items]

    async def listed(**filters: object) -> list[str]:
        request = ListExperiencesRequest.model_validate({"scope": SCOPE, **filters})
        return [v.experience.id for v in await lw.experiences.list(request)]

    assert await listed() == [ids[3], ids[2], ids[1], ids[0]]
    (feedback,) = await lw.experiences.list(
        ListExperiencesRequest(scope=SCOPE, types=frozenset({ExperienceType.FEEDBACK}))
    )
    assert [o.description for o in feedback.observations] == ["ok"]
    assert feedback.outcome is None
    assert await listed(types={ExperienceType.RECOVERY}) == [ids[2], ids[1], ids[0]]
    assert await listed(category="recovery", limit=2) == [ids[2], ids[1]]
    assert await listed(category="absent") == []
    assert await listed(since=START + timedelta(hours=2)) == [ids[3], ids[2], ids[1]]
    assert await listed(until=START + timedelta(hours=2)) == [ids[0]]
    assert await listed(
        since=START + timedelta(hours=2), until=START + timedelta(hours=3), types={"recovery"}
    ) == [ids[1]]


async def test_load_returns_oldest_first_within_window_and_run_limit(make: Factory) -> None:
    lw = await make(LearnWeaveConfig(limits=OperationLimits(max_records_per_run=2)))
    result = await lw.experiences.ingest(
        IngestExperiencesRequest(scope=SCOPE, experiences=tuple(recovery(i) for i in range(4)))
    )
    ids = [item.experience_id for item in result.items]
    population = await lw.experiences._experiences.load(SCOPE)
    assert [v.experience.id for v in population.views] == ids[2:]
    assert not population.complete
    window = await lw.experiences._experiences.load(
        SCOPE, since=START + timedelta(hours=1), until=START + timedelta(hours=2)
    )
    assert [v.experience.id for v in window.views] == [ids[1]]
    assert window.complete
    assert all(v.outcome is not None for v in population.views)
    empty = await lw.experiences._experiences.load(OTHER_SCOPE)
    assert empty.views == []
    assert empty.complete


class CountingRepository(InMemoryRepository):
    """Counts the records each read returns, per kind."""

    def __init__(self) -> None:
        super().__init__()
        self.read: dict[str, int] = {}

    def _count(self, kind: str, found: list[Any]) -> list[Any]:
        self.read[kind] = self.read.get(kind, 0) + len(found)
        return found

    async def find(self, kind: str, *args: Any, **kwargs: Any) -> Any:
        return self._count(kind, await super().find(kind, *args, **kwargs))

    async def find_any(self, kind: str, *args: Any, **kwargs: Any) -> Any:
        return self._count(kind, await super().find_any(kind, *args, **kwargs))

    async def page(self, kind: str, *args: Any, **kwargs: Any) -> Any:
        return self._count(kind, await super().page(kind, *args, **kwargs))


async def load_ids(lw: LearnWeave, **options: Any) -> list[str]:
    population = await lw.experiences._experiences.load(SCOPE, **options)
    return [view.experience.id for view in population.views]


async def test_load_reads_only_the_newest_records_of_a_long_history(make: Factory) -> None:
    repository = CountingRepository()
    lw = await make(
        LearnWeaveConfig(limits=OperationLimits(max_records_per_run=3)), repository=repository
    )
    result = await lw.experiences.ingest(
        IngestExperiencesRequest(scope=SCOPE, experiences=tuple(recovery(i) for i in range(60)))
    )
    ids = [item.experience_id for item in result.items]
    repository.read.clear()
    assert await load_ids(lw) == ids[-3:]
    # One page of experiences and only their outcomes: nothing else of the history is read.
    # The page holds one experience beyond the limit, which proves the result is incomplete.
    assert repository.read == {"experience": 4, "observation": 0, "outcome": 4}


async def test_load_skips_corrected_experiences_across_pages(make: Factory) -> None:
    lw = await make(LearnWeaveConfig(limits=OperationLimits(max_records_per_run=2)))
    result = await lw.experiences.ingest(
        IngestExperiencesRequest(scope=SCOPE, experiences=tuple(recovery(i) for i in range(4)))
    )
    ids = [item.experience_id for item in result.items]
    corrections = []
    for index in (2, 3):
        corrected = await lw.experiences.correct(
            CorrectExperienceRequest(
                scope=SCOPE,
                experience_id=ids[index],
                replacement=recovery(index).evolve(steps=("wait for 5 seconds", "retry")),
                reason="wrong wait",
            )
        )
        corrections.append(corrected.experience.id)
    assert await load_ids(lw) == corrections
    assert await load_ids(lw, include_corrected=True) == sorted([ids[3], corrections[1]])


async def test_load_orders_by_instant_then_id_whatever_the_time_zone(make: Factory) -> None:
    lw = await make()
    india, pacific = timezone(timedelta(hours=5, minutes=30)), timezone(timedelta(hours=-8))
    moments = [
        (START + timedelta(hours=1)).astimezone(india),
        (START + timedelta(minutes=30)).astimezone(pacific),
        START + timedelta(minutes=30, microseconds=1),
        START + timedelta(hours=2),
        START + timedelta(hours=2),
    ]
    result = await lw.experiences.ingest(
        IngestExperiencesRequest(
            scope=SCOPE,
            experiences=tuple(recovery(i, at=moment) for i, moment in enumerate(moments)),
        )
    )
    ids = [item.experience_id for item in result.items]
    assert await load_ids(lw) == [ids[1], ids[2], ids[0], *sorted(ids[3:])]
    assert await load_ids(lw, since=START + timedelta(minutes=30, microseconds=1)) == [
        ids[2],
        ids[0],
        *sorted(ids[3:]),
    ]
    assert await load_ids(lw, until=START + timedelta(hours=1)) == [ids[1], ids[2]]


# --- interpretation -----------------------------------------------------------------------


async def test_interpret_without_model_is_deterministic(lw: LearnWeave) -> None:
    result = await lw.experiences.interpret(
        InterpretExperienceRequest(
            scope=SCOPE,
            text="Deploy failed; used password=hunter2 to log in",
            provenance=HUMAN,
            occurred_at=START,
        )
    )
    assert not result.model_assisted
    assert result.fallback_reason == "no model provider is configured"
    assert "hunter2" not in result.draft.description
    assert result.draft.provenance == HUMAN
    assert await lw.experiences.list(ListExperiencesRequest(scope=SCOPE)) == ()


async def test_interpret_delegates_to_the_model_assistant(
    assisted: LearnWeave, provider: ScriptedProvider
) -> None:
    result = await assisted.experiences.interpret(
        InterpretExperienceRequest(
            scope=SCOPE, text="The deploy failed twice", provenance=HUMAN, occurred_at=START
        )
    )
    assert [request.task for request in provider.requests] == ["interpret_experience"]
    assert not result.model_assisted
    assert result.fallback_reason is not None
    assert result.draft.type is ExperienceType.OBSERVATION


# --- deletion -----------------------------------------------------------------------------


async def test_delete_removes_dependents_and_reports_missing(
    stored: tuple[LearnWeave, Store],
) -> None:
    lw, store = stored
    keep = await ingest_one(lw, plain("kept"))
    doomed = await ingest_one(
        lw,
        plain(
            "doomed",
            observations=(ObservationInput(category=ObservationCategory.FACTUAL, description="x"),),
            outcome=OutcomeInput(status=OutcomeStatus.SUCCESS, evaluator="ci"),
        ),
    )
    await lw.experiences.record_observation(
        RecordObservationRequest(
            scope=SCOPE,
            experience_id=doomed,
            observation=ObservationInput(category=ObservationCategory.FACTUAL, description="y"),
        )
    )
    impact = await lw.experiences.delete(
        DeleteExperiencesRequest(
            scope=SCOPE,
            experience_ids=frozenset({doomed, "exp_missing"}),
            reason="data_subject_request",
        )
    )
    assert (impact.deleted, impact.not_found) == ((doomed,), ("exp_missing",))
    assert (impact.affected_patterns, impact.affected_artifacts) == ((), ())
    with pytest.raises(NotFoundError):
        await view(lw, doomed)
    assert await store.find(Observation, SCOPE) == []
    assert await store.find(Outcome, SCOPE) == []
    assert (await view(lw, keep)).experience.description == "kept"
    (audit,) = await audits(store, doomed)
    assert (audit.action, audit.actor, audit.reason) == (
        "experience.deleted",
        "learnweave",
        "data_subject_request",
    )
    assert "doomed" not in str(audit.model_dump())

    nothing = await lw.experiences.delete(
        DeleteExperiencesRequest(
            scope=SCOPE, experience_ids=frozenset({doomed}), reason="other", principal="dpo"
        )
    )
    assert (nothing.deleted, nothing.not_found, nothing.already_deleted) == ((), (), (doomed,))
    assert len(await audits(store, doomed)) == 1


async def test_delete_by_external_reference_matches_deletion_by_identifier(
    stored: tuple[LearnWeave, Store],
) -> None:
    lw, store = stored
    source = provenance().source_id
    doomed = await ingest_one(lw, plain("doomed", external_id="ticket-7"))
    also = await ingest_one(lw, plain("also doomed", external_id="ticket-8"))
    keep = await ingest_one(lw, plain("kept", external_id="ticket-9"))
    theirs = await ingest_one(lw, plain("theirs", external_id="ticket-7"), OTHER_SCOPE)

    impact = await lw.experiences.delete(
        DeleteExperiencesRequest(
            scope=SCOPE,
            experience_ids=frozenset({also}),
            external_refs=frozenset(
                {
                    ExternalReference(source_id=source, external_id="ticket-7"),
                    ExternalReference(source_id=source, external_id="ticket-8"),
                    ExternalReference(source_id="another-producer", external_id="ticket-9"),
                }
            ),
            reason="data_subject_request",
        )
    )

    assert impact.deleted == tuple(sorted({doomed, also}))
    assert len(impact.not_found) == 1
    assert (await view(lw, keep)).experience.description == "kept"
    other = await lw.experiences.get(GetExperienceRequest(scope=OTHER_SCOPE, experience_id=theirs))
    assert other.experience.description == "theirs"
    again = await lw.experiences.delete(
        DeleteExperiencesRequest(
            scope=SCOPE,
            external_refs=frozenset({ExternalReference(source_id=source, external_id="ticket-7")}),
            reason="data_subject_request",
        )
    )
    assert (again.deleted, again.already_deleted) == ((), (doomed,))
    assert len(await audits(store, doomed)) == 1


@pytest.mark.parametrize("count", [0, 10_001])
def test_delete_request_names_between_one_and_ten_thousand_experiences(count: int) -> None:
    ids = frozenset(f"exp_{index}" for index in range(min(count, 5_000)))
    refs = frozenset(
        ExternalReference(source_id="s", external_id=f"e{index}")
        for index in range(count - len(ids))
    )
    with pytest.raises(ValidationError, match="between 1 and 10000"):
        DeleteExperiencesRequest(
            scope=SCOPE, experience_ids=ids, external_refs=refs, reason="other"
        )


async def test_delete_flags_derived_knowledge(stored: tuple[LearnWeave, Store]) -> None:
    lw, store = stored
    artifact = await pending_procedure(lw)
    views = await lw.experiences.list(ListExperiencesRequest(scope=SCOPE))
    targets = frozenset(v.experience.id for v in views if v.experience.steps == GOOD_STEPS)
    impact = await lw.experiences.delete(
        DeleteExperiencesRequest(
            scope=SCOPE, experience_ids=targets, reason="retention_expired", principal="dpo"
        )
    )
    assert set(impact.deleted) == targets
    assert impact.affected_patterns
    assert artifact.id in impact.affected_artifacts
    actors = {audit.actor for target in targets for audit in await audits(store, target)}
    assert actors == {"dpo"}


@pytest.fixture(params=["memory", "sqlite"])
async def racing(request: pytest.FixtureRequest, make: Factory, tmp_path: Path) -> LearnWeave:
    if request.param == "memory":
        return await make()
    return await make(repository=SQLiteRepository(tmp_path / "race.db"))


async def race(*calls: Awaitable[Any]) -> tuple[list[Any], list[BaseException]]:
    results = await asyncio.gather(*calls, return_exceptions=True)
    won = [r for r in results if not isinstance(r, BaseException)]
    lost = [r for r in results if isinstance(r, BaseException)]
    return won, lost


async def test_concurrent_corrections_create_exactly_one_successor(racing: LearnWeave) -> None:
    original_id = await ingest_one(racing, recovery(1))

    def correct(reason: str) -> Awaitable[Any]:
        return racing.experiences.correct(
            CorrectExperienceRequest(
                scope=SCOPE,
                experience_id=original_id,
                replacement=recovery(1, steps=("wait for 5 seconds", "retry")),
                reason=reason,
            )
        )

    won, lost = await race(*(correct(f"reason {i}") for i in range(6)))
    assert len(won) == 1
    assert all(isinstance(error, InvalidRequestError) for error in lost)
    stored = await racing._store.find(Experience, SCOPE)
    assert [e.id for e in stored if e.corrects == original_id] == [won[0].experience.id]

    same, none = await race(*(correct(won[0].experience.correction_reason) for _ in range(4)))
    assert none == []
    assert {view.experience.id for view in same} == {won[0].experience.id}


async def test_concurrent_verifications_create_exactly_one_successor(racing: LearnWeave) -> None:
    experience_id = await ingest_one(racing, recovery(1))
    observation = await racing.experiences.record_observation(
        RecordObservationRequest(
            scope=SCOPE,
            experience_id=experience_id,
            observation=ObservationInput(
                category=ObservationCategory.FACTUAL,
                basis=ObservationBasis.INFERRED,
                description="the cache was cold",
            ),
        )
    )
    sensor = provenance("probe-1", SourceKind.SENSOR)

    won, lost = await race(
        *(
            racing.experiences.verify_observation(
                VerifyObservationRequest(
                    scope=SCOPE,
                    observation_id=observation.id,
                    verification=status,
                    verifier=sensor,
                    reason=f"probe reading {i}",
                )
            )
            for i, status in enumerate(
                [VerificationStatus.VERIFIED, VerificationStatus.DISPUTED] * 3
            )
        )
    )

    assert len(won) == 1
    assert all(isinstance(error, InvalidRequestError) for error in lost)
    successors = [
        o
        for o in await racing._store.find(
            Observation, SCOPE, field="experience", value=experience_id
        )
        if o.supersedes == observation.id
    ]
    assert [o.id for o in successors] == [won[0].id]


async def test_concurrent_outcome_corrections_create_exactly_one_successor(
    racing: LearnWeave,
) -> None:
    experience_id = await ingest_one(racing, recovery(1))
    (canonical,) = await racing._store.find(Outcome, SCOPE, field="experience", value=experience_id)

    won, lost = await race(
        *(
            racing.experiences.record_outcome(
                RecordOutcomeRequest(
                    scope=SCOPE,
                    experience_id=experience_id,
                    outcome=OutcomeInput(status=status, evaluator=f"monitor-{i}"),
                    supersedes=canonical.id,
                    reason="re-evaluated",
                )
            )
            for i, status in enumerate([OutcomeStatus.FAILURE, OutcomeStatus.PARTIAL] * 3)
        )
    )

    assert len(won) == 1
    assert all(isinstance(error, InvalidRequestError) for error in lost)
    outcomes = await racing._store.find(Outcome, SCOPE, field="experience", value=experience_id)
    assert sorted(o.id for o in outcomes) == sorted([canonical.id, won[0].id])
