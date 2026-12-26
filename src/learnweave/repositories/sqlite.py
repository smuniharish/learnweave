"""Durable SQLite repository built on the standard library."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import time
from contextlib import contextmanager
from contextvars import copy_context
from datetime import UTC, datetime
from typing import TYPE_CHECKING, override

from learnweave.errors import ClosedError, ConflictError, StorageError
from learnweave.repositories.base import (
    Delete,
    Durability,
    Insert,
    Repository,
    StoredRecord,
    digest_of,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Sequence
    from pathlib import Path

    from learnweave.repositories.base import Operation

_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        1,
        """
        CREATE TABLE records (
            kind TEXT NOT NULL,
            scope TEXT NOT NULL,
            id TEXT NOT NULL,
            revision INTEGER NOT NULL,
            digest TEXT NOT NULL,
            data TEXT NOT NULL,
            PRIMARY KEY (kind, scope, id)
        );
        CREATE TABLE record_index (
            kind TEXT NOT NULL,
            scope TEXT NOT NULL,
            field TEXT NOT NULL,
            value TEXT NOT NULL,
            id TEXT NOT NULL,
            PRIMARY KEY (kind, scope, field, value, id),
            FOREIGN KEY (kind, scope, id) REFERENCES records (kind, scope, id) ON DELETE CASCADE
        );
        CREATE INDEX record_index_by_record ON record_index (kind, scope, id);
        """,
    ),
    (
        2,
        """
        INSERT INTO record_index (kind, scope, field, value, id)
        SELECT r.kind, r.scope, 'unresolved_artifact', a.value, r.id
        FROM records AS r, json_each(r.data, '$.affected_artifacts') AS a
        WHERE r.kind = 'deleted_experience'
          AND COALESCE(json_extract(r.data, '$.resolved'), 0) = 0
        ON CONFLICT DO NOTHING;
        INSERT INTO record_index (kind, scope, field, value, id)
        SELECT r.kind, r.scope, 'experience', e.value, r.id
        FROM records AS r, json_each(r.data, '$.experience_refs') AS e
        WHERE r.kind = 'evidence'
        ON CONFLICT DO NOTHING;
        """,
    ),
    (
        3,
        """
        INSERT INTO record_index (kind, scope, field, value, id)
        SELECT kind, scope, 'key', id, id FROM records WHERE kind = 'knowledge_artifact'
        ON CONFLICT DO NOTHING;
        """,
    ),
)
SCHEMA_VERSION = _MIGRATIONS[-1][0]
"""Schema version this release writes."""

_SELECT_ANY = (
    "SELECT DISTINCT r.kind, r.scope, r.id, r.revision, r.digest, r.data "
    "FROM records r JOIN record_index i "
    "ON i.kind = r.kind AND i.scope = r.scope AND i.id = r.id "
    "WHERE r.kind = ? AND r.scope = ? AND i.field = ?"
)
_BATCH = 500
"""Index values per ``IN`` query, well below SQLite's bound-parameter limit."""
_BUSY_TIMEOUT = 5.0

logger = logging.getLogger("learnweave")


class _ConflictError(Exception):
    pass


