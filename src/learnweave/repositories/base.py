"""Authoritative storage boundary.

The repository stores JSON records addressed by ``(kind, scope, id)``. It
offers exactly what the domain needs: point reads, lookups through declared
index values, and atomic batches of idempotent inserts, revision-checked
puts and deletes. Scope is part of every key, so a record is invisible from
any other scope.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Any, ClassVar, Literal

from pydantic import Field, JsonValue, ValidationError

from learnweave.core.models import FrozenModel, Scope, fingerprint
from learnweave.errors import ClosedError, ConflictError, StorageError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from types import TracebackType

IndexValues = dict[str, tuple[str, ...]]

SOURCE_KINDS = frozenset({"experience", "observation", "outcome"})
"""Record kinds whose changes advance a scope's source clock."""
SOURCE_CLOCK_KIND = "source_clock"
"""Kind of the per-scope record whose revision counts committed source changes."""
_SOURCE_CLOCK_ID = "source"
_CLOCK_ATTEMPTS = 16


class Durability(StrEnum):
    """Whether a repository keeps committed records across process restarts.

    Production deployments require `DURABLE`; `UNKNOWN` fails closed.
    """

    DURABLE = "durable"
    """Committed batches survive a process or host restart."""
    EPHEMERAL = "ephemeral"
    """Records are lost when the process ends."""
    UNKNOWN = "unknown"
    """The repository has not declared its durability."""


class StoredRecord(FrozenModel):
    """One record as held by a repository.

    Attributes:
        kind: Record kind, such as ``experience``.
        scope: Scope key.
        id: Identifier unique within kind and scope.
        revision: Incremented by every successful put; ``1`` after creation.
        digest: Content fingerprint used for idempotent inserts.
        data: JSON content.
    """

    kind: str
    scope: str
    id: str
    revision: Annotated[int, Field(ge=1)]
    digest: str
    data: dict[str, JsonValue]


class Insert(FrozenModel):
    """Create an immutable record; repeating it with identical data is a no-op.

    Raises `ConflictError` on commit when the id exists with different data.
    """

    op: Literal["insert"] = "insert"
    kind: str
    scope: str
    id: str
    data: dict[str, JsonValue]
    index: IndexValues = Field(default_factory=dict)


class Put(FrozenModel):
    """Create or replace a mutable record under optimistic concurrency control.

    Attributes:
        expected_revision: ``0`` requires that the record does not exist; a
            positive value requires that it currently has that revision.
    """

    op: Literal["put"] = "put"
    kind: str
    scope: str
    id: str
    data: dict[str, JsonValue]
    index: IndexValues = Field(default_factory=dict)
    expected_revision: Annotated[int, Field(ge=0)]


class Delete(FrozenModel):
    """Delete a record and its index entries; deleting a missing record is a no-op."""

    op: Literal["delete"] = "delete"
    kind: str
    scope: str
    id: str


Operation = Insert | Put | Delete


def digest_of(data: dict[str, JsonValue]) -> str:
    """Return the content fingerprint used for idempotent inserts."""
    return fingerprint(data)


