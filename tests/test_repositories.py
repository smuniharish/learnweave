"""Repository semantics, verified identically for the memory and SQLite backends."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING, override

import pytest

from learnweave.errors import ClosedError, ConflictError, StorageError
from learnweave.repositories import (
    Delete,
    InMemoryRepository,
    Insert,
    Put,
    Repository,
    SQLiteRepository,
)
from learnweave.repositories.base import Record, Store, digest_of, index_of
from learnweave.repositories.sqlite import SCHEMA_VERSION
from tests.support import OTHER_SCOPE, SCOPE

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from learnweave.repositories.base import IndexValues


class Note(Record):
    KIND = "note"
    text: str
    tags: tuple[str, ...] = ()

    @override
    def index_values(self) -> IndexValues:
        return index_of(tag=self.tags)


class Plain(Record):
    KIND = "plain"


def insert(
    record_id: str, text: str = "a", *, scope: str = "t/n", **index: tuple[str, ...]
) -> Insert:
    return Insert(kind="note", scope=scope, id=record_id, data={"text": text}, index=index)


def put(record_id: str, text: str, expected: int, **index: tuple[str, ...]) -> Put:
    return Put(
        kind="note",
        scope="t/n",
        id=record_id,
        data={"text": text},
        index=index,
        expected_revision=expected,
    )


@pytest.fixture(params=["memory", "sqlite"])
async def repository(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Repository]:
    repo: Repository = (
        InMemoryRepository() if request.param == "memory" else SQLiteRepository(tmp_path / "r.db")
    )
    async with repo as opened:
        yield opened


async def texts(
    repository: Repository, field: str | None = None, value: str | None = None
) -> list[str]:
    found = await repository.find("note", "t/n", field=field, value=value)
    return [str(record.data["text"]) for record in found]


async def test_insert_is_idempotent_and_immutable(repository: Repository) -> None:
    await repository.commit([insert("a", "one")])
    await repository.commit([insert("a", "one")])
    stored = await repository.get("note", "t/n", "a")
    assert stored is not None
    assert (stored.revision, stored.digest, stored.data) == (
        1,
        digest_of({"text": "one"}),
        {"text": "one"},
    )
    with pytest.raises(ConflictError, match="note a already exists"):
        await repository.commit([insert("a", "two")])
    assert await texts(repository) == ["one"]


async def test_put_uses_optimistic_concurrency(repository: Repository) -> None:
    with pytest.raises(ConflictError, match="changed concurrently"):
        await repository.commit([put("a", "v1", 1)])
    await repository.commit([put("a", "v1", 0)])
    await repository.commit([put("a", "v2", 1)])
    stored = await repository.get("note", "t/n", "a")
    assert stored is not None
    assert (stored.revision, stored.data) == (2, {"text": "v2"})
    with pytest.raises(ConflictError, match="note a changed concurrently"):
        await repository.commit([put("a", "stale", 1)])
    with pytest.raises(ConflictError):
        await repository.commit([put("a", "exists", 0)])
    assert await texts(repository) == ["v2"]


async def test_batches_are_atomic(repository: Repository) -> None:
    await repository.commit([insert("a", "one")])
    with pytest.raises(ConflictError):
        await repository.commit(
            [insert("b", "two"), Delete(kind="note", scope="t/n", id="a"), put("c", "x", 3)]
        )
    assert await texts(repository) == ["one"]
    # Operations see earlier ones of the same batch: delete then re-insert is valid.
    await repository.commit([Delete(kind="note", scope="t/n", id="a"), insert("a", "changed")])
    assert await texts(repository) == ["changed"]
    assert await repository.get("note", "t/n", "b") is None


async def test_find_by_index_orders_and_limits(repository: Repository) -> None:
    await repository.commit(
        [
            insert("c", "third", tag=("x",)),
            insert("a", "first", tag=("x", "y")),
            insert("b", "second", tag=("y",)),
        ]
    )
    assert await texts(repository) == ["first", "second", "third"]
    assert await texts(repository, field="tag", value="x") == ["first", "third"]
    assert await texts(repository, field="tag", value="z") == []
    assert await texts(repository, field="other", value="x") == []
    found = await repository.find("note", "t/n", field="tag", value="y", limit=1)
    assert [record.id for record in found] == ["a"]
    assert [r.id for r in await repository.find("note", "t/n", limit=2)] == ["a", "b"]


async def test_put_replaces_index_entries(repository: Repository) -> None:
    await repository.commit([put("a", "v1", 0, tag=("old",))])
    await repository.commit([put("a", "v2", 1, tag=("new",))])
    assert await texts(repository, field="tag", value="old") == []
    assert await texts(repository, field="tag", value="new") == ["v2"]


async def test_delete_removes_record_and_index(repository: Repository) -> None:
    await repository.commit([insert("a", tag=("x",)), insert("b", tag=("x",))])
    await repository.commit([Delete(kind="note", scope="t/n", id="a")])
    await repository.commit([Delete(kind="note", scope="t/n", id="missing")])
    assert await repository.get("note", "t/n", "a") is None
    assert [r.id for r in await repository.find("note", "t/n", field="tag", value="x")] == ["b"]
    # A deleted immutable id may be reused.
    await repository.commit([insert("a", "reborn")])
    stored = await repository.get("note", "t/n", "a")
    assert stored is not None
    assert stored.revision == 1


async def test_scopes_and_kinds_are_isolated(repository: Repository) -> None:
    await repository.commit(
        [
            insert("a", "mine", scope="t/n"),
            insert("a", "theirs", scope="u/n"),
            Insert(kind="other", scope="v/n", id="a", data={}),
        ]
    )
    mine = await repository.get("note", "t/n", "a")
    theirs = await repository.get("note", "u/n", "a")
    assert mine is not None
    assert theirs is not None
    assert (mine.data, theirs.data) == ({"text": "mine"}, {"text": "theirs"})
    assert await repository.get("other", "t/n", "a") is None
    assert await repository.scopes("note") == ["t/n", "u/n"]
    assert await repository.scopes("other") == ["v/n"]
    assert await repository.scopes("missing") == []


async def test_store_maps_typed_records(repository: Repository) -> None:
    store = Store(repository)
    note = Note(id="n1", scope=SCOPE, text="hello", tags=("b", "a"))
    await store.commit([])
    await store.commit([Store.insert(note), Store.insert(Plain(id="p1", scope=SCOPE))])
    assert await store.get(Note, SCOPE, "n1") == note
    assert await store.get(Note, OTHER_SCOPE, "n1") is None
    assert await store.get_with_revision(Note, OTHER_SCOPE, "n1") is None
    assert await store.find(Note, SCOPE, field="tag", value="a") == [note]
    assert await store.find(Plain, SCOPE) == [Plain(id="p1", scope=SCOPE)]

    edited = note.evolve(text="edited")
    await store.commit([Store.put(edited, expected_revision=1)])
    assert await store.get_with_revision(Note, SCOPE, "n1") == (edited, 2)
    await store.commit([Store.delete(Note, SCOPE, "n1")])
    assert await store.find(Note, SCOPE) == []


def test_index_of_normalizes_values() -> None:
    assert index_of(
        single="x",
        number=3,
        many=["b", "a", "b", None],
        frozen=frozenset({1}),
        none=None,
        empty=(),
        only_none=[None],
    ) == {"single": ("x",), "number": ("3",), "many": ("a", "b"), "frozen": ("1",)}


async def test_repository_default_hooks_are_noops() -> None:
    async with InMemoryRepository() as repository:
        await repository.initialize()
        await repository.commit([insert("a")])
    assert await repository.get("note", "t/n", "a") is not None


async def test_sqlite_persists_across_reopen(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "dir" / "lw.db"
    async with SQLiteRepository(path) as first:
        await first.initialize()  # already open: no-op
        await first.commit([insert("a", "durable", tag=("x",)), put("b", "v1", 0)])
    async with SQLiteRepository(path) as second:
        assert await texts(second, field="tag", value="x") == ["durable"]
        stored = await second.get("note", "t/n", "b")
        assert stored is not None
        assert stored.revision == 1
    with closing(sqlite3.connect(path)) as connection:
        versions = connection.execute("SELECT version FROM schema_migrations").fetchall()
    assert versions == [(SCHEMA_VERSION,)]


async def test_sqlite_requires_initialization(tmp_path: Path) -> None:
    repository = SQLiteRepository(tmp_path / "lw.db")
    with pytest.raises(ClosedError):
        await repository.get("note", "t/n", "a")
    await repository.close()
    await repository.initialize()
    await repository.close()
    await repository.close()
    with pytest.raises(ClosedError):
        await repository.commit([insert("a")])


async def test_sqlite_refuses_newer_schema(tmp_path: Path) -> None:
    path = tmp_path / "lw.db"
    async with SQLiteRepository(path):
        pass
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(
            "INSERT INTO schema_migrations VALUES (?, ?)", (SCHEMA_VERSION + 1, "later")
        )
        connection.commit()
    repository = SQLiteRepository(path)
    with pytest.raises(StorageError, match="newer LearnWeave release"):
        await repository.initialize()
    with pytest.raises(ClosedError):
        await repository.get("note", "t/n", "a")


async def test_sqlite_errors_are_wrapped(tmp_path: Path) -> None:
    path = tmp_path / "lw.db"
    async with SQLiteRepository(path) as repository:
        await repository.commit([insert("a")])
        with closing(sqlite3.connect(path)) as connection:
            connection.execute("DROP TABLE record_index")
            connection.commit()
        with pytest.raises(StorageError, match=r"SQLite operation failed \(OperationalError\)"):
            await repository.commit([insert("b")])
        # The failed batch was rolled back and the connection remains usable.
        assert await repository.get("note", "t/n", "b") is None
        assert await repository.get("note", "t/n", "a") is not None
