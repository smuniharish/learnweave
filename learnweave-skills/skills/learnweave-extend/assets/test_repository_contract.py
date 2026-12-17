"""Template: the storage contract every LearnWeave repository must keep.

Copy next to your repository and point `make_repository` at its factory. The
same promises run from ``python scripts/check_repository.py module:factory``.
Uses only ``asyncio.run``, so it needs no async pytest plugin.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from learnweave import ClosedError, Components, ConflictError, LearnWeave, LearnWeaveConfig, Scope
from learnweave.core import Provenance, SourceKind
from learnweave.experiences import (
    ExperienceInput,
    ExperienceType,
    IngestExperiencesRequest,
    ListExperiencesRequest,
)
from learnweave.orchestration import RunLearningRequest, RunStatus
from learnweave.repositories import Delete, Insert, Put, Repository

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable

    Factory = Callable[[], Repository]

KIND, SCOPE, OTHER = "note", "tenant-a/main", "tenant-b/main"


def make_repository() -> Repository:
    from repository_template import factory  # replace with your module

    return factory()


@asynccontextmanager
async def opened(make: Factory) -> AsyncGenerator[Repository]:
    repository = make()
    await repository.initialize()
    try:
        yield repository
    finally:
        await repository.close()


def insert(record_id: str, text: str = "a", scope: str = SCOPE, **index: tuple[str, ...]) -> Insert:
    return Insert(kind=KIND, scope=scope, id=record_id, data={"text": text}, index=index)


def put(record_id: str, revision: int, text: str = "a", **index: tuple[str, ...]) -> Put:
    return Put(
        kind=KIND,
        scope=SCOPE,
        id=record_id,
        data={"text": text},
        index=index,
        expected_revision=revision,
    )


async def insert_is_idempotent(make: Factory) -> None:
    async with opened(make) as repository:
        await repository.commit([insert("1")])
        await repository.commit([insert("1")])
        stored = await repository.get(KIND, SCOPE, "1")
        assert stored is not None
        assert stored.revision == 1
        assert stored.data == {"text": "a"}


async def insert_with_new_data_conflicts(make: Factory) -> None:
    async with opened(make) as repository:
        await repository.commit([insert("1")])
        with pytest.raises(ConflictError):
            await repository.commit([insert("1", "b")])


async def put_checks_the_expected_revision(make: Factory) -> None:
    async with opened(make) as repository:
        await repository.commit([put("1", 0)])
        with pytest.raises(ConflictError):
            await repository.commit([put("1", 0, "b")])
        await repository.commit([put("1", 1, "b")])
        stored = await repository.get(KIND, SCOPE, "1")
        assert stored is not None
        assert (stored.revision, stored.data) == (2, {"text": "b"})
        with pytest.raises(ConflictError):
            await repository.commit([put("1", 1, "c")])


async def commit_is_atomic(make: Factory) -> None:
    async with opened(make) as repository:
        await repository.commit([insert("1")])
        with pytest.raises(ConflictError):
            await repository.commit([insert("2"), insert("1", "changed")])
        assert await repository.get(KIND, SCOPE, "2") is None


async def find_filters_by_index_and_orders_by_id(make: Factory) -> None:
    async with opened(make) as repository:
        await repository.commit(
            [insert("3", tag=("x",)), insert("1", tag=("x", "y")), insert("2", tag=("y",))]
        )
        assert [r.id for r in await repository.find(KIND, SCOPE)] == ["1", "2", "3"]
        assert [r.id for r in await repository.find(KIND, SCOPE, field="tag", value="x")] == [
            "1",
            "3",
        ]
        assert [r.id for r in await repository.find(KIND, SCOPE, limit=2)] == ["1", "2"]


async def find_any_returns_each_record_once(make: Factory) -> None:
    async with opened(make) as repository:
        await repository.commit([insert("2", tag=("x", "y")), insert("1", tag=("y",))])
        found = await repository.find_any(KIND, SCOPE, field="tag", values=["x", "y"])
        assert [r.id for r in found] == ["1", "2"]
        assert await repository.find_any(KIND, SCOPE, field="tag", values=[]) == []


async def page_walks_values_newest_first(make: Factory) -> None:
    async with opened(make) as repository:
        await repository.commit(
            [
                insert("a", at=("2026-01",)),
                insert("b", at=("2026-03",)),
                insert("c", at=("2026-02",)),
                insert("d"),
            ]
        )
        first = await repository.page(KIND, SCOPE, field="at", limit=2)
        assert [r.id for r in first] == ["b", "c"]
        rest = await repository.page(KIND, SCOPE, field="at", limit=2, below=("2026-02", "c"))
        assert [r.id for r in rest] == ["a"]
        recent = await repository.page(KIND, SCOPE, field="at", limit=5, lower="2026-02")
        assert [r.id for r in recent] == ["b", "c"]


async def put_replaces_the_index(make: Factory) -> None:
    async with opened(make) as repository:
        await repository.commit([put("1", 0, tag=("old",))])
        await repository.commit([put("1", 1, tag=("new",))])
        assert await repository.find(KIND, SCOPE, field="tag", value="old") == []
        assert len(await repository.find(KIND, SCOPE, field="tag", value="new")) == 1


async def delete_removes_record_and_index(make: Factory) -> None:
    async with opened(make) as repository:
        await repository.commit([insert("1", tag=("x",))])
        await repository.commit([Delete(kind=KIND, scope=SCOPE, id="1")])
        await repository.commit([Delete(kind=KIND, scope=SCOPE, id="1")])  # missing: no-op
        assert await repository.get(KIND, SCOPE, "1") is None
        assert await repository.find(KIND, SCOPE, field="tag", value="x") == []


async def scopes_are_isolated(make: Factory) -> None:
    async with opened(make) as repository:
        await repository.commit([insert("1", tag=("x",)), insert("1", "b", scope=OTHER)])
        assert await repository.find(KIND, OTHER, field="tag", value="x") == []
        stored = await repository.get(KIND, OTHER, "1")
        assert stored is not None
        assert stored.data == {"text": "b"}
        assert await repository.scopes(KIND) == [SCOPE, OTHER]
        assert await repository.scopes("other-kind") == []


async def closed_repository_refuses_work(make: Factory) -> None:
    repository = make()
    await repository.initialize()
    await repository.initialize()
    await repository.close()
    await repository.close()
    with pytest.raises(ClosedError):
        await repository.get(KIND, SCOPE, "1")
    with pytest.raises(ClosedError):
        await repository.commit([insert("1")])


async def learnweave_runs_on_it(make: Factory) -> None:
    start = datetime(2026, 1, 5, tzinfo=UTC)
    scope = Scope(tenant_id="contract", namespace="main")
    runs = tuple(
        ExperienceInput(
            type=ExperienceType.EXECUTION,
            description=f"Contract run {i}",
            occurred_at=start + timedelta(hours=i),
            provenance=Provenance(source_id=f"agent-{i % 3}", source_kind=SourceKind.AGENT),
            external_id=f"run-{i}",
            steps=("validate input", "call the service"),
        )
        for i in range(6)
    )
    # LearnWeave owns an injected repository: it initializes and closes it.
    lw = LearnWeave(
        LearnWeaveConfig(),
        components=Components(repository=make(), clock=lambda: start + timedelta(days=1)),
    )
    async with lw:
        await lw.experiences.ingest(IngestExperiencesRequest(scope=scope, experiences=runs))
        await lw.experiences.ingest(IngestExperiencesRequest(scope=scope, experiences=runs))
        stored = await lw.experiences.list(ListExperiencesRequest(scope=scope))
        assert len(stored) == len(runs)
        run = await lw.learning.run(RunLearningRequest(scope=scope))
        assert run.status is RunStatus.COMPLETED


PROMISES: list[Callable[[Factory], Awaitable[None]]] = [
    insert_is_idempotent,
    insert_with_new_data_conflicts,
    put_checks_the_expected_revision,
    commit_is_atomic,
    find_filters_by_index_and_orders_by_id,
    find_any_returns_each_record_once,
    page_walks_values_newest_first,
    put_replaces_the_index,
    delete_removes_record_and_index,
    scopes_are_isolated,
    closed_repository_refuses_work,
    learnweave_runs_on_it,
]


@pytest.mark.parametrize("promise", PROMISES, ids=lambda promise: promise.__name__)
def test_repository_keeps_promise(promise: Callable[[Factory], Awaitable[None]]) -> None:
    asyncio.run(promise(make_repository))
