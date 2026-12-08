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
- **Integrity.** Foreign keys and write-ahead logging are on; if the file
  system cannot provide write-ahead logging, opening fails with `StorageError`
  instead of running with weaker guarantees. Calls run in a worker thread,
  serialized, so the event loop stays responsive. A cancelled call still
  finishes or rolls back before the next one starts.
- **Private files.** A new database directory and file are created readable
  only by their owner on POSIX systems. Permissions of existing directories and
  files are left as they are.
- **Migrations.** The schema is versioned with numbered migrations recorded in
  `schema_migrations`. Opening a database written by a newer LearnWeave fails
  with `StorageError` rather than risking corruption, as does a file that is
  not a SQLite database.
- **Clean shutdown.** Closing LearnWeave waits for the running database call,
  then closes the connection. Later calls fail with `ClosedError` instead of
  reopening a connection behind your back.

## In-memory storage

Without a path, LearnWeave uses an in-memory repository with the same
semantics. **Everything is lost when the process ends.** It is the default so
that tests and notebooks work without setup, and it is meant only for them:
a configuration with `deployment=Deployment.PRODUCTION` refuses to start
without durable storage.

## Backup and recovery

- **Backups.** Use SQLite's online backup (`sqlite3 learnweave.db ".backup
  backup.db"`, or `sqlite3.Connection.backup` from Python) while LearnWeave is
  running. Copying the `.db` file alone is not a consistent backup, because
  recent commits may still be in the `-wal` file.
- **Restore.** Stop LearnWeave, replace the database file and remove any
  leftover `-wal` and `-shm` files, then start again. The retrieval index is
  rebuilt from the restored records.
- **Crash recovery.** SQLite replays the write-ahead log on the next open.
  Each LearnWeave change commits atomically with its audit event, so a crash
  never leaves half of an operation behind.
- **Deployment.** Keep the database on local, durable storage. Network file
  systems often do not support the locking that write-ahead logging needs. Run
  one LearnWeave process per database file; use another repository
  implementation when several processes must share state.

## After a restart

Knowledge, history and runs are read from the database. If LearnWeave owns the
RetrievalLoom engine (the default in-memory engine), it detects that the index is
new and re-indexes each scope before its first retrieval. With your own
persistent RetrievalLoom engine, the index state is checked and only differences
are synchronized.

## Retention and deletion

`experiences.delete` removes experiences together with their observations and
outcomes, and keeps the learned state consistent in the same transaction:

![Deletion impact](../assets/diagrams/deletion-impact.png){ .diagram }

- Patterns derived from a deleted experience are recomputed from the surviving
  experiences. If those still support the pattern, it gets a new version with
  the recomputed support; otherwise it is retired and can no longer be used for
  synthesis.
- Knowledge derived from those patterns or experiences is withdrawn for review,
  and evidence from deleted experiences no longer counts toward it.
- Tombstones record which experiences were deleted, without their content, so
  repeating a request is safe: it reports `already_deleted` and completes any
  reassessment an interrupted request left behind.

The returned `DeletionImpact` lists the deleted, already deleted and unknown
experiences, and the affected, revised and retired patterns and knowledge.
Knowledge versions and the audit trail are kept so that past decisions remain
explainable. Record content should therefore not contain personal data that
you may later be obliged to erase from the audit trail itself.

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
