"""Repository integration against an explicitly configured disposable database."""

from __future__ import annotations

import asyncio
import os
from typing import LiteralString
from uuid import uuid4

import pytest

from learnweave.errors import ClosedError, ConflictError, StorageError
from tests.support import RECOVERY_CONTEXT, Clock, active_procedure
from tests.test_repositories import insert, put


def test_postgres_repository_contract() -> None:
    dsn = os.getenv("LEARNWEAVE_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("requires LEARNWEAVE_TEST_POSTGRES_DSN and the postgres extra")
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.run(_contract(dsn))


async def _contract(dsn: str) -> None:
    from psycopg import AsyncConnection, sql

    from learnweave import Components, LearnWeave
    from learnweave.consumption import RetrieveKnowledgeRequest
    from learnweave.knowledge import GetKnowledgeRequest
    from learnweave.repositories.base import Delete
    from learnweave.repositories.postgres import _MIGRATIONS, PostgreSQLRepository

    schema = f"lw_test_{uuid4().hex}"
    first = PostgreSQLRepository(dsn, schema=schema)
    second = PostgreSQLRepository(dsn, schema=schema)
    try:
        await asyncio.gather(first.initialize(), second.initialize())
        await first.commit([insert("a", tag=("one",)), insert("b", tag=("one",))])
        await second.commit([insert("a", tag=("one",))])
        await first.commit([insert("a", scope="other/ns", tag=("one",))])
        assert await second.scopes("note") == ["other/ns", "t/n"]
        (latest,) = await second.page("note", "t/n", field="tag", limit=1)
        assert latest.id == "b"
        (older,) = await second.page("note", "t/n", field="tag", limit=1, below=("one", "b"))
        assert older.id == "a"
        assert [
            item.id
            for item in await second.find_any(
                "note", "t/n", field="tag", values=["one", "one", "missing"]
            )
        ] == ["a", "b"]

        writes = await asyncio.gather(
            first.commit([put("a", "first", 1, tag=("two",))]),
            second.commit([put("a", "second", 1, tag=("two",))]),
            return_exceptions=True,
        )
        assert writes.count(None) == 1
        assert sum(isinstance(result, ConflictError) for result in writes) == 1
        with pytest.raises(ConflictError):
            await first.commit([insert("not-committed"), put("a", "stale", 1)])
        assert await second.get("note", "t/n", "not-committed") is None
        await second.commit([Delete(kind="note", scope="t/n", id="b")])
        assert await first.find("note", "t/n", field="tag", value="one") == []

        await first.close()
        with pytest.raises(ClosedError):
            await first.get("note", "t/n", "a")
        await first.initialize()
        (current,) = await first.find("note", "t/n")
        assert current.id == "a"
        assert current.revision == 2
        assert current.data["text"] in {"first", "second"}

        clock = Clock()
        async with LearnWeave(components=Components(repository=first, clock=clock)) as lw:
            active = await active_procedure(lw, clock, evidence=False)
        async with LearnWeave(components=Components(repository=second, clock=clock)) as lw:
            assert (
                await lw.knowledge.get(
                    GetKnowledgeRequest(scope=active.scope, artifact_id=active.id)
                )
                == active
            )
            retrieved = await lw.knowledge.retrieve(
                RetrieveKnowledgeRequest(
                    scope=active.scope, query=active.claim, context=RECOVERY_CONTEXT
                )
            )
            assert any(item.artifact.id == active.id for item in retrieved.items)

        await first.close()
        async with await AsyncConnection.connect(dsn) as connection:
            for statement in (
                "DELETE FROM {}.record_index WHERE field = 'key'",
                "DELETE FROM {}.schema_migrations WHERE version >= 2",
            ):
                await connection.execute(sql.SQL(statement).format(sql.Identifier(schema)))
        await first.initialize()
        keyed = await first.page("knowledge_artifact", active.scope.key, field="key", limit=10)
        assert active.id in {record.id for record in keyed}
        await first.close()
        async with await AsyncConnection.connect(dsn) as connection:
            await connection.execute(
                sql.SQL("INSERT INTO {}.schema_migrations VALUES (%s)").format(
                    sql.Identifier(schema)
                ),
                (len(_MIGRATIONS) + 1,),
            )
        with pytest.raises(StorageError, match="unsupported PostgreSQL schema version"):
            await first.initialize()
    finally:
        await asyncio.gather(first.close(), second.close())
        async with await AsyncConnection.connect(dsn) as connection:
            await connection.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema))
            )


def test_postgres_repository_rejects_unsafe_settings() -> None:
    pytest.importorskip("psycopg")
    from learnweave.repositories.postgres import PostgreSQLRepository

    for schema in ("public", "pg_temp", "Learn-Weave"):
        with pytest.raises(ValueError, match="dedicated lowercase"):
            PostgreSQLRepository("postgresql://", schema=schema)
    with pytest.raises(ValueError, match="pool size or timeout"):
        PostgreSQLRepository("postgresql://", max_connections=0)
    assert PostgreSQLRepository("postgresql://").durability.value == "durable"


def test_postgres_repository_reports_storage_failures() -> None:
    dsn = os.getenv("LEARNWEAVE_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("requires LEARNWEAVE_TEST_POSTGRES_DSN and the postgres extra")
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.run(_failures(dsn))


async def _failures(dsn: str) -> None:
    from psycopg import AsyncConnection, sql

    from learnweave.repositories.postgres import PostgreSQLRepository

    unreachable = PostgreSQLRepository("postgresql://127.0.0.1:1/none", timeout=0.5)
    with pytest.raises(StorageError, match="initialization failed"):
        await unreachable.initialize()

    schema = f"lw_test_{uuid4().hex}"
    repository = PostgreSQLRepository(dsn, schema=schema)

    async def corrupt(statement: LiteralString) -> None:
        async with await AsyncConnection.connect(dsn) as connection:
            await connection.execute(sql.SQL(statement).format(sql.Identifier(schema)))

    try:
        await repository.initialize()
        await repository.initialize()
        await repository.commit([])
        await repository.commit([insert("a", tag=("one",))])
        with pytest.raises(ConflictError, match="already exists"):
            await repository.commit([insert("a", text="different")])
        assert [
            r.id for r in await repository.page("note", "t/n", field="tag", limit=5, lower="one")
        ] == ["a"]
        assert await repository.page("note", "t/n", field="tag", limit=5, lower="p") == []

        await corrupt("UPDATE {}.records SET digest = 'tampered'")
        with pytest.raises(StorageError, match="digest does not match"):
            await repository.get("note", "t/n", "a")
        await corrupt("UPDATE {}.records SET data = 'not json'")
        with pytest.raises(StorageError, match="invalid stored data"):
            await repository.get("note", "t/n", "a")
        await corrupt("DROP TABLE {}.record_index")
        with pytest.raises(StorageError, match="operation failed"):
            await repository.find("note", "t/n", field="tag", value="one")

        pool = repository._pool
        assert pool is not None
        await pool.close()
        with pytest.raises(ClosedError, match="is closed"):
            await repository.get("note", "t/n", "a")
    finally:
        await repository.close()
        async with await AsyncConnection.connect(dsn) as connection:
            await connection.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema))
            )
