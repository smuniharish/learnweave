"""Repository semantics, verified identically for the memory and SQLite backends."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from typing import TYPE_CHECKING, Any, override

import pytest

from learnweave.errors import ClosedError, ConflictError, StorageError
from learnweave.evidence.models import Evidence, EvidenceInput, EvidenceType
from learnweave.experiences.models import DeletedExperience, DeletionReason
from learnweave.repositories import (
    Delete,
    Durability,
    InMemoryRepository,
    Insert,
    Put,
    Repository,
    SQLiteRepository,
)
from learnweave.repositories import sqlite as sqlite_module
from learnweave.repositories.base import (
    SOURCE_CLOCK_KIND,
    Record,
    Store,
    StoredRecord,
    digest_of,
    index_of,
)
from learnweave.repositories.sqlite import SCHEMA_VERSION
from tests.support import OTHER_SCOPE, SCOPE, Clock, provenance

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
    from pathlib import Path

    from pydantic import JsonValue

    from learnweave.repositories.base import IndexValues, Operation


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
    assert await repository.find("note", "t/n", limit=-1) == []


async def test_find_any_returns_each_matching_record_once_by_id(repository: Repository) -> None:
    await repository.commit(
        [
            insert("c", "third", tag=("x",)),
            insert("a", "first", tag=("x", "y")),
            insert("b", "second", tag=("z",)),
            insert("d", "other scope", scope="u/n", tag=("x",)),
        ]
    )
    found = await repository.find_any("note", "t/n", field="tag", values=["y", "x", "missing"])
    assert [record.id for record in found] == ["a", "c"]
    assert await repository.find_any("note", "t/n", field="tag", values=[]) == []
    assert await repository.find_any("note", "t/n", field="other", values=["x"]) == []


async def test_find_any_reads_more_values_than_one_query_holds(repository: Repository) -> None:
    await repository.commit([insert(f"n{i:04}", tag=(f"v{i}",)) for i in range(1200)])
    values = [f"v{i}" for i in range(0, 1200, 2)] + ["absent"] * 600
    found = await repository.find_any("note", "t/n", field="tag", values=values)
    assert [record.id for record in found] == [f"n{i:04}" for i in range(0, 1200, 2)]


async def test_page_walks_values_newest_first_with_a_cursor(repository: Repository) -> None:
    await repository.commit(
        [
            insert("a", tag=("2024-01",)),
            insert("b", tag=("2024-03",)),
            insert("c", tag=("2024-02",)),
            insert("d", tag=("2024-02",)),
            insert("e", tag=("2024-04",)),
            insert("f"),
            insert("g", scope="u/n", tag=("2024-05",)),
        ]
    )

    async def ids(**window: Any) -> list[str]:
        found = await repository.page("note", "t/n", field="tag", **window)
        return [record.id for record in found]

    # Equal values are ordered by id, descending, so the cursor is a total order.
    assert await ids(limit=10) == ["e", "b", "d", "c", "a"]
    assert await ids(limit=2) == ["e", "b"]
    assert await ids(limit=2, below=("2024-03", "b")) == ["d", "c"]
    assert await ids(limit=2, below=("2024-02", "d")) == ["c", "a"]
    assert await ids(limit=2, below=("2024-01", "a")) == []
    assert await ids(limit=10, lower="2024-02") == ["e", "b", "d", "c"]
    assert await ids(limit=10, lower="2024-02", below=("2024-04", "")) == ["b", "d", "c"]
    assert await ids(limit=10, lower="2025") == []
    assert await ids(limit=0) == []
    assert await ids(limit=-1) == []


async def test_repository_detaches_data_and_indexes_from_callers(
    repository: Repository,
) -> None:
    operation = Insert(
        kind="note", scope="t/n", id="a", data={"items": ["one"]}, index={"tag": ("x", "x")}
    )
    await repository.commit([operation])
    operation.index["tag"] = ("changed",)
    stored = await repository.get("note", "t/n", "a")
    assert stored is not None
    items = stored.data["items"]
    assert isinstance(items, list)
    items.append("changed")
    matches = await repository.page("note", "t/n", field="tag", limit=5)
    assert [(record.id, record.data) for record in matches] == [("a", {"items": ["one"]})]
    assert await repository.find("note", "t/n", field="tag", value="changed") == []


async def test_store_reads_typed_records_by_page_and_by_values(repository: Repository) -> None:
    store = Store(repository)
    first = Note(id="n1", scope=SCOPE, text="one", tags=("a",))
    second = Note(id="n2", scope=SCOPE, text="two", tags=("b",))
    await store.commit([Store.insert(first), Store.insert(second)])
    assert await store.find_any(Note, SCOPE, field="tag", values=["b", "a"]) == [first, second]
    assert await store.find_any(Note, SCOPE, field="tag", values=[]) == []
    assert await store.page(Note, SCOPE, field="tag", limit=1) == [second]
    assert await store.page(Note, SCOPE, field="tag", limit=5, below=("b", "n2")) == [first]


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


class Minimal(Repository):
    """A repository relying on the default lifecycle hooks."""

    @override
    async def get(self, kind: str, scope: str, record_id: str) -> StoredRecord | None:
        return None

    @override
    async def find(
        self,
        kind: str,
        scope: str,
        *,
        field: str | None = None,
        value: str | None = None,
        limit: int | None = None,
    ) -> list[StoredRecord]:
        return []

    @override
    async def find_any(
        self, kind: str, scope: str, *, field: str, values: Sequence[str]
    ) -> list[StoredRecord]:
        return []

    @override
    async def page(
        self,
        kind: str,
        scope: str,
        *,
        field: str,
        limit: int,
        lower: str | None = None,
        below: tuple[str, str] | None = None,
    ) -> list[StoredRecord]:
        return []

    @override
    async def commit(self, operations: Sequence[Operation]) -> None:
        return None

    @override
    async def scopes(self, kind: str) -> list[str]:
        return []


async def test_repository_default_hooks_are_noops() -> None:
    async with Minimal() as repository:
        await repository.initialize()
    assert await repository.get("note", "t/n", "a") is None


def test_repositories_declare_their_durability(tmp_path: Path) -> None:
    assert Minimal().durability is Durability.UNKNOWN
    assert InMemoryRepository().durability is Durability.EPHEMERAL
    assert SQLiteRepository(tmp_path / "lw.db").durability is Durability.DURABLE


async def test_sealed_store_rejects_reads_and_commits() -> None:
    store = Store(InMemoryRepository())
    store.seal()
    operations: list[Callable[[], Awaitable[object]]] = [
        lambda: store.get(Note, SCOPE, "a"),
        lambda: store.get_with_revision(Note, SCOPE, "a"),
        lambda: store.find(Note, SCOPE),
        lambda: store.commit([]),
    ]
    for operation in operations:
        with pytest.raises(ClosedError):
            await operation()


async def test_memory_repository_rejects_operations_while_closed() -> None:
    repository = InMemoryRepository()
    async with repository:
        await repository.commit([insert("a")])
    operations: list[Callable[[], Awaitable[object]]] = [
        lambda: repository.get("note", "t/n", "a"),
        lambda: repository.find("note", "t/n"),
        lambda: repository.scopes("note"),
        lambda: repository.commit([insert("b")]),
    ]
    for operation in operations:
        with pytest.raises(ClosedError):
            await operation()
    await repository.initialize()
    assert await texts(repository) == ["a"]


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
    assert sorted(version for (version,) in versions) == list(range(1, SCHEMA_VERSION + 1))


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


async def test_sqlite_upgrades_retention_indexes(tmp_path: Path, clock: Clock) -> None:
    path = tmp_path / "lw.db"
    pending = DeletedExperience(
        id="exp_pending",
        scope=SCOPE,
        actor="system",
        deleted_at=clock(),
        reason=DeletionReason.DATA_SUBJECT_REQUEST,
        affected_artifacts=("kn_affected",),
    )
    resolved = pending.evolve(id="exp_resolved", resolved=True)
    evidence = Evidence.from_input(
        "evd_legacy",
        SCOPE,
        EvidenceInput(
            type=EvidenceType.OBSERVATION,
            summary="Observed a successful recovery",
            observed_at=clock(),
            provenance=provenance(),
            experience_refs=(pending.id,),
        ),
        clock(),
    )
    async with SQLiteRepository(path) as repository:
        await repository.commit(
            [
                Store.insert(record).model_copy(update={"index": {}})
                for record in (pending, resolved, evidence)
            ]
            + [Insert(kind="knowledge_artifact", scope=SCOPE.key, id="kn_legacy", data={})]
        )
        with closing(sqlite3.connect(path, isolation_level=None)) as connection:
            connection.execute("DELETE FROM schema_migrations WHERE version >= 2")
    async with SQLiteRepository(path) as repository:
        assert await Store(repository).find(
            DeletedExperience, SCOPE, field="unresolved_artifact", value="kn_affected"
        ) == [pending]
        assert await Store(repository).find(
            Evidence, SCOPE, field="experience", value=pending.id
        ) == [evidence]
        keyed = await repository.page("knowledge_artifact", SCOPE.key, field="key", limit=5)
        assert [record.id for record in keyed] == ["kn_legacy"]


async def test_sqlite_does_not_migrate_an_unrelated_database(tmp_path: Path) -> None:
    path = tmp_path / "other.db"
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
        connection.execute("INSERT INTO unrelated VALUES (1)")
        connection.commit()
        with pytest.raises(StorageError, match="not a LearnWeave database"):
            await SQLiteRepository(path).initialize()
        assert connection.execute("SELECT name FROM sqlite_schema").fetchall() == [("unrelated",)]
        assert connection.execute("SELECT id FROM unrelated").fetchall() == [(1,)]
        assert connection.execute("PRAGMA journal_mode").fetchone() == ("delete",)


@pytest.mark.parametrize(
    ("replacement", "error"),
    [
        ("not valid JSON", "invalid stored data"),
        ("[]", "invalid stored data"),
        ('{"text":"does not match"}', "digest does not match"),
    ],
)
async def test_sqlite_rejects_corrupt_record_data(
    tmp_path: Path, replacement: str, error: str
) -> None:
    path = tmp_path / "lw.db"
    async with SQLiteRepository(path) as repository:
        await repository.commit([insert("a", tag=("one",)), insert("b", tag=("two",))])
        with closing(sqlite3.connect(path, isolation_level=None)) as connection:
            connection.execute("UPDATE records SET data = ? WHERE id = ?", (replacement, "a"))
        with pytest.raises(StorageError, match=error):
            await repository.get("note", "t/n", "a")
        with pytest.raises(StorageError, match=error):
            await repository.find("note", "t/n")
        with pytest.raises(StorageError, match=error):
            await repository.commit([insert("c"), insert("a")])
        assert await repository.get("note", "t/n", "b") is not None
        assert await repository.get("note", "t/n", "c") is None


async def test_typed_store_rejects_invalid_or_mismatched_persisted_data(tmp_path: Path) -> None:
    path = tmp_path / "lw.db"
    async with SQLiteRepository(path) as repository:
        store = Store(repository)
        note = Note(id="n1", scope=SCOPE, text="one", tags=("a",))
        await store.commit([Store.insert(note)])
        with closing(sqlite3.connect(path, isolation_level=None)) as connection:
            for changes, error in [
                ({"text": 42}, "invalid domain data"),
                ({"scope": OTHER_SCOPE.model_dump(mode="json")}, "identity does not match"),
            ]:
                data = {**note.model_dump(mode="json"), **changes}
                connection.execute(
                    "UPDATE records SET data = ?, digest = ?",
                    (json.dumps(data), digest_of(data)),
                )
                with pytest.raises(StorageError, match=error):
                    await store.page(Note, SCOPE, field="tag", limit=1)


async def test_typed_store_rejects_a_foreign_record_returned_by_an_adapter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = InMemoryRepository()
    store = Store(repository)
    await store.commit([Store.insert(Note(id="n1", scope=OTHER_SCOPE, text="one"))])
    get = repository.get

    async def wrong_partition(kind: str, scope: str, record_id: str) -> StoredRecord | None:
        return await get(kind, OTHER_SCOPE.key, record_id)

    monkeypatch.setattr(repository, "get", wrong_partition)
    with pytest.raises(StorageError, match="outside the requested identity"):
        await store.get(Note, SCOPE, "n1")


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


async def test_sqlite_rolls_back_when_commit_itself_fails(tmp_path: Path) -> None:
    path = tmp_path / "lw.db"
    async with SQLiteRepository(path) as repository:
        await repository.commit([insert("a", tag=("old",))])
        with closing(sqlite3.connect(path, isolation_level=None)) as connection:
            connection.executescript(
                """
                CREATE TABLE dependent (
                    kind TEXT, scope TEXT, id TEXT,
                    FOREIGN KEY (kind, scope, id) REFERENCES records (kind, scope, id)
                        DEFERRABLE INITIALLY DEFERRED
                );
                CREATE TRIGGER record_dependency AFTER INSERT ON records
                WHEN NEW.id = 'rejected' BEGIN
                    INSERT INTO dependent VALUES (NEW.kind, NEW.scope, 'missing');
                END;
                """
            )
        with pytest.raises(StorageError, match="IntegrityError"):
            await repository.commit([put("a", "changed", 1, tag=("new",)), insert("rejected")])
        assert await texts(repository, field="tag", value="old") == ["a"]
        assert await texts(repository, field="tag", value="new") == []
        assert await repository.get("note", "t/n", "rejected") is None
        await repository.commit([put("a", "recovered", 1, tag=("new",))])
        assert await texts(repository) == ["recovered"]


async def test_sqlite_contends_safely_with_an_independent_writer(tmp_path: Path) -> None:
    path = tmp_path / "lw.db"
    first, second = SQLiteRepository(path), SQLiteRepository(path)
    async with first, second:
        await first.commit([put("a", "initial", 0)])
        assert second._connection is not None
        second._connection.execute("PRAGMA busy_timeout=0")
        with closing(sqlite3.connect(path, isolation_level=None)) as blocker:
            blocker.execute("BEGIN IMMEDIATE")
            with pytest.raises(StorageError, match="OperationalError") as raised:
                await second.commit([insert("b"), put("a", "second", 1)])
            assert getattr(raised.value.__cause__, "sqlite_errorcode", None) == sqlite3.SQLITE_BUSY
            assert await texts(first) == ["initial"]
            blocker.execute("ROLLBACK")
        await second.commit([insert("b"), put("a", "second", 1)])
        with pytest.raises(ConflictError):
            await first.commit([insert("c"), put("a", "stale", 1)])
        assert await texts(first) == ["second", "a"]


async def test_sqlite_batched_index_lookup_reads_one_snapshot(tmp_path: Path) -> None:
    path = tmp_path / "lw.db"
    repository = SQLiteRepository(path)
    async with repository:
        await repository.commit([insert("a", "old", tag=("a",)), insert("z", "old", tag=("z",))])
        assert repository._connection is not None
        selects = 0

        def interleave(action: int, *_: object) -> int:
            nonlocal selects
            if action == sqlite3.SQLITE_SELECT:
                selects += 1
                if selects == 2:
                    with closing(sqlite3.connect(path, isolation_level=None)) as writer:
                        data: dict[str, JsonValue] = {"text": "new"}
                        writer.execute(
                            "UPDATE records SET data = ?, digest = ?",
                            (json.dumps(data), digest_of(data)),
                        )
            return sqlite3.SQLITE_OK

        repository._connection.set_authorizer(interleave)
        values = ["a", *(f"v{i:03}" for i in range(499)), "z"]
        result = await repository.find_any("note", "t/n", field="tag", values=values)
        repository._connection.set_authorizer(None)
        assert [record.data["text"] for record in result] == ["old", "old"]
        assert await texts(repository) == ["new", "new"]


async def test_sqlite_reports_unreadable_files_as_storage_errors(tmp_path: Path) -> None:
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"this is not a SQLite database" * 200)
    repository = SQLiteRepository(corrupt)
    with pytest.raises(StorageError, match=r"cannot open the SQLite database \(DatabaseError\)"):
        await repository.initialize()
    with pytest.raises(ClosedError):
        await repository.get("note", "t/n", "a")

    blocker = tmp_path / "file"
    blocker.write_text("x")
    with pytest.raises(StorageError, match="cannot open the SQLite database"):
        await SQLiteRepository(blocker / "lw.db").initialize()


async def test_sqlite_reports_a_malformed_schema(tmp_path: Path) -> None:
    path = tmp_path / "lw.db"
    async with SQLiteRepository(path) as repository:
        await repository.commit([insert("a")])
        with closing(sqlite3.connect(path)) as connection:
            connection.execute("PRAGMA writable_schema=ON")
            connection.execute("UPDATE sqlite_master SET sql = 'garbage' WHERE name = 'records'")
            connection.commit()
        reopened = SQLiteRepository(path)
        with pytest.raises(StorageError):
            await reopened.initialize()


async def test_sqlite_requires_write_ahead_logging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connect = sqlite3.connect

    def in_memory(*args: object, **kwargs: object) -> sqlite3.Connection:
        return connect(":memory:", check_same_thread=False, isolation_level=None)

    monkeypatch.setattr(sqlite3, "connect", in_memory)
    with pytest.raises(StorageError, match="write-ahead logging"):
        await SQLiteRepository(tmp_path / "lw.db").initialize()


async def test_sqlite_uses_wal_and_foreign_keys(tmp_path: Path) -> None:
    path = tmp_path / "lw.db"
    async with SQLiteRepository(path) as repository:
        await repository.commit([insert("a", tag=("x",))])
        with closing(sqlite3.connect(path)) as connection:
            assert connection.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert isinstance(repository, SQLiteRepository)
        assert repository._connection is not None
        # FULL (2) makes each committed transaction durable across power loss in WAL mode.
        assert repository._connection.execute("PRAGMA synchronous").fetchone() == (2,)
        await repository.commit([Delete(kind="note", scope="t/n", id="a")])
        assert await texts(repository, field="tag", value="x") == []


def database_bytes(path: Path) -> bytes:
    return b"".join(file.read_bytes() for file in path.parent.glob(f"{path.name}*"))


async def test_sqlite_deletion_leaves_no_copy_in_the_database_files(tmp_path: Path) -> None:
    path = tmp_path / "lw.db"
    async with SQLiteRepository(path) as repository:
        await repository.commit([insert("a", "erase-me-7731", tag=("erase-me-tag",))])
        await repository.commit([put("a", "erase-me-7731 revised", 1), insert("b", "kept")])
        assert b"erase-me-7731" in database_bytes(path)

        await repository.commit([Delete(kind="note", scope="t/n", id="a")])

        assert b"erase-me" not in database_bytes(path)
        assert (tmp_path / "lw.db-wal").stat().st_size == 0
        assert await texts(repository) == ["kept"]
    assert b"kept" in database_bytes(path)


def test_clearing_the_log_reports_a_concurrent_reader(tmp_path: Path) -> None:
    path = tmp_path / "lw.db"
    with (
        closing(sqlite3.connect(path, isolation_level=None, timeout=0)) as writer,
        closing(sqlite3.connect(path, isolation_level=None, timeout=0)) as reader,
    ):
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE t (x)")
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM t").fetchall()
        writer.execute("INSERT INTO t VALUES (1)")

        assert sqlite_module._erase_log(writer) is False
        reader.execute("COMMIT")
        assert sqlite_module._erase_log(writer) is True


async def test_sqlite_retries_clearing_the_log_until_it_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    results = iter([False, True, False, True])
    calls: list[bool] = []

    def flaky(connection: sqlite3.Connection) -> bool:
        calls.append(next(results))
        return calls[-1]

    monkeypatch.setattr(sqlite_module, "_erase_log", flaky)
    repository = SQLiteRepository(tmp_path / "lw.db")
    await repository.initialize()
    await repository.commit([insert("a"), insert("b")])
    assert calls == []

    await repository.commit([Delete(kind="note", scope="t/n", id="a")])
    assert calls == [False]
    assert "clearing deleted rows later" in caplog.text
    await repository.commit([insert("c")])
    assert calls == [False, True]
    await repository.commit([insert("d")])
    assert calls == [False, True]

    await repository.commit([Delete(kind="note", scope="t/n", id="b")])
    await repository.close()
    assert calls == [False, True, False, True]


async def test_sqlite_checkpoint_failure_does_not_report_a_committed_delete_as_failed(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def refuse_checkpoint(action: int, name: str | None, *_: object) -> int:
        if action == sqlite3.SQLITE_PRAGMA and name == "wal_checkpoint":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    path = tmp_path / "lw.db"
    repository = SQLiteRepository(path)
    async with repository:
        assert repository._connection is not None
        repository._connection.set_authorizer(refuse_checkpoint)
        await repository.commit([insert("a", "dummy-deletion")])
        await repository.commit([Delete(kind="note", scope="t/n", id="a")])
        assert await repository.get("note", "t/n", "a") is None
        assert "SQLite could not clear deleted rows; will retry" in caplog.text
    with pytest.raises(ClosedError):
        await repository.get("note", "t/n", "a")
    async with SQLiteRepository(path) as reopened:
        assert await reopened.get("note", "t/n", "a") is None


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
async def test_sqlite_creates_private_files(tmp_path: Path) -> None:
    path = tmp_path / "private" / "lw.db"
    async with SQLiteRepository(path) as repository:
        await repository.commit([insert("a")])
        sidecars = [path.with_name(f"lw.db{suffix}") for suffix in ("-wal", "-shm")]
        assert {stat.S_IMODE(p.stat().st_mode) for p in sidecars} == {0o600}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


async def test_sqlite_keeps_existing_file_permissions(tmp_path: Path) -> None:
    path = tmp_path / "lw.db"
    path.touch()
    before = path.stat().st_mode
    async with SQLiteRepository(path) as repository:
        await repository.commit([insert("a")])
    assert path.stat().st_mode == before


async def test_concurrent_connections_initialize_the_same_database(tmp_path: Path) -> None:
    path = tmp_path / "lw.db"
    repositories = [SQLiteRepository(path) for _ in range(8)]
    try:
        await asyncio.gather(*(repository.initialize() for repository in repositories))
        await repositories[0].commit([insert("a")])
        assert await texts(repositories[-1]) == ["a"]
    finally:
        await asyncio.gather(*(repository.close() for repository in repositories))
    with closing(sqlite3.connect(path)) as connection:
        rows = connection.execute("SELECT version FROM schema_migrations").fetchall()
    assert sorted(version for (version,) in rows) == list(range(1, SCHEMA_VERSION + 1))


async def test_concurrent_initialization_opens_one_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connect = sqlite3.connect
    opened: list[sqlite3.Connection] = []

    def counting(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        connection = connect(*args, **kwargs)
        opened.append(connection)
        return connection

    monkeypatch.setattr(sqlite3, "connect", counting)
    repository = SQLiteRepository(tmp_path / "lw.db")
    await asyncio.gather(*(repository.initialize() for _ in range(8)))
    await repository.commit([insert("a")])
    await asyncio.gather(repository.close(), repository.close())

    assert len(opened) == 1
    with pytest.raises(ClosedError):
        await repository.get("note", "t/n", "a")


async def test_cancelled_commit_finishes_before_the_next_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = threading.Event(), threading.Event()
    apply = sqlite_module._apply

    def blocking(connection: sqlite3.Connection, operation: Operation) -> None:
        if operation.id == "slow":
            entered.set()
            release.wait(timeout=10)
        apply(connection, operation)

    monkeypatch.setattr(sqlite_module, "_apply", blocking)
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=2))
    async with SQLiteRepository(tmp_path / "lw.db") as repository:
        slow = asyncio.create_task(repository.commit([insert("slow"), insert("after")]))
        assert await asyncio.to_thread(entered.wait, 10)
        slow.cancel()
        with pytest.raises(asyncio.CancelledError):
            await slow
        following = asyncio.create_task(repository.commit([insert("next")]))
        try:
            # Waiting for the cancelled transaction must not occupy a second worker.
            assert await asyncio.wait_for(asyncio.to_thread(release.is_set), 2) is False
            assert not following.done()
        finally:
            release.set()
        await following

        found = await repository.find("note", "t/n")
        assert [record.id for record in found] == ["after", "next", "slow"]


async def test_lookup_queued_during_initialization_uses_the_open_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = threading.Event(), threading.Event()
    connect = SQLiteRepository._connect

    def blocking(repository: SQLiteRepository) -> sqlite3.Connection:
        entered.set()
        release.wait(timeout=10)
        return connect(repository)

    monkeypatch.setattr(SQLiteRepository, "_connect", blocking)
    repository = SQLiteRepository(tmp_path / "lw.db")
    opening = asyncio.create_task(repository.initialize())
    try:
        assert await asyncio.to_thread(entered.wait, 10)
        lookup = asyncio.create_task(repository.get("note", "t/n", "a"))
        await asyncio.sleep(0)
        release.set()
        await opening
        assert await lookup is None
    finally:
        release.set()
        await repository.close()


async def test_close_waits_for_a_running_operation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = threading.Event(), threading.Event()
    apply = sqlite_module._apply

    def blocking(connection: sqlite3.Connection, operation: Operation) -> None:
        entered.set()
        release.wait(timeout=10)
        apply(connection, operation)

    monkeypatch.setattr(sqlite_module, "_apply", blocking)
    path = tmp_path / "lw.db"
    repository = SQLiteRepository(path)
    await repository.initialize()
    running = asyncio.create_task(repository.commit([insert("a")]))
    await asyncio.to_thread(entered.wait, 10)
    closing_task = asyncio.create_task(repository.close())
    await asyncio.sleep(0.01)
    assert not closing_task.done()
    release.set()
    await running
    await closing_task

    monkeypatch.setattr(sqlite_module, "_apply", apply)
    async with SQLiteRepository(path) as reopened:
        assert await texts(reopened) == ["a"]


async def test_a_call_queued_behind_close_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = threading.Event(), threading.Event()
    apply = sqlite_module._apply

    def blocking(connection: sqlite3.Connection, operation: Operation) -> None:
        entered.set()
        release.wait(timeout=10)
        apply(connection, operation)

    monkeypatch.setattr(sqlite_module, "_apply", blocking)
    repository = SQLiteRepository(tmp_path / "lw.db")
    await repository.initialize()
    running = asyncio.create_task(repository.commit([insert("a")]))
    await asyncio.to_thread(entered.wait, 10)
    # close() queues first, so the later call finds the connection already closed.
    closing = asyncio.create_task(repository.close())
    await asyncio.sleep(0)
    late = asyncio.create_task(repository.get("note", "t/n", "a"))
    await asyncio.sleep(0)
    release.set()
    await running
    await closing
    with pytest.raises(ClosedError, match="closed"):
        await late


async def test_source_writes_give_up_when_the_source_clock_never_settles() -> None:
    class Churning(InMemoryRepository):
        """Another writer advances the source clock before every commit."""

        @override
        async def commit(self, operations: Sequence[Operation]) -> None:
            if any(op.kind == SOURCE_CLOCK_KIND for op in operations):
                current = await self.get(SOURCE_CLOCK_KIND, "t/n", "source")
                revision = 0 if current is None else current.revision
                await super().commit(
                    [
                        Put(
                            kind=SOURCE_CLOCK_KIND,
                            scope="t/n",
                            id="source",
                            data={"scope": "t/n"},
                            expected_revision=revision,
                        )
                    ]
                )
            await super().commit(operations)

    repository = Churning()
    store = Store(repository)

    with pytest.raises(ConflictError, match="kept changing"):
        await store.commit([Insert(kind="experience", scope="t/n", id="e", data={})])
    assert await repository.get("experience", "t/n", "e") is None


async def test_sqlite_refuses_a_schema_with_missing_migrations_or_tables(tmp_path: Path) -> None:
    path = tmp_path / "lw.db"
    async with SQLiteRepository(path):
        pass
    with closing(sqlite3.connect(path, isolation_level=None)) as connection:
        connection.execute("DELETE FROM schema_migrations WHERE version = 1")
    with pytest.raises(StorageError, match="inconsistent schema"):
        await SQLiteRepository(path).initialize()


async def test_sqlite_reports_a_failure_to_close(tmp_path: Path) -> None:
    class Unclosable:
        def close(self) -> None:
            raise sqlite3.OperationalError("disk I/O error")

    repository = SQLiteRepository(tmp_path / "lw.db")
    await repository.initialize()
    connection = repository._connection
    assert connection is not None
    repository._connection = Unclosable()  # type: ignore[assignment]
    try:
        with pytest.raises(StorageError, match="cannot close"):
            await repository.close()
    finally:
        repository._connection = connection
        await repository.close()


async def test_sqlite_frees_the_next_call_when_a_worker_is_refused_or_cancelled(
    tmp_path: Path,
) -> None:
    class Refusing(ThreadPoolExecutor):
        @override
        def submit(self, fn: Any, /, *args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("cannot schedule new futures after shutdown")

    class Cancelling(ThreadPoolExecutor):
        @override
        def submit(self, fn: Any, /, *args: Any, **kwargs: Any) -> Any:
            future: Any = super().submit(lambda: None)
            future.result()
            cancelled: Any = type(future)()
            cancelled.cancel()
            return cancelled

    repository = SQLiteRepository(tmp_path / "lw.db")
    await repository.initialize()
    loop = asyncio.get_running_loop()
    try:
        with Refusing() as refusing:
            loop.set_default_executor(refusing)
            with pytest.raises(RuntimeError, match="cannot schedule"):
                await repository.get("note", "t/n", "a")
        with Cancelling() as cancelling:
            loop.set_default_executor(cancelling)
            with pytest.raises(asyncio.CancelledError):
                await repository.get("note", "t/n", "a")
    finally:
        loop.set_default_executor(ThreadPoolExecutor())
    assert await repository.get("note", "t/n", "a") is None
    await repository.close()


def test_a_failed_transaction_already_rolled_back_is_not_rolled_back_again(
    tmp_path: Path,
) -> None:
    def abandon(connection: sqlite3.Connection) -> None:
        with sqlite_module._transaction(connection, "BEGIN"):
            connection.execute("CREATE TABLE t (x)")
            connection.execute("ROLLBACK")
            raise ValueError("after rollback")

    with closing(sqlite3.connect(tmp_path / "lw.db", isolation_level=None)) as connection:
        with pytest.raises(ValueError, match="after rollback"):
            abandon(connection)
        assert not connection.in_transaction
        assert connection.execute("SELECT name FROM sqlite_schema").fetchall() == []


@pytest.mark.parametrize("released", [True, False], ids=["retried", "timed-out"])
def test_enabling_wal_waits_for_a_competing_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, released: bool
) -> None:
    path = tmp_path / "lw.db"
    monkeypatch.setattr(sqlite_module, "_BUSY_TIMEOUT", 5.0 if released else 0.05)
    with (
        closing(
            sqlite3.connect(path, isolation_level=None, timeout=0, check_same_thread=False)
        ) as blocker,
        closing(sqlite3.connect(path, isolation_level=None, timeout=0)) as connection,
    ):
        blocker.execute("CREATE TABLE t (x)")
        blocker.execute("BEGIN EXCLUSIVE")
        timer = threading.Timer(0.1, blocker.execute, ("COMMIT",))
        if released:
            timer.start()
            sqlite_module._enable_wal(connection)
            timer.join()
            assert connection.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        else:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                sqlite_module._enable_wal(connection)
            blocker.execute("COMMIT")
