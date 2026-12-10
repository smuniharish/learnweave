"""Durable SQLite repository built on the standard library."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import threading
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
    from collections.abc import Callable, Sequence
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
)
SCHEMA_VERSION = _MIGRATIONS[-1][0]
_SELECT_ANY = (
    "SELECT DISTINCT r.kind, r.scope, r.id, r.revision, r.digest, r.data "
    "FROM records r JOIN record_index i "
    "ON i.kind = r.kind AND i.scope = r.scope AND i.id = r.id "
    "WHERE r.kind = ? AND r.scope = ? AND i.field = ?"
)
_BATCH = 500
"""Index values per ``IN`` query, well below SQLite's bound-parameter limit."""
"""Schema version this release writes."""

logger = logging.getLogger("learnweave")


class _ConflictError(Exception):
    pass


class SQLiteRepository(Repository):
    """Repository persisted in one SQLite database file.

    Uses write-ahead logging with ``synchronous=FULL``, foreign keys and
    ``BEGIN IMMEDIATE`` transactions; every `commit` batch is one transaction. Calls run in a
    worker thread and are serialized, which keeps the event loop responsive;
    a call whose caller is cancelled still finishes, or rolls back, before
    the next call starts. Schema changes are applied by numbered migrations
    recorded in ``schema_migrations``.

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
        self._mutex = threading.Lock()
        self._erase_pending = False

    @property
    @override
    def durability(self) -> Durability:
        return Durability.DURABLE

    @override
    async def initialize(self) -> None:
        async with self._lock:
            await asyncio.to_thread(self._open)

    def _open(self) -> None:
        with self._mutex:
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
        connection = sqlite3.connect(self._path, check_same_thread=False, isolation_level=None)
        try:
            (mode,) = connection.execute("PRAGMA journal_mode=WAL").fetchone()
            if str(mode).lower() != "wal":
                raise StorageError(f"SQLite could not enable write-ahead logging (mode {mode})")
            connection.execute("PRAGMA synchronous=FULL")
            # Deleted and overwritten rows are zeroed instead of lingering in free pages.
            connection.execute("PRAGMA secure_delete=ON")
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=5000")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations "
                "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            applied = _applied(connection)
            if applied and max(applied) > SCHEMA_VERSION:
                raise StorageError("the database was written by a newer LearnWeave release")
            for version, script in _MIGRATIONS:
                if version in applied:
                    continue
                connection.execute("BEGIN IMMEDIATE")
                if version in _applied(connection):
                    # Another process applied it after the check above.
                    connection.execute("COMMIT")
                    continue
                for statement in filter(str.strip, script.split(";")):
                    connection.execute(statement)
                connection.execute(
                    "INSERT INTO schema_migrations VALUES (?, ?)",
                    (version, datetime.now(UTC).isoformat()),
                )
                connection.execute("COMMIT")
        except BaseException:
            connection.close()
            raise
        return connection

    @override
    async def close(self) -> None:
        async with self._lock:
            await asyncio.to_thread(self._close)

    def _close(self) -> None:
        with self._mutex:
            if self._connection is not None:
                if self._erase_pending:
                    # Best effort: SQLite also checkpoints the log when the last connection closes.
                    self._erase_pending = not _erase_log(self._connection)
                self._connection.close()
                self._connection = None

    async def _run[T](self, work: Callable[[sqlite3.Connection], T]) -> T:
        if self._connection is None:
            raise ClosedError("the SQLite repository is not initialized")
        async with self._lock:
            return await asyncio.to_thread(self._serialized, work)

    def _serialized[T](self, work: Callable[[sqlite3.Connection], T]) -> T:
        with self._mutex:
            connection = self._connection
            if connection is None:
                raise ClosedError("the SQLite repository is closed")
            try:
                return work(connection)
            except sqlite3.Error as error:
                raise StorageError(f"SQLite operation failed ({type(error).__name__})") from error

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
            params = (*params, limit)

        def work(connection: sqlite3.Connection) -> list[StoredRecord]:
            return [_row(row) for row in connection.execute(sql, params)]

        return await self._run(work)

    @override
    async def find_any(
        self, kind: str, scope: str, *, field: str, values: Sequence[str]
    ) -> list[StoredRecord]:
        wanted = sorted(set(values))

        def work(connection: sqlite3.Connection) -> list[StoredRecord]:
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
            sql += " AND (i.value < ? OR (i.value = ? AND i.id < ?))"
            params = (*params, below[0], below[0], below[1])
        sql += " ORDER BY i.value DESC, i.id DESC LIMIT ?"
        params = (*params, limit)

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
            connection.execute("BEGIN IMMEDIATE")
            try:
                for operation in operations:
                    _apply(connection, operation)
                connection.execute("COMMIT")
            except BaseException:
                connection.rollback()
                raise
            if self._erase_pending or any(isinstance(op, Delete) for op in operations):
                self._erase_pending = not _erase_log(connection)
                if self._erase_pending:
                    logger.warning("write-ahead log is in use; clearing deleted rows later")

        try:
            await self._run(work)
        except _ConflictError as conflict:
            raise ConflictError(str(conflict)) from None


def _applied(connection: sqlite3.Connection) -> set[int]:
    return {row[0] for row in connection.execute("SELECT version FROM schema_migrations")}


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
    return StoredRecord(
        kind=row[0],
        scope=row[1],
        id=row[2],
        revision=row[3],
        digest=row[4],
        data=json.loads(row[5]),
    )


def _apply(connection: sqlite3.Connection, operation: Operation) -> None:
    key = (operation.kind, operation.scope, operation.id)
    if isinstance(operation, Delete):
        connection.execute("DELETE FROM records WHERE kind = ? AND scope = ? AND id = ?", key)
        return
    digest = digest_of(operation.data)
    current = connection.execute(
        "SELECT revision, digest FROM records WHERE kind = ? AND scope = ? AND id = ?", key
    ).fetchone()
    if isinstance(operation, Insert):
        if current is not None:
            if current[1] != digest:
                raise _ConflictError(f"{operation.kind} {operation.id} already exists")
            return
        revision = 1
    else:
        found = 0 if current is None else current[0]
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
            for value in values
        ],
    )
