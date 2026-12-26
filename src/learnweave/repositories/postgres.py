"""Optional PostgreSQL storage for shared authoritative records."""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, override

from psycopg import AsyncConnection, Error, sql
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool, PoolClosed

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
    from collections.abc import AsyncGenerator, Sequence

    from learnweave.repositories.base import Operation

__all__ = ["PostgreSQLRepository"]

_SCHEMA = re.compile(r"[a-z][a-z0-9_]{0,62}")
_MIGRATIONS = (
    (
        """CREATE TABLE records (
               kind text COLLATE "C" NOT NULL, scope text COLLATE "C" NOT NULL,
               id text COLLATE "C" NOT NULL, revision bigint NOT NULL CHECK (revision > 0),
               digest text NOT NULL, data text NOT NULL, PRIMARY KEY (kind, scope, id)
           )""",
        """CREATE TABLE record_index (
               kind text COLLATE "C" NOT NULL, scope text COLLATE "C" NOT NULL,
               field text COLLATE "C" NOT NULL, value text COLLATE "C" NOT NULL,
               id text COLLATE "C" NOT NULL, PRIMARY KEY (kind, scope, field, value, id),
               FOREIGN KEY (kind, scope, id) REFERENCES records ON DELETE CASCADE
           )""",
        "CREATE INDEX record_index_by_record ON record_index (kind, scope, id)",
    ),
    (
        "INSERT INTO record_index (kind, scope, field, value, id) "
        "SELECT kind, scope, 'key', id, id FROM records WHERE kind = 'knowledge_artifact' "
        "ON CONFLICT DO NOTHING",
    ),
)
_RECORDS = "SELECT kind, scope, id, revision, digest, data FROM records"
_JOIN = (
    "SELECT r.kind, r.scope, r.id, r.revision, r.digest, r.data FROM record_index i "
    "JOIN records r USING (kind, scope, id)"
)


def _decode(row: DictRow) -> StoredRecord:
    try:
        record = StoredRecord.model_validate({**row, "data": json.loads(row["data"])})
        valid = record.digest == digest_of(record.data)
    except (TypeError, ValueError, RecursionError):
        raise StorageError("PostgreSQL record has invalid stored data") from None
    if not valid:
        raise StorageError("PostgreSQL record digest does not match its data")
    return record


