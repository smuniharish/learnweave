# Durable storage

LearnWeave's repository is the authoritative store for experiences,
observations, outcomes, evidence, patterns, knowledge versions, reassessments,
audit events, learning runs, skill proposals and links. The RetrievalLoom index
is a projection that can be rebuilt from it at any time.

## SQLite

Set a path to persist to a single SQLite file:

```python
from pathlib import Path

from learnweave import LearnWeave, LearnWeaveConfig
from learnweave.config import StorageConfig

config = LearnWeaveConfig(storage=StorageConfig(path=Path("var/learnweave.db")))

async with LearnWeave(config) as lw:
    ...
```

The SQLite repository uses only the standard library:

- **Transactions.** Every change and its audit event are written in one
  `BEGIN IMMEDIATE` transaction. A failure leaves nothing half-written.
- **Optimistic concurrency.** Mutable records carry a revision, and a write
  based on a stale revision fails with `ConflictError` instead of overwriting.
- **Idempotent inserts.** Re-inserting identical data under the same identifier
  is a no-op, and different data under it is a conflict.
- **Integrity.** Foreign keys and write-ahead logging are on. Calls run in a
  worker thread, serialized, so the event loop stays responsive.
- **Migrations.** The schema is versioned with numbered migrations recorded in
  `schema_migrations`. Opening a database written by a newer LearnWeave fails
  with `StorageError` rather than risking corruption.

Without a path, LearnWeave uses an in-memory repository with the same semantics.
It is suitable for tests, notebooks and short-lived processes.

## After a restart

Knowledge, history and runs are read from the database. If LearnWeave owns the
RetrievalLoom engine (the default in-memory engine), it detects that the index is
new and re-indexes each scope before its first retrieval. With your own
persistent RetrievalLoom engine, the index state is checked and only differences
are synchronized.

## Retention and deletion

`experiences.delete` removes experiences together with their observations and
outcomes, and returns a `DeletionImpact` listing the patterns and knowledge that
were derived from them. Usable knowledge derived from them goes back to review,
because its support changed. Knowledge versions and the
audit trail are kept so that past decisions remain explainable. Record content
should therefore not contain personal data that you may later be obliged to
erase from the audit trail itself.

## Another database

Implement `learnweave.repositories.Repository` (four methods: `get`, `find`,
`commit` and `scopes`, plus optional `initialize` and `close`) and pass it as
`Components(repository=...)`. The contract is small on purpose:

- Records are opaque JSON documents keyed by kind, scope and identifier, with a
  revision and a content digest.
- `commit` must apply a batch atomically and enforce the insert and revision
  rules above.
- `find` filters by kind, scope and one indexed field value.

A PostgreSQL implementation needs one table and one index table, which is
roughly what the SQLite repository does. LearnWeave initializes and closes the
repository you pass in.