class Repository(ABC):
    """Durable, transactional record storage.

    Implementations must honour this contract, which the bundled SQLite and
    in-memory repositories share:

    * every batch passed to `commit` is atomic: either all operations take
      effect or none does; cancellation after dispatch may leave the outcome
      unknown to the caller, but cannot leave a partially applied batch;
    * operations of a batch apply in order, so a put may expect the revision
      an earlier put of the same batch produced;
    * a put whose expected revision differs from the stored one, or an insert
      that reuses an id for different data, raises `ConflictError`;
    * inserting identical data again is a no-op, so retries are safe;
    * `initialize` and `close` are idempotent, and operations on a closed
      repository raise `ClosedError`;
    * storage failures raise `StorageError` rather than driver exceptions.

    A repository declares whether it persists committed records through
    `durability`. The default is `Durability.UNKNOWN`, which production
    deployments reject, so a custom repository backed by durable storage must
    override it explicitly.
    """

    @property
    def durability(self) -> Durability:
        """Return whether committed records survive a process restart."""
        return Durability.UNKNOWN

    async def __aenter__(self) -> Repository:
        await self.initialize()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def initialize(self) -> None:  # noqa: B027 - optional hook
        """Prepare the repository, applying migrations where needed; idempotent."""

    async def close(self) -> None:  # noqa: B027 - optional hook
        """Release resources; idempotent."""

    @abstractmethod
    async def get(self, kind: str, scope: str, record_id: str) -> StoredRecord | None:
        """Return one record, or ``None`` if it does not exist in ``scope``."""

    @abstractmethod
    async def find(
        self,
        kind: str,
        scope: str,
        *,
        field: str | None = None,
        value: str | None = None,
        limit: int | None = None,
    ) -> list[StoredRecord]:
        """Return records of ``kind`` in ``scope``, optionally with an index value.

        Results are ordered by identifier. A nonpositive ``limit`` returns no records.
        """

    @abstractmethod
    async def find_any(
        self, kind: str, scope: str, *, field: str, values: Sequence[str]
    ) -> list[StoredRecord]:
        """Return records of ``kind`` having any of ``values`` for index ``field``.

        Each record appears once; results are ordered by identifier.
        """

    @abstractmethod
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
        """Return at most ``limit`` records ordered by (``field`` value, id), descending.

        A nonpositive ``limit`` returns no records. Only index entries for
        ``field`` with values at least ``lower`` and pairs strictly below
        ``below`` are returned. Use a single-valued field to walk records
        without repeats, passing the last (value, id) as the next cursor.
        """

    @abstractmethod
    async def commit(self, operations: Sequence[Operation]) -> None:
        """Apply ``operations`` atomically.

        Raises:
            ConflictError: An insert reused an id for different data, or a put
                found an unexpected revision. Nothing was written.
        """

    @abstractmethod
    async def scopes(self, kind: str) -> list[str]:
        """Return the scope keys holding at least one record of ``kind``."""


class Record(FrozenModel):
    """Base for domain records persisted through `Store`.

    Subclasses declare ``KIND`` and may override `index_values`.
    """

    KIND: ClassVar[str]
    id: str
    scope: Scope

    def index_values(self) -> IndexValues:
        """Return the index values this record can be found by."""
        return {}