class SQLiteRepository(Repository):
    """Repository persisted in one SQLite database file.

    Every `commit` batch is one durable, atomic transaction. Calls are
    serialized off the event loop, which keeps it responsive; a call whose
    caller is cancelled still finishes, or rolls back, before the next call
    starts. The schema is upgraded automatically when the database is opened.

    A new database file is created readable and writable by its owner only
    where the platform supports POSIX permissions, and new parent
    directories are created for the owner only.

    Args:
        path: Database file; parent directories are created.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._connection: sqlite3.Connection | None = None
        self._lock = asyncio.Lock()
        self._erase_pending = False

    @property
    @override
    def durability(self) -> Durability:
        return Durability.DURABLE

    @override
    async def initialize(self) -> None:
        await self._dispatch(self._open)

    def _open(self) -> None:
        if self._connection is not None:
            return
        try:
            self._connection = self._connect()
        except (sqlite3.Error, OSError) as error:
            raise StorageError(
                f"cannot open the SQLite database ({type(error).__name__})"
            ) from error

    def _connect(self) -> sqlite3.Connection:
        self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _create_private(self._path)
        connection = sqlite3.connect(
            self._path, check_same_thread=False, isolation_level=None, timeout=_BUSY_TIMEOUT
        )
        try:
            connection.execute("PRAGMA synchronous=FULL")
            # Deleted and overwritten rows are zeroed instead of lingering in free pages.
            connection.execute("PRAGMA secure_delete=ON")
            connection.execute("PRAGMA foreign_keys=ON")
            _migrate(connection)
            _enable_wal(connection)
        except BaseException:
            connection.close()
            raise
        return connection

    @override
    async def close(self) -> None:
        await self._dispatch(self._close)

    def _close(self) -> None:
        if self._connection is not None:
            if self._erase_pending:
                self._clear_deleted_rows(self._connection)
            try:
                self._connection.close()
            except sqlite3.Error as error:
                raise StorageError(
                    f"cannot close the SQLite database ({type(error).__name__})"
                ) from error
            self._connection = None

    async def _dispatch[T](self, work: Callable[[], T]) -> T:
        await self._lock.acquire()
        try:
            loop = asyncio.get_running_loop()
            pending = loop.run_in_executor(None, copy_context().run, work)
        except BaseException:
            self._lock.release()
            raise
        pending.add_done_callback(self._worker_done)
        return await asyncio.shield(pending)

    def _worker_done[T](self, pending: asyncio.Future[T]) -> None:
        # The worker, not its possibly cancelled waiter, determines when the next call may start.
        self._lock.release()
        if not pending.cancelled():
            pending.exception()

    async def _run[T](self, work: Callable[[sqlite3.Connection], T]) -> T:
        def serialized() -> T:
            connection = self._connection
            if connection is None:
                raise ClosedError("the SQLite repository is closed or not initialized")
            try:
                return work(connection)
            except sqlite3.Error as error:
                raise StorageError(f"SQLite operation failed ({type(error).__name__})") from error

        return await self._dispatch(serialized)

    @override
    async def get(self, kind: str, scope: str, record_id: str) -> StoredRecord | None:
        def work(connection: sqlite3.Connection) -> StoredRecord | None:
            row = connection.execute(
                "SELECT kind, scope, id, revision, digest, data FROM records "
                "WHERE kind = ? AND scope = ? AND id = ?",
                (kind, scope, record_id),
            ).fetchone()
            return None if row is None else _row(row)

        return await self._run(work)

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
        if field is None:
            sql = (
                "SELECT kind, scope, id, revision, digest, data FROM records "
                "WHERE kind = ? AND scope = ? ORDER BY id"
            )
            params: tuple[object, ...] = (kind, scope)
        else:
            sql = (
                "SELECT r.kind, r.scope, r.id, r.revision, r.digest, r.data FROM records r "
                "JOIN record_index i ON i.kind = r.kind AND i.scope = r.scope AND i.id = r.id "
                "WHERE r.kind = ? AND r.scope = ? AND i.field = ? AND i.value = ? ORDER BY r.id"
            )
            params = (kind, scope, field, value)
        if limit is not None:
            sql += " LIMIT ?"
            params = (*params, max(0, limit))

        def work(connection: sqlite3.Connection) -> list[StoredRecord]:
            return [_row(row) for row in connection.execute(sql, params)]

        return await self._run(work)

    @override
    async def find_any(
        self, kind: str, scope: str, *, field: str, values: Sequence[str]
    ) -> list[StoredRecord]:
        wanted = sorted(set(values))

        def lookup(connection: sqlite3.Connection) -> list[StoredRecord]:
            found: dict[str, StoredRecord] = {}
            for start in range(0, len(wanted), _BATCH):
                chunk = wanted[start : start + _BATCH]
                marks = ", ".join("?" * len(chunk))
                # Only "?" placeholders are interpolated; every value is bound.
                query = f"{_SELECT_ANY} AND i.value IN ({marks})"
                rows = connection.execute(query, (kind, scope, field, *chunk))
                for row in rows:
                    record = _row(row)
                    found[record.id] = record
            return [found[key] for key in sorted(found)]

        def work(connection: sqlite3.Connection) -> list[StoredRecord]:
            if len(wanted) <= _BATCH:
                return lookup(connection)
            with _transaction(connection, "BEGIN"):
                return lookup(connection)

        return await self._run(work)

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
        # Served by the record_index primary key (kind, scope, field, value, id).
        sql = (
            "SELECT r.kind, r.scope, r.id, r.revision, r.digest, r.data FROM record_index i "
            "JOIN records r ON r.kind = i.kind AND r.scope = i.scope AND r.id = i.id "
            "WHERE i.kind = ? AND i.scope = ? AND i.field = ?"
        )
        params: tuple[object, ...] = (kind, scope, field)
        if lower is not None:
            sql += " AND i.value >= ?"
            params = (*params, lower)
        if below is not None:
            sql += " AND (i.value, i.id) < (?, ?)"
            params = (*params, *below)
        sql += " ORDER BY i.value DESC, i.id DESC LIMIT ?"
        params = (*params, max(0, limit))

        def work(connection: sqlite3.Connection) -> list[StoredRecord]:
            return [_row(row) for row in connection.execute(sql, params)]

        return await self._run(work)

    @override
    async def scopes(self, kind: str) -> list[str]:
        def work(connection: sqlite3.Connection) -> list[str]:
            rows = connection.execute(
                "SELECT DISTINCT scope FROM records WHERE kind = ? ORDER BY scope", (kind,)
            )
            return [row[0] for row in rows]

        return await self._run(work)

    @override
    async def commit(self, operations: Sequence[Operation]) -> None:
        def work(connection: sqlite3.Connection) -> None:
            with _transaction(connection, "BEGIN IMMEDIATE"):
                for operation in operations:
                    _apply(connection, operation)
            if self._erase_pending or any(isinstance(op, Delete) for op in operations):
                self._clear_deleted_rows(connection)

        try:
            await self._run(work)
        except _ConflictError as conflict:
            raise ConflictError(str(conflict)) from None

    def _clear_deleted_rows(self, connection: sqlite3.Connection) -> None:
        self._erase_pending = True
        try:
            self._erase_pending = not _erase_log(connection)
        except sqlite3.Error as error:
            logger.warning(
                "SQLite could not clear deleted rows; will retry (%s)", type(error).__name__
            )
        else:
            if self._erase_pending:
                logger.warning("write-ahead log is in use; clearing deleted rows later")


@contextmanager
def _transaction(connection: sqlite3.Connection, begin: str) -> Generator[None]:
    connection.execute(begin)
    try:
        yield
        connection.execute("COMMIT")
    except BaseException:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise


def _migrate(connection: sqlite3.Connection) -> None:
    with _transaction(connection, "BEGIN IMMEDIATE"):
        objects = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*'"
            )
        }
        if "schema_migrations" not in objects:
            if objects:
                raise StorageError("the file is not a LearnWeave database")
            connection.execute(
                "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
        applied = {row[0] for row in connection.execute("SELECT version FROM schema_migrations")}
        if applied and max(applied) > SCHEMA_VERSION:
            raise StorageError("the database was written by a newer LearnWeave release")
        if applied != {version for version, _ in _MIGRATIONS[: len(applied)]} or (
            applied and not {"records", "record_index"} <= objects
        ):
            raise StorageError("the LearnWeave database has an inconsistent schema")
        for version, script in _MIGRATIONS[len(applied) :]:
            for statement in filter(str.strip, script.split(";")):
                connection.execute(statement)
            connection.execute(
                "INSERT INTO schema_migrations VALUES (?, ?)",
                (version, datetime.now(UTC).isoformat()),
            )


def _enable_wal(connection: sqlite3.Connection) -> None:
    deadline = time.monotonic() + _BUSY_TIMEOUT
    while True:
        try:
            (mode,) = connection.execute("PRAGMA journal_mode=WAL").fetchone()
        except sqlite3.OperationalError as error:
            # Switching journal modes can fail immediately despite the connection's busy timeout.
            if error.sqlite_errorcode != sqlite3.SQLITE_BUSY or time.monotonic() >= deadline:
                raise
            time.sleep(0.01)
        else:
            if str(mode).lower() != "wal":
                raise StorageError(f"SQLite could not enable write-ahead logging (mode {mode})")
            return


def _erase_log(connection: sqlite3.Connection) -> bool:
    """Move committed pages into the database and empty the write-ahead log.

    The log still holds earlier images of deleted rows until it is reset.
    Returns whether it was reset; a concurrent reader can prevent it.
    """
    (busy, _, _) = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    return not busy


def _create_private(path: Path) -> None:
    """Create an empty database file readable by its owner only, if missing."""
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return
    os.close(descriptor)


def _row(row: tuple[str, str, str, int, str, str]) -> StoredRecord:
    try:
        record = StoredRecord(
            kind=row[0],
            scope=row[1],
            id=row[2],
            revision=row[3],
            digest=row[4],
            data=json.loads(row[5]),
        )
        matches_digest = record.digest == digest_of(record.data)
    except (TypeError, ValueError, RecursionError):
        raise StorageError("SQLite record has invalid stored data") from None
    if not matches_digest:
        raise StorageError("SQLite record digest does not match its data")
    return record


def _apply(connection: sqlite3.Connection, operation: Operation) -> None:
    key = (operation.kind, operation.scope, operation.id)
    if isinstance(operation, Delete):
        connection.execute("DELETE FROM records WHERE kind = ? AND scope = ? AND id = ?", key)
        return
    digest = digest_of(operation.data)
    current = connection.execute(
        "SELECT kind, scope, id, revision, digest, data FROM records "
        "WHERE kind = ? AND scope = ? AND id = ?",
        key,
    ).fetchone()
    stored = None if current is None else _row(current)
    if isinstance(operation, Insert):
        if stored is not None:
            if stored.digest != digest:
                raise _ConflictError(f"{operation.kind} {operation.id} already exists")
            return
        revision = 1
    else:
        found = 0 if stored is None else stored.revision
        if found != operation.expected_revision:
            raise _ConflictError(f"{operation.kind} {operation.id} changed concurrently")
        revision = found + 1
    connection.execute(
        "INSERT INTO records (kind, scope, id, revision, digest, data) VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (kind, scope, id) DO UPDATE SET "
        "revision = excluded.revision, digest = excluded.digest, data = excluded.data",
        (*key, revision, digest, json.dumps(operation.data, separators=(",", ":"))),
    )
    connection.execute("DELETE FROM record_index WHERE kind = ? AND scope = ? AND id = ?", key)
    connection.executemany(
        "INSERT INTO record_index (kind, scope, field, value, id) VALUES (?, ?, ?, ?, ?)",
        [
            (operation.kind, operation.scope, field, value, operation.id)
            for field, values in operation.index.items()
            for value in dict.fromkeys(values)
        ],
    )
