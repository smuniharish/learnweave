"""Template: a custom LearnWeave storage backend.

Copy this file, rename the class and replace the dictionaries with your
database. Each method's comment names the statement a SQL backend would run.
Check it with ``python scripts/check_repository.py your_module:factory``.

The contract, in short:

* Records are addressed by ``(kind, scope, id)``; a scope never sees another's.
* ``commit`` applies a batch atomically and in order, or not at all.
* ``Insert`` with identical data is a no-op; with different data it raises
  `ConflictError`.
* ``Put`` checks ``expected_revision`` (``0`` means "must not exist"), raises
  `ConflictError` on a mismatch, and sets revision 1, 2, 3, ...
* ``Delete`` of a missing record is a no-op and removes its index entries.
* After ``close``, every operation raises `ClosedError`.
* Wrap driver failures in `StorageError`. Never swallow them.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import TYPE_CHECKING, override

from learnweave import ClosedError, ConflictError
from learnweave.repositories import Delete, Durability, Insert, Put, Repository, StoredRecord

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pydantic import JsonValue

Key = tuple[str, str, str]  # (kind, scope, id): the primary key
Index = dict[str, tuple[str, ...]]  # field -> values, one row per value in SQL


def digest(data: dict[str, JsonValue]) -> str:
    """Fingerprint used to tell an identical re-insert from a conflicting one."""
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


class DictRepository(Repository):
    """Reference shape for a backend: one record table and one index table."""

    def __init__(self) -> None:
        self._records: dict[Key, StoredRecord] = {}  # records(kind, scope, id, revision, ...)
        self._index: dict[Key, Index] = {}  # record_index(kind, scope, id, field, value)
        self._lock = asyncio.Lock()
        self._closed = False

    @property
    @override
    def durability(self) -> Durability:
        # Declare DURABLE only if a committed batch survives a crash or restart.
        # Production deployments refuse anything else.
        return Durability.EPHEMERAL

    @override
    async def initialize(self) -> None:
        # CREATE TABLE IF NOT EXISTS ...; must be safe to call more than once.
        self._closed = False

    @override
    async def close(self) -> None:
        # Close the pool; must be safe to call more than once.
        self._closed = True

    def _open(self) -> None:
        if self._closed:
            raise ClosedError("the repository is closed")

    @override
    async def get(self, kind: str, scope: str, record_id: str) -> StoredRecord | None:
        # SELECT * FROM records WHERE kind = ? AND scope = ? AND id = ?
        self._open()
        return self._records.get((kind, scope, record_id))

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
        # SELECT r.* FROM records r [JOIN record_index i ON ... AND i.field = ? AND i.value = ?]
        # WHERE r.kind = ? AND r.scope = ? ORDER BY r.id [LIMIT ?]
        self._open()
        found = [
            record
            for key, record in self._records.items()
            if key[:2] == (kind, scope)
            and (field is None or value in self._index[key].get(field, ()))
        ]
        found.sort(key=lambda record: record.id)
        return found if limit is None else found[:limit]

    @override
    async def find_any(
        self, kind: str, scope: str, *, field: str, values: Sequence[str]
    ) -> list[StoredRecord]:
        # SELECT DISTINCT r.* ... WHERE i.field = ? AND i.value IN (...) ORDER BY r.id
        self._open()
        wanted = set(values)
        found = [
            record
            for key, record in self._records.items()
            if key[:2] == (kind, scope) and wanted & set(self._index[key].get(field, ()))
        ]
        found.sort(key=lambda record: record.id)
        return found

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
        # SELECT r.* ... WHERE i.field = ? [AND i.value >= ?] [AND (i.value, r.id) < (?, ?)]
        # ORDER BY i.value DESC, r.id DESC LIMIT ?
        self._open()
        entries = [
            ((value, key[2]), record)
            for key, record in self._records.items()
            if key[:2] == (kind, scope)
            for value in self._index[key].get(field, ())
            if (lower is None or value >= lower) and (below is None or (value, key[2]) < below)
        ]
        entries.sort(key=lambda entry: entry[0], reverse=True)
        return [record for _, record in entries[:limit]]

    @override
    async def scopes(self, kind: str) -> list[str]:
        # SELECT DISTINCT scope FROM records WHERE kind = ? ORDER BY scope
        self._open()
        return sorted({key[1] for key in self._records if key[0] == kind})

    @override
    async def commit(self, operations: Sequence[Insert | Put | Delete]) -> None:
        # BEGIN; ...one statement per operation...; COMMIT (ROLLBACK on any error).
        async with self._lock:
            self._open()
            records, index = dict(self._records), dict(self._index)  # the transaction
            for operation in operations:
                key = (operation.kind, operation.scope, operation.id)
                current = records.get(key)
                if isinstance(operation, Delete):
                    records.pop(key, None)  # DELETE FROM records ... (and record_index)
                    index.pop(key, None)
                    continue
                fingerprint = digest(operation.data)
                if isinstance(operation, Insert):
                    if current is not None:
                        if current.digest != fingerprint:
                            raise ConflictError(f"{operation.kind} {operation.id} already exists")
                        continue
                    revision = 1
                else:
                    # UPDATE ... WHERE revision = expected_revision; 0 rows means a conflict.
                    found = 0 if current is None else current.revision
                    if found != operation.expected_revision:
                        raise ConflictError(f"{operation.kind} {operation.id} changed concurrently")
                    revision = found + 1
                records[key] = StoredRecord(
                    kind=operation.kind,
                    scope=operation.scope,
                    id=operation.id,
                    revision=revision,
                    digest=fingerprint,
                    data=operation.data,
                )
                index[key] = operation.index  # replace every index row of this record
            self._records, self._index = records, index  # COMMIT


def factory() -> DictRepository:
    """Entry point for ``check_repository.py repository_template:factory``."""
    return DictRepository()
