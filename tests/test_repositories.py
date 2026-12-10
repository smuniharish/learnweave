"""Repository semantics, verified identically for the memory and SQLite backends."""

from __future__ import annotations

import asyncio
import os
import sqlite3
import stat
import threading
from contextlib import closing
from typing import TYPE_CHECKING, Any, override

import pytest

from learnweave.errors import ClosedError, ConflictError, StorageError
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
from learnweave.repositories.base import Record, Store, StoredRecord, digest_of, index_of
from learnweave.repositories.sqlite import SCHEMA_VERSION
from tests.support import OTHER_SCOPE, SCOPE

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
    from pathlib import Path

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


async def test_a_migration_applied_concurrently_by_another_process_is_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "lw.db"
    applied = sqlite_module._applied
    raced: list[bool] = []

    def racing(connection: sqlite3.Connection) -> set[int]:
        versions = applied(connection)
        if not raced:
            raced.append(True)
            # Another process migrates between this check and the write lock.
            other = SQLiteRepository(path)
            other._open()
            other._close()
        return versions

    monkeypatch.setattr(sqlite_module, "_applied", racing)
    async with SQLiteRepository(path) as repository:
        await repository.commit([insert("a")])
        assert await texts(repository) == ["a"]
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
    async with SQLiteRepository(tmp_path / "lw.db") as repository:
        slow = asyncio.create_task(repository.commit([insert("slow"), insert("after")]))
        await asyncio.to_thread(entered.wait, 10)
        slow.cancel()
        with pytest.raises(asyncio.CancelledError):
            await slow
        following = asyncio.create_task(repository.commit([insert("next")]))
        await asyncio.sleep(0.01)
        assert not following.done()
        release.set()
        await following

        found = await repository.find("note", "t/n")
        assert [record.id for record in found] == ["after", "next", "slow"]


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
