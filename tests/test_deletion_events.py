"""Durable, acknowledged delivery of content-free ``experience.deleted`` events."""

from __future__ import annotations

from typing import TYPE_CHECKING, override

from learnweave.core.runtime import EventSink
from learnweave.errors import StorageError
from learnweave.experiences import (
    DeletedExperience,
    DeleteExperiencesRequest,
    DeletionEvent,
    DeletionEventsRequest,
    DeliverDeletionEventsRequest,
    DeliveryState,
    IngestExperiencesRequest,
)
from learnweave.repositories.base import Put
from learnweave.repositories.memory import InMemoryRepository
from learnweave.repositories.sqlite import SQLiteRepository
from tests.support import SCOPE, recovery

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pytest

    from learnweave import LearnWeave
    from learnweave.core.runtime import LearnWeaveEvent
    from learnweave.experiences import DeletionImpact
    from learnweave.repositories.base import Operation
    from tests.conftest import Factory
    from tests.support import Clock

SENSITIVE = "Jane Roe, MRN 99812"


class Sink(EventSink):
    """Records acknowledged deletion events; fails while ``down``."""

    def __init__(self, *, down: bool = False) -> None:
        self.down = down
        self.published: list[LearnWeaveEvent] = []

    @override
    async def publish(self, event: LearnWeaveEvent) -> None:
        if self.down:
            raise ConnectionError(f"broker unreachable while sending {event.subject_id}")
        if event.type == "experience.deleted":
            self.published.append(event)


async def ingest(lw: LearnWeave, *indexes: int) -> list[str]:
    items = tuple(
        recovery(i).model_copy(update={"description": f"Recovered for {SENSITIVE} ({i})"})
        for i in indexes
    )
    result = await lw.experiences.ingest(IngestExperiencesRequest(scope=SCOPE, experiences=items))
    return [item.experience_id for item in result.items]


async def delete(lw: LearnWeave, *ids: str) -> DeletionImpact:
    return await lw.experiences.delete(
        DeleteExperiencesRequest(
            scope=SCOPE, experience_ids=frozenset(ids), reason="data_subject_request"
        )
    )


async def outbox(
    lw: LearnWeave, state: DeliveryState | None = DeliveryState.PENDING
) -> tuple[DeletionEvent, ...]:
    return await lw.experiences.deletion_events(DeletionEventsRequest(scope=SCOPE, state=state))


async def deliver(lw: LearnWeave) -> tuple[tuple[str, ...], tuple[str, ...]]:
    report = await lw.experiences.deliver_deletion_events(DeliverDeletionEventsRequest(scope=SCOPE))
    return report.delivered, report.failed


async def test_an_unavailable_sink_leaves_the_event_pending_until_it_recovers(
    make: Factory, clock: Clock
) -> None:
    sink = Sink(down=True)
    repository = InMemoryRepository()
    lw = await make(repository=repository, event_sink=sink)
    (target,) = await ingest(lw, 1)

    impact = await delete(lw, target)

    (pending,) = await outbox(lw)
    assert impact.deleted == (target,)
    assert impact.events_pending == (pending.id,)
    assert (pending.experience_id, pending.state, pending.attempts) == (
        target,
        DeliveryState.PENDING,
        1,
    )
    assert pending.last_error == "ConnectionError"
    assert pending.last_attempt_at == clock()
    (tombstone,) = await lw._store.find(DeletedExperience, SCOPE)
    assert tombstone.resolved, "reassessment does not wait for delivery"

    assert await deliver(lw) == ((), (pending.id,))
    assert (await outbox(lw))[0].attempts == 2

    sink.down = False
    clock.advance(minutes=5)
    assert await deliver(lw) == ((pending.id,), ())
    (event,) = sink.published
    assert (event.id, event.type, event.subject_id) == (pending.id, "experience.deleted", target)
    assert event.data == {"reason": "data_subject_request"}
    (done,) = await outbox(lw, DeliveryState.DELIVERED)
    assert (done.attempts, done.delivered_at, done.last_error) == (3, clock(), None)
    assert await outbox(lw) == ()

    assert await deliver(lw) == ((), ())
    assert (await delete(lw, target)).events_pending == ()
    assert len(sink.published) == 1


