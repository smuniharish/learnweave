# Durable storage

LearnWeave's repository is the authoritative store for experiences,
observations, outcomes, evidence, patterns, knowledge versions, reassessments,
audit events and learning runs. The RetrievalLoom index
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

The SQLite repository needs no additional dependency or server, and provides:

- **Atomic changes.** Every change is committed together with its audit
  record. A failure, a crash or a cancelled call leaves nothing half-written.
- **Durable commits.** A change that LearnWeave reports as committed survives
  a process crash or power loss. If the file system cannot provide that
  guarantee, opening the database fails with `StorageError` instead of running
  with weaker guarantees.
- **Optimistic concurrency.** Mutable records carry a revision, and a write
  based on a stale revision fails with `ConflictError` instead of overwriting.
  Retry the operation after reading the current state.
- **Idempotent inserts.** Re-inserting identical data under the same identifier
  is a no-op, and different data under it is a conflict.
- **Responsive calls.** Database work runs off the event loop, so concurrent
  operations on one instance are safe.
- **Write failures.** A full disk, a read-only file system or a locked file
  fails the operation with `StorageError` and nothing is written. The database
  stays usable once the cause is fixed.
- **Private files.** A new database directory and file are created readable
  only by their owner on POSIX systems. Permissions of existing directories and
  files are left as they are.
- **Upgrades.** Opening a database created by an earlier LearnWeave upgrades
  its schema in place, safely even when two processes open it at once. A
  database written by a newer LearnWeave, or a file that is not a LearnWeave
  database, is refused with `StorageError` rather than risking corruption.
- **Startup and shutdown.** Facade operations require a successful `start`,
  even with in-memory storage. Closing LearnWeave waits for the running
  database call, then closes the database. Later calls fail with `ClosedError`.
  If closing fails, calling `close` again retries it.

## Durability contract

Every repository declares its `durability`, and LearnWeave reads that
declaration instead of guessing from the class:

| Repository | `durability` |
| --- | --- |
| `SQLiteRepository` | `Durability.DURABLE` |
| `InMemoryRepository` | `Durability.EPHEMERAL` |
| Any other `Repository` that does not override it | `Durability.UNKNOWN` |

A configuration with `deployment=Deployment.PRODUCTION` refuses to start
unless the repository is `DURABLE`. An undeclared durability fails closed,
because implementing `Repository` alone promises nothing about persistence.

## In-memory storage

Without a path, LearnWeave uses an in-memory repository with the same
semantics. **Everything is lost when the process ends.** It is the default so
that tests and notebooks work without setup, and it is meant only for them:
a configuration with `deployment=Deployment.PRODUCTION` refuses to start
without durable storage.

## Multi-host deployments

SQLite is a local-file deployment, not a shared database for application
instances on different hosts. Install `learnweave[postgres]` (or run
`uv sync --extra postgres` in this repository) to use the PostgreSQL adapter.
The base install does not import or require Psycopg.

```python
from learnweave import Components
from learnweave.repositories.postgres import PostgreSQLRepository

components = Components(
    repository=PostgreSQLRepository(dsn, schema="learnweave", max_connections=5, timeout=10),
    access_policy=host_access_policy,
)
```

Use a dedicated database or a schema no untrusted role can write to. The
configured role must be able to create the schema and run migrations at startup.
Keep the DSN in host-managed secrets and require TLS for remote connections.
Each instance owns its pool; multiply `max_connections` by the number of
instances when sizing the database. `timeout` bounds pool acquisition and each
SQL statement. Writes to one scope serialize; other scopes can make progress
independently. On Windows, run LearnWeave on a selector loop, for example with
`asyncio.Runner(loop_factory=asyncio.SelectorEventLoop)`, as Psycopg does not
support the proactor loop.

Use PostgreSQL backups or `pg_dump` and rehearse `pg_restore` into a separate
database, including the schema and its migration history. Replay source
deletions after the backup cutoff before serving restored data. Restoring
authoritative records does not restore RetrievalLoom's derived index.