class Store:
    """Typed access to a `Repository` for `Record` models.

    Once sealed, every read and commit raises `ClosedError`, so no operation
    can reach storage while its owner is closing or after it closed.
    """

    def __init__(self, repository: Repository, *, ready: bool = True) -> None:
        self.repository = repository
        self._ready = ready
        self._sealed = False

    def mark_ready(self) -> None:
        """Admit operations after owner initialization succeeds."""
        self._ready = True

    def seal(self) -> None:
        """Reject every later read and commit."""
        self._sealed = True

    def require_open(self) -> None:
        """Raise `ClosedError` if the store is not ready or was sealed."""
        if self._sealed:
            raise ClosedError("this LearnWeave instance is closed")
        if not self._ready:
            raise ClosedError("this LearnWeave instance has not started")

    @staticmethod
    def _data(record: Record) -> dict[str, JsonValue]:
        return record.model_dump(mode="json")

    @staticmethod
    def _decode[R: Record](
        model: type[R], stored: StoredRecord, scope: Scope, record_id: str | None = None
    ) -> R:
        if (
            stored.kind != model.KIND
            or stored.scope != scope.key
            or (record_id is not None and stored.id != record_id)
        ):
            raise StorageError("repository returned a record outside the requested identity")
        try:
            record = model.model_validate(stored.data)
        except ValidationError:
            raise StorageError("stored record has invalid domain data") from None
        if record.id != stored.id or record.scope.key != stored.scope:
            raise StorageError("stored record identity does not match its key")
        return record

    async def get[R: Record](self, model: type[R], scope: Scope, record_id: str) -> R | None:
        """Return one record or ``None``."""
        self.require_open()
        stored = await self.repository.get(model.KIND, scope.key, record_id)
        return None if stored is None else self._decode(model, stored, scope, record_id)

    async def get_with_revision[R: Record](
        self, model: type[R], scope: Scope, record_id: str
    ) -> tuple[R, int] | None:
        """Return one record with its revision, or ``None``."""
        self.require_open()
        stored = await self.repository.get(model.KIND, scope.key, record_id)
        if stored is None:
            return None
        return self._decode(model, stored, scope, record_id), stored.revision

    async def find[R: Record](
        self,
        model: type[R],
        scope: Scope,
        *,
        field: str | None = None,
        value: str | None = None,
        limit: int | None = None,
    ) -> list[R]:
        """Return records of ``model`` in ``scope``, optionally by index value."""
        self.require_open()
        stored = await self.repository.find(
            model.KIND, scope.key, field=field, value=value, limit=limit
        )
        return [self._decode(model, item, scope) for item in stored]

    async def find_any[R: Record](
        self, model: type[R], scope: Scope, *, field: str, values: Sequence[str]
    ) -> list[R]:
        """Return records of ``model`` having any of ``values`` for index ``field``."""
        self.require_open()
        if not values:
            return []
        stored = await self.repository.find_any(model.KIND, scope.key, field=field, values=values)
        return [self._decode(model, item, scope) for item in stored]

    async def page[R: Record](
        self,
        model: type[R],
        scope: Scope,
        *,
        field: str,
        limit: int,
        lower: str | None = None,
        below: tuple[str, str] | None = None,
    ) -> list[R]:
        """Return one page of records, newest ``field`` value first; see `Repository.page`."""
        self.require_open()
        stored = await self.repository.page(
            model.KIND, scope.key, field=field, limit=limit, lower=lower, below=below
        )
        return [self._decode(model, item, scope) for item in stored]

    @classmethod
    def insert(cls, record: Record) -> Insert:
        """Return an idempotent insert of an immutable record."""
        return Insert(
            kind=record.KIND,
            scope=record.scope.key,
            id=record.id,
            data=cls._data(record),
            index=record.index_values(),
        )

    @classmethod
    def put(cls, record: Record, *, expected_revision: int) -> Put:
        """Return a revision-checked put of a mutable record."""
        return Put(
            kind=record.KIND,
            scope=record.scope.key,
            id=record.id,
            data=cls._data(record),
            index=record.index_values(),
            expected_revision=expected_revision,
        )

    @staticmethod
    def delete(model: type[Record], scope: Scope, record_id: str) -> Delete:
        """Return a delete operation."""
        return Delete(kind=model.KIND, scope=scope.key, id=record_id)

    async def source_revision(self, scope: Scope) -> int:
        """Return the scope's source clock, which every committed source change advances.

        A reader that derives state from the source history passes the value it
        read before reading to `commit` as ``source_guard``, so its result is
        written only if no experience, observation or outcome changed meanwhile.
        """
        self.require_open()
        return await self._clock(scope.key)

    async def _clock(self, scope_key: str) -> int:
        stored = await self.repository.get(SOURCE_CLOCK_KIND, scope_key, _SOURCE_CLOCK_ID)
        return 0 if stored is None else stored.revision

    async def commit(
        self, operations: Sequence[Operation], *, source_guard: tuple[Scope, int] | None = None
    ) -> None:
        """Apply ``operations`` atomically.

        A batch that changes source records advances the source clock of their
        scopes in the same transaction; when only a concurrent source change
        moved the clock, the batch is retried. With ``source_guard`` as
        ``(scope, revision)``, the batch also requires that scope's clock to
        still be ``revision`` and raises `ConflictError` otherwise, without
        retrying, so state derived from a read of the source history is never
        written after that history changed.
        """
        self.require_open()
        if not operations:
            return
        guarded = None if source_guard is None else source_guard[0].key
        scopes = sorted(
            {op.scope for op in operations if op.kind in SOURCE_KINDS}
            | ({guarded} if guarded is not None else set())
        )
        if not scopes:
            await self.repository.commit(operations)
            return
        for _ in range(_CLOCK_ATTEMPTS):
            observed = {}
            for key in scopes:
                observed[key] = (
                    source_guard[1]
                    if source_guard is not None and key == guarded
                    else await self._clock(key)
                )
            ticks = [
                Put(
                    kind=SOURCE_CLOCK_KIND,
                    scope=key,
                    id=_SOURCE_CLOCK_ID,
                    data={"scope": key},
                    expected_revision=revision,
                )
                for key, revision in observed.items()
            ]
            try:
                await self.repository.commit([*operations, *ticks])
            except ConflictError:
                if guarded is not None:
                    raise
                if [await self._clock(key) for key in scopes] == list(observed.values()):
                    raise
                continue
            return
        raise ConflictError("source records kept changing concurrently; retry")


def index_of(**values: Any) -> IndexValues:
    """Build index values, dropping ``None`` and normalizing to string tuples."""
    result: IndexValues = {}
    for name, value in values.items():
        if value is None:
            continue
        items = value if isinstance(value, list | tuple | set | frozenset) else (value,)
        normalized = tuple(sorted({str(item) for item in items if item is not None}))
        if normalized:
            result[name] = normalized
    return result