async def test_pending_events_survive_a_restart_and_hold_no_content(
    make: Factory, tmp_path: Path
) -> None:
    path = tmp_path / "lw.db"
    first = await make(repository=SQLiteRepository(path), event_sink=Sink(down=True))
    (target,) = await ingest(first, 1)
    (pending_id,) = (await delete(first, target)).events_pending
    await first.close()

    def on_disk() -> bytes:
        return b"".join(file.read_bytes() for file in tmp_path.glob("lw.db*"))

    assert SENSITIVE.encode() not in on_disk()
    assert b"broker unreachable" not in on_disk()

    sink = Sink()
    restarted = await make(repository=SQLiteRepository(path), event_sink=sink)
    (pending,) = await outbox(restarted)
    assert pending.id == pending_id
    assert SENSITIVE not in pending.model_dump_json()

    assert await deliver(restarted) == ((pending_id,), ())
    assert [event.id for event in sink.published] == [pending_id]
    assert "Recovered" not in sink.published[0].model_dump_json()


async def test_repeating_a_deletion_retries_its_pending_event_without_a_second_one(
    make: Factory,
) -> None:
    sink = Sink(down=True)
    lw = await make(event_sink=sink)
    first, second, third = await ingest(lw, 1, 2, 3)

    impact = await delete(lw, first, second, third)

    events = await outbox(lw)
    assert {event.experience_id for event in events} == {first, second, third}
    assert len({event.id for event in events}) == 3
    assert set(impact.events_pending) == {event.id for event in events}

    sink.down = False
    again = await delete(lw, first)

    assert (again.deleted, again.already_deleted, again.events_pending) == ((), (first,), ())
    assert [event.subject_id for event in sink.published] == [first]
    assert {event.experience_id for event in await outbox(lw)} == {second, third}
    assert len(await outbox(lw, None)) == 3


async def test_a_failed_acknowledgement_redelivers_the_same_event(
    make: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    sink = Sink()
    repository = InMemoryRepository()
    lw = await make(repository=repository, event_sink=sink)
    (target,) = await ingest(lw, 1)
    commit = repository.commit

    async def unacknowledged(operations: Sequence[Operation]) -> None:
        if any(
            isinstance(op, Put)
            and op.kind == DeletionEvent.KIND
            and op.data.get("state") == DeliveryState.DELIVERED
            for op in operations
        ):
            raise StorageError("disk full")
        await commit(operations)

    monkeypatch.setattr(repository, "commit", unacknowledged)
    impact = await delete(lw, target)
    monkeypatch.setattr(repository, "commit", commit)

    (pending,) = await outbox(lw)
    assert impact.events_pending == (pending.id,)
    assert (pending.attempts, pending.last_error) == (0, None)
    assert await deliver(lw) == ((pending.id,), ())
    assert [event.id for event in sink.published] == [pending.id, pending.id]


async def test_an_unrecordable_failure_keeps_the_event_pending(
    make: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    sink = Sink(down=True)
    repository = InMemoryRepository()
    lw = await make(repository=repository, event_sink=sink)
    (target,) = await ingest(lw, 1)
    await delete(lw, target)
    commit = repository.commit

    async def failing(operations: Sequence[Operation]) -> None:
        raise StorageError("disk full")

    monkeypatch.setattr(repository, "commit", failing)
    assert (await deliver(lw))[1] != ()
    monkeypatch.setattr(repository, "commit", commit)

    (pending,) = await outbox(lw)
    assert pending.attempts == 1


async def test_a_reingested_and_deleted_experience_announces_each_deletion(
    make: Factory,
) -> None:
    sink = Sink()
    lw = await make(event_sink=sink)
    (target,) = await ingest(lw, 1)
    await delete(lw, target)
    await ingest(lw, 1)
    await delete(lw, target)

    assert [event.subject_id for event in sink.published] == [target, target]
    assert len({event.id for event in sink.published}) == 2
    assert {event.state for event in await outbox(lw, None)} == {DeliveryState.DELIVERED}


async def test_without_a_sink_no_events_are_stored(make: Factory) -> None:
    lw = await make()
    (target,) = await ingest(lw, 1)

    assert (await delete(lw, target)).events_pending == ()
    assert await outbox(lw, None) == ()
    assert await deliver(lw) == ((), ())


async def test_pending_events_are_reported_when_the_sink_is_removed(
    make: Factory, tmp_path: Path
) -> None:
    path = tmp_path / "lw.db"
    first = await make(repository=SQLiteRepository(path), event_sink=Sink(down=True))
    (target,) = await ingest(first, 1)
    (pending_id,) = (await delete(first, target)).events_pending
    await first.close()

    unconfigured = await make(repository=SQLiteRepository(path))

    assert await deliver(unconfigured) == ((), (pending_id,))
    assert (await outbox(unconfigured))[0].attempts == 1