class PostgreSQLRepository(Repository):
    """Share records across hosts using a bounded pool and a dedicated schema.

    Create and use this repository on one asyncio event loop per process.
    The DSN is host-owned configuration; do not put credentials in requests.
    """

    def __init__(
        self, dsn: str, *, schema: str = "learnweave", max_connections: int = 5, timeout: float = 10
    ) -> None:
        if not _SCHEMA.fullmatch(schema) or schema.startswith("pg_") or schema == "public":
            raise ValueError("use a dedicated lowercase PostgreSQL schema name")
        if not 1 <= max_connections <= 100 or not 0 < timeout <= 300:
            raise ValueError("PostgreSQL pool size or timeout is outside the supported range")
        self._dsn = dsn
        self._schema = schema
        self._timeout = timeout
        self._max_connections = max_connections
        self._pool: AsyncConnectionPool[AsyncConnection[DictRow]] | None = None
        self._lifecycle = asyncio.Lock()

    @property
    @override
    def durability(self) -> Durability:
        return Durability.DURABLE

    @override
    async def initialize(self) -> None:
        async with self._lifecycle:
            if self._pool is not None:
                return
            pool = AsyncConnectionPool(
                self._dsn,
                connection_class=AsyncConnection[DictRow],
                kwargs={"row_factory": dict_row},
                open=False,
                min_size=0,
                max_size=self._max_connections,
                max_waiting=self._max_connections * 4,
                timeout=self._timeout,
            )
            try:
                await pool.open()
                async with pool.connection() as conn:
                    await self._migrate(conn)
            except Error as error:
                await pool.close()
                raise StorageError(
                    f"PostgreSQL initialization failed ({type(error).__name__})"
                ) from None
            except BaseException:
                await pool.close()
                raise
            self._pool = pool

    async def _migrate(self, conn: AsyncConnection[DictRow]) -> None:
        await self._select_schema(conn)
        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"learnweave:migrate:{self._schema}",),
        )
        await conn.execute(
            sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(self._schema))
        )
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (version integer PRIMARY KEY)"
        )
        versions = [
            row["version"]
            for row in await (
                await conn.execute("SELECT version FROM schema_migrations ORDER BY version")
            ).fetchall()
        ]
        if versions != list(range(1, len(versions) + 1)) or len(versions) > len(_MIGRATIONS):
            raise StorageError("unsupported PostgreSQL schema version")
        for version, migration in enumerate(_MIGRATIONS[len(versions) :], len(versions) + 1):
            for statement in migration:
                await conn.execute(sql.SQL(statement))
            await conn.execute("INSERT INTO schema_migrations VALUES (%s)", (version,))

    async def _select_schema(self, conn: AsyncConnection[DictRow]) -> None:
        await conn.execute(
            sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(self._schema))
        )
        await conn.execute(
            "SELECT set_config('statement_timeout', %s, true)",
            (str(max(1, int(self._timeout * 1000))),),
        )

    @override
    async def close(self) -> None:
        async with self._lifecycle:
            if self._pool is not None:
                await self._pool.close()
                self._pool = None

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[AsyncConnection[DictRow]]:
        pool = self._pool
        if pool is None:
            raise ClosedError("the PostgreSQL repository is closed or not initialized")
        try:
            async with pool.connection() as conn:
                await self._select_schema(conn)
                yield conn
        except PoolClosed:
            raise ClosedError("the PostgreSQL repository is closed") from None
        except Error as error:
            raise StorageError(f"PostgreSQL operation failed ({type(error).__name__})") from None

    @override
    async def get(self, kind: str, scope: str, record_id: str) -> StoredRecord | None:
        async with self._connection() as conn:
            cursor = await conn.execute(
                _RECORDS + " WHERE kind=%s AND scope=%s AND id=%s", (kind, scope, record_id)
            )
            row = await cursor.fetchone()
            return None if row is None else _decode(row)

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
        async with self._connection() as conn:
            if field is None:
                cursor = await conn.execute(
                    _RECORDS + " WHERE kind=%s AND scope=%s ORDER BY id LIMIT %s",
                    (kind, scope, None if limit is None else max(0, limit)),
                )
            else:
                cursor = await conn.execute(
                    _JOIN + " WHERE i.kind=%s AND i.scope=%s AND i.field=%s AND i.value=%s "
                    "ORDER BY i.id LIMIT %s",
                    (kind, scope, field, value, None if limit is None else max(0, limit)),
                )
            return [_decode(row) for row in await cursor.fetchall()]

    @override
    async def find_any(
        self, kind: str, scope: str, *, field: str, values: Sequence[str]
    ) -> list[StoredRecord]:
        async with self._connection() as conn:
            cursor = await conn.execute(
                _RECORDS + " WHERE kind=%s AND scope=%s AND id IN "  # noqa: S608 - fixed SQL
                "(SELECT id FROM record_index WHERE kind=%s AND scope=%s "
                "AND field=%s AND value=ANY(%s)) ORDER BY id",
                (kind, scope, kind, scope, field, sorted(set(values))),
            )
            return [_decode(row) for row in await cursor.fetchall()]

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
        query = _JOIN + " WHERE i.kind=%s AND i.scope=%s AND i.field=%s"
        params: tuple[object, ...] = (kind, scope, field)
        if lower is not None:
            query += " AND i.value >= %s"
            params += (lower,)
        if below is not None:
            query += " AND (i.value, i.id) < (%s, %s)"
            params += below
        query += " ORDER BY i.value DESC, i.id DESC LIMIT %s"
        async with self._connection() as conn:
            cursor = await conn.execute(sql.SQL(query), (*params, max(0, limit)))
            return [_decode(row) for row in await cursor.fetchall()]

    @override
    async def scopes(self, kind: str) -> list[str]:
        async with self._connection() as conn:
            cursor = await conn.execute(
                "SELECT DISTINCT scope FROM records WHERE kind=%s ORDER BY scope", (kind,)
            )
            return [row["scope"] for row in await cursor.fetchall()]

    @override
    async def commit(self, operations: Sequence[Operation]) -> None:
        async with self._connection() as conn:
            # Serialize writers per scope, including inserts of absent keys.
            keys = sorted({op.scope for op in operations})
            if keys:
                await conn.execute(
                    "SELECT pg_advisory_xact_lock(lock_id) FROM ("
                    "SELECT DISTINCT hashtextextended(key, 0) AS lock_id "
                    "FROM unnest(%s::text[]) AS k(key) ORDER BY lock_id) AS keys",
                    ([json.dumps((self._schema, key)) for key in keys],),
                )
            for operation in operations:
                await self._apply(conn, operation)

    @staticmethod
    async def _apply(conn: AsyncConnection[DictRow], op: Operation) -> None:
        key = (op.kind, op.scope, op.id)
        if isinstance(op, Delete):
            await conn.execute("DELETE FROM records WHERE kind=%s AND scope=%s AND id=%s", key)
            return
        cursor = await conn.execute(_RECORDS + " WHERE kind=%s AND scope=%s AND id=%s", key)
        row = await cursor.fetchone()
        current = None if row is None else _decode(row)
        digest = digest_of(op.data)
        revision = 0 if current is None else current.revision
        if isinstance(op, Insert):
            if current is not None:
                if current.digest != digest:
                    raise ConflictError(f"{op.kind} {op.id} already exists")
                return
        elif revision != op.expected_revision:
            raise ConflictError(f"{op.kind} {op.id} changed concurrently")
        await conn.execute(
            "INSERT INTO records VALUES (%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (kind,scope,id) DO UPDATE SET "
            "revision=EXCLUDED.revision, digest=EXCLUDED.digest, data=EXCLUDED.data",
            (*key, revision + 1, digest, json.dumps(op.data)),
        )
        await conn.execute("DELETE FROM record_index WHERE kind=%s AND scope=%s AND id=%s", key)
        async with conn.cursor() as writer:
            await writer.executemany(
                "INSERT INTO record_index (kind,scope,id,field,value) VALUES (%s,%s,%s,%s,%s)",
                [
                    (*key, field, value)
                    for field, values in op.index.items()
                    for value in dict.fromkeys(values)
                ],
            )