Learning runs are coordinated across hosts through a per-scope lease stored in
the repository: a second host starting a run in the same scope gets
`ConflictError` (or the running run back, for a repeated `idempotency_key`)
until the first run ends or its lease, `run_timeout` plus 30 seconds, expires.
Discovery and deletion check a per-scope source revision and reread the
history when another host ingested or deleted concurrently. RetrievalLoom
index updates from several hosts are not ordered with each other; they
converge on the next reconciliation, but one indexing worker per scope is the
simplest deployment.

To run the integration test, set `LEARNWEAVE_TEST_POSTGRES_DSN` to a disposable
database with permission to create and drop a test schema and run
`uv run --extra postgres pytest tests/test_postgres.py --no-cov`.

## Backup and recovery

- **Backups.** Use SQLite's online backup (`sqlite3 learnweave.db ".backup
  backup.db"`, or `sqlite3.Connection.backup` from Python) while LearnWeave is
  running. Copying the `.db` file alone is not a consistent backup, because
  recent commits may still be in the `-wal` file.
- **Restore.** Stop LearnWeave, replace the database file and remove any
  leftover `-wal` and `-shm` files, then start again. The retrieval index is
  rebuilt from the restored records. Repeat deletions made after the backup
  was taken; see [What a deletion keeps](#what-a-deletion-keeps).
- **Crash recovery.** Committed changes are recovered automatically on the
  next open, and an interrupted change is discarded as a whole.
- **Deployment.** Keep the database on local, durable storage. Network file
  systems often do not provide the locking SQLite needs. Run one LearnWeave
  process per database file; use another repository implementation when
  several processes must share state.

## Troubleshooting

| Symptom | Cause and remedy |
| --- | --- |
| `StorageError` when opening | The file is not a LearnWeave database, was written by a newer version, or the file system does not support durable SQLite commits. Check the path and version, and move the database to local storage. |
| `StorageError` on a write | Disk full, read-only file system or a lock held too long by another process. Fix the cause; nothing was written. |
| `ConflictError` | Another caller changed the record first. Read the current state and retry. |
| `ClosedError` | The instance was closed. Create a new one. |
| A warning that deleted content will be cleared later | Another connection was reading during a deletion. LearnWeave retries the cleanup on later writes and on close. |

## After a restart

Knowledge, history and runs are read from the database. Each LearnWeave
instance starts a new index generation and reconciles a scope on its first
retrieval. Reconciliation uses the authoritative versions and persisted
synchronization records, then lists the ids of the active documents
RetrievalLoom holds and compares them with the active artifacts:

- an active artifact that is missing, for example deleted directly in
  RetrievalLoom, is indexed again;
- inactive knowledge that is still listed is removed;
- a document LearnWeave does not know, written by something else or left
  behind by erased knowledge, is purged and reported in
  `ReconcileReport.foreign`.

With `ReconcileIndexRequest(verify=True)` every active artifact is also
re-indexed, which repairs content changed outside LearnWeave. The ids are
listed again afterwards; `ReconcileReport.verified` is true only when they
equal the active artifacts, and `missing` and `unexpected` name any
difference that remains. Use a collection dedicated to LearnWeave: reconciliation
treats every unknown document in it as foreign.

Listing needs RetrievalLoom's `LIST_IDS` action without a row filter. If the
engine's access policy refuses it, LearnWeave logs a warning and compares only
the document count (`ReconcileReport.exact` is false). A different count then
re-indexes every active artifact, but foreign documents are not removed;
retrieval still ignores any hit that does not resolve to current active
knowledge.

## Retention and deletion

`experiences.delete` removes experiences together with their observations and
outcomes. Pattern changes and the deletion tombstone commit in the same
transaction; knowledge reassessment and index updates follow it.
Name the experiences by LearnWeave identifier (`experience_ids`), by the
`(source_id, external_id)` pair they were ingested with (`external_refs`), or
both:

```python
from learnweave.experiences import (
    DeleteExperiencesRequest,
    DeletionReason,
    ExternalReference,
)

await lw.experiences.delete(
    DeleteExperiencesRequest(
        scope=scope,
        external_refs=frozenset(
            {ExternalReference(source_id="feedback-api", external_id="ticket-42")}
        ),
        reason=DeletionReason.DATA_SUBJECT_REQUEST,
    )
)
```

![Deletion impact](../assets/diagrams/deletion-impact.png){ .diagram }

- Patterns derived from a deleted experience are recomputed from the complete
  surviving history of the scope. If it still supports the pattern, the
  pattern gets a new version with the recomputed support; otherwise it is
  retired and can no longer be used for synthesis.
- Every experience a pattern depends on, supporting or contradicting, is
  tracked, so deleting any of them always finds the pattern.
- A pattern is never judged on part of the history. When more experiences
  survive than `limits.max_reassessment_records`, the affected patterns are
  marked `pending_reassessment` instead: they keep their content, cannot be
  used for synthesis, and are listed in `DeletionImpact.pending_patterns`.
  Repeating the deletion request, or a complete pattern discovery, settles
  them once the history fits the limit (raise it, or delete older
  experiences).
- Knowledge derived from those patterns or experiences is withdrawn for review,
  including knowledge linked only through evidence about a deleted experience.
  Evidence from deleted experiences no longer counts toward it. When its
  pattern was recomputed, the knowledge gets a new version rebuilt from that
  pattern, so the claim, evidence and confidence the reviewer sees reflect only
  the surviving experiences and the reviewer can approve it straight away.
- Tombstones record which experiences were deleted, without their content, so
  repeating a request is safe: it reports `already_deleted` and completes any
  reassessment an interrupted or pending request left behind. An experience
  ingested again
  after deletion is new data: it can support patterns again, but evidence and
  knowledge recorded before the deletion stay withdrawn and do not start
  counting again.
- Retrieval and governance refuse to use affected knowledge while source
  deletion reassessment is pending, even if the current stored status still
  says `active`. Affected knowledge is then **purged** from RetrievalLoom, which
  erases every stored generation of the document rather than only hiding it;
  knowledge that is still active afterwards is indexed again from its new
  version. If the purge fails, the tombstone stays unresolved,
  `DeletionImpact.index_erasure_pending` lists the knowledge, and repeating the
  request retries it. SQLite's schema migrations index unresolved tombstones
  and knowledge keys on open. Custom repositories must backfill the
  `deleted_experience` index field `unresolved_artifact` from
  `affected_artifacts` on unresolved tombstones, the `evidence` index field
  `experience` from `experience_refs`, and the `knowledge_artifact` index field
  `key` from the record id before serving traffic.
- Discovery and deletion read a per-scope source revision before loading the
  history and commit only if no experience was ingested or deleted meanwhile;
  otherwise they reread, and after three attempts raise `ConflictError`.

Check what a deletion left behind with `experiences.verify_erasure`:

```python
from learnweave.experiences import VerifyErasureRequest

report = await lw.experiences.verify_erasure(
    VerifyErasureRequest(scope=scope, experience_id="exp_...")
)
assert report.complete, report
```

`ErasureReport` checks that the source records are gone, that the tombstone is
resolved, that no evidence still refers to the experience, that its deletion
event was delivered, and purges any affected knowledge that is no longer active
from RetrievalLoom, listing what it found (`index_residue`) or could not reach
(`index_unverified`). `complete` is true only when every check is clean.
`unverified` names what no check can reach: backups and replicas, model
provider copies, event consumers, and documents written to RetrievalLoom
outside LearnWeave.

The returned `DeletionImpact` lists the deleted, already deleted and unknown
experiences, the affected, revised, retired and pending patterns, and the
affected and withdrawn knowledge.

### What a deletion keeps

A deletion keeps only what is needed to make it permanent and accountable:

- **Tombstones** hold the experience identifier, the time, a `DeletionReason`
  code, the actor and the identifiers of the affected patterns, with the
  pattern versions current at deletion, and knowledge.
  They never hold the experience, its observations or outcomes.
- **The reason** is a code such as `data_subject_request` or
  `retention_expired`. Free-text justifications are not accepted, because they
  tend to repeat the content being erased.
- **The actor** is the request's principal, which should be a pseudonymous
  account or service identifier. A principal that looks like an e-mail address
  is stored only as a stable pseudonym, and a request without a principal is
  attributed to `learnweave`.
- **The audit trail** gets one `experience.deleted` audit event per
  experience, with the same reason code and actor and no content. Log
  messages contain identifiers and counts only.
- **Deletion events.** With an event sink configured, each deletion stores a
  `DeletionEvent` holding the experience identifier, time, reason code and
  delivery state, and the sink receives an `experience.deleted` event carrying
  only the reason code. Delivery is retried until acknowledged; see
  [Events](access-and-events.md#events).
- **The database files.** The SQLite repository asks SQLite to overwrite
  deleted content and to clear its write-ahead log after a deletion. While
  another connection is reading, the log cannot be cleared yet; LearnWeave
  logs a warning and retries on later writes and on close. See
  [Physical erasure](#physical-erasure) for what this does and does not
  guarantee.

Knowledge versions and the audit trail are kept so that past decisions remain
explainable. Their claims are written from patterns and evidence, not copied
from experiences, but record content should still not contain personal data
that you may later be obliged to erase from the audit trail itself.

Deletion applies to LearnWeave's repository. It cannot reach copies outside
it: database backups, event sinks, logs of your own application, or a model
provider that already received the text. Expire backups according to your retention policy and handle
those systems separately.

Restoring a backup taken before a deletion brings the deleted experiences
back. Keep the deleted identifiers, for example from `experience.deleted`
events, and repeat the deletions after a restore; deletion is idempotent, so
repeating one that the backup already contains only reports `already_deleted`.

### Physical erasure

A deletion is logical first: once it commits, the content can no longer be
read, retrieved or used by LearnWeave. Whether the bytes are also gone from
the storage medium depends on layers LearnWeave does not control:

| Layer | What happens |
| --- | --- |
| Database pages | SQLite overwrites the content of deleted rows in the pages it frees. |
| RetrievalLoom index | Affected knowledge is purged, which erases all stored generations; a failed purge keeps the deletion unresolved. |
| Write-ahead log and journals | Earlier page images remain until the log is cleared. Clearing waits for active readers and open transactions, so remnants can persist for a while. |
| Backups and snapshots | Unaffected. Expire them according to your retention policy. |
| File system | Copy-on-write and journaling file systems, and file copies made by tools, may keep old blocks. |
| SSDs and other flash media | Wear levelling can keep old data in blocks the operating system cannot address. Only media-level sanitization, or encryption with destruction of the key, removes it. |

For regulated erasure, keep the database on encrypted storage, keep backups
on a defined expiry, and rely on cryptographic erasure or media sanitization
for physical removal.

## Another database

Implement `learnweave.repositories.Repository` (six methods: `get`, `find`,
`find_any`, `page`, `commit` and `scopes`, plus optional `initialize` and
`close`), declare its
`durability`, and pass it as `Components(repository=...)`. The contract is
small on purpose:

- Records are opaque JSON documents keyed by kind, scope and identifier, with a
  revision and a content digest.
- `commit` must apply a batch atomically and enforce the insert and revision
  rules above.
- `find` filters by kind, scope and one indexed field value.
- `find_any` returns, ordered by identifier and once each, the records having
  any of several values of one indexed field.
- `page` returns a bounded page of records in descending order of one indexed
  field, so long histories are read page by page and never held in memory at
  once.

A durable implementation, for example on PostgreSQL, declares
`Durability.DURABLE`:

```python
from learnweave.repositories import Durability, Repository


class PostgresRepository(Repository):
    @property
    def durability(self) -> Durability:
        return Durability.DURABLE

    ...
```

LearnWeave owns the repository you pass in: `start` initializes it and `close`
closes it. See [Lifecycle and ownership](#lifecycle-and-ownership).

## Lifecycle and ownership

`async with LearnWeave(...)` calls `start` and `close`; you may also call them
yourself. Both are safe to call concurrently and repeatedly, and
`LearnWeave.state` reports the current `LifecycleState`.

- A failed or cancelled `start` releases what it opened, so `start` can be
  retried.
- `close` rejects new operations with `ClosedError` and releases every
  resource. If a release fails, the error is raised and calling `close` again
  retries what is still open.
- A closed instance cannot be started again; create a new one.

LearnWeave closes only what it owns:

| Component | Owner |
| --- | --- |
| Repository, default or passed in `Components(repository=...)` | LearnWeave |
| Default in-memory RetrievalLoom engine | LearnWeave |
| RetrievalLoom engine passed in `Components(retrieval_engine=...)` | You |
| Model provider; it closes only HTTP clients it created | LearnWeave |
