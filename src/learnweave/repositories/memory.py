"""In-memory repository for tests, examples and short-lived processes."""

from __future__ import annotations

import asyncio
from heapq import nlargest
from operator import itemgetter
from typing import TYPE_CHECKING, override

from learnweave.errors import ClosedError, ConflictError
from learnweave.repositories.base import (
    Delete,
    Durability,
    Insert,
    Repository,
    StoredRecord,
    digest_of,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from learnweave.repositories.base import IndexValues, Operation

_Key = tuple[str, str, str]


class InMemoryRepository(Repository):
    """Process-local repository with the same semantics as the SQLite repository.

    State is lost when the process ends. After `close`, operations raise
    `ClosedError` until `initialize` is called again; the records are kept.
    """

    def __init__(self) -> None:
        self._records: dict[_Key, StoredRecord] = {}
        self._index: dict[_Key, IndexValues] = {}
        self._lock = asyncio.Lock()
        self._closed = False

    @property
    @override
    def durability(self) -> Durability:
        return Durability.EPHEMERAL

    @override
    async def initialize(self) -> None:
        self._closed = False

    @override
    async def close(self) -> None:
        self._closed = True

    def _require_open(self) -> None:
        if self._closed:
            raise ClosedError("the in-memory repository is closed")

    @override
    async def get(self, kind: str, scope: str, record_id: str) -> StoredRecord | None:
        self._require_open()
        record = self._records.get((kind, scope, record_id))
        return None if record is None else record.model_copy(deep=True)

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
        self._require_open()
        if limit is not None and limit <= 0:
            return []
        matches = [
            record
            for key, record in self._records.items()
            if key[0] == kind
            and key[1] == scope
            and (field is None or value in self._index[key].get(field, ()))
        ]
        matches.sort(key=lambda record: record.id)
        return [record.model_copy(deep=True) for record in matches[:limit]]

    @override
    async def find_any(
        self, kind: str, scope: str, *, field: str, values: Sequence[str]
    ) -> list[StoredRecord]:
        self._require_open()
        wanted = set(values)
        matches = [
            record
            for key, record in self._records.items()
            if key[0] == kind and key[1] == scope and wanted & set(self._index[key].get(field, ()))
        ]
        matches.sort(key=lambda record: record.id)
        return [record.model_copy(deep=True) for record in matches]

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
        self._require_open()
        if limit <= 0:
            return []
        entries = (
            ((value, key[2]), record)
            for key, record in self._records.items()
            if key[0] == kind and key[1] == scope
            for value in self._index[key].get(field, ())
            if (lower is None or value >= lower) and (below is None or (value, key[2]) < below)
        )
        return [
            record.model_copy(deep=True) for _, record in nlargest(limit, entries, itemgetter(0))
        ]

    @override
    async def scopes(self, kind: str) -> list[str]:
        self._require_open()
        return sorted({key[1] for key in self._records if key[0] == kind})

    @override
    async def commit(self, operations: Sequence[Operation]) -> None:
        async with self._lock:
            self._require_open()
            records, index = dict(self._records), dict(self._index)
            for operation in operations:
                key = (operation.kind, operation.scope, operation.id)
                current = records.get(key)
                if isinstance(operation, Delete):
                    records.pop(key, None)
                    index.pop(key, None)
                    continue
                digest = digest_of(operation.data)
                if isinstance(operation, Insert):
                    if current is not None:
                        if current.digest != digest:
                            raise ConflictError(f"{operation.kind} {operation.id} already exists")
                        continue
                    revision = 1
                else:
                    found = 0 if current is None else current.revision
                    if found != operation.expected_revision:
                        raise ConflictError(f"{operation.kind} {operation.id} changed concurrently")
                    revision = found + 1
                records[key] = StoredRecord(
                    kind=operation.kind,
                    scope=operation.scope,
                    id=operation.id,
                    revision=revision,
                    digest=digest,
                    data=operation.data,
                )
                index[key] = {
                    field: tuple(dict.fromkeys(values)) for field, values in operation.index.items()
                }
            self._records, self._index = records, index
