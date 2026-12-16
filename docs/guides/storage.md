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
- **Responsive calls.** Database work runs off the event loop, one call at a
  time, so concurrent operations on one instance are safe.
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
- **Clean shutdown.** Closing LearnWeave waits for the running database call,
  then closes the database. Later calls fail with `ClosedError`. If closing
  fails, calling `close` again retries it.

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

Knowledge, history and runs are read from the database. If LearnWeave owns the
RetrievalLoom engine (the default in-memory engine), it detects that the index is
new and re-indexes each scope before its first retrieval. With your own
persistent RetrievalLoom engine, the index state is checked and only differences
are synchronized.

## Retention and deletion

`experiences.delete` removes experiences together with their observations and
outcomes, and keeps the learned state consistent in the same transaction:

![Deletion impact](../assets/diagrams/deletion-impact.png){ .diagram }

- Patterns derived from a deleted experience are recomputed from the complete
  surviving history of the scope. If it still supports the pattern, the
  pattern gets a new version with the recomputed support; otherwise it is
  retired and can no longer be used for synthesis.
- Every supporting and contradicting experience of a pattern is tracked, no
  matter how many there are. A pattern shows at most 1,000 of each in
  `experience_ids` and `counter_experience_ids`, but deleting any of its
  experiences, including one not shown, finds the pattern. Patterns stored by
  an earlier release whose lists reached that limit are treated as depending on
  every experience in their scope until they are next revised, so no affected
  pattern is missed.
- A pattern is never judged on part of the history. When more experiences
  survive than `limits.max_reassessment_records`, the affected patterns are
  marked `pending_reassessment` instead: they keep their content, cannot be
  used for synthesis, and are listed in `DeletionImpact.pending_patterns`.
  Repeating the deletion request, or a complete pattern discovery, settles
  them once the history fits the limit (raise it, or delete older
  experiences).
- Knowledge derived from those patterns or experiences is withdrawn for review,
  and evidence from deleted experiences no longer counts toward it.
- Tombstones record which experiences were deleted, without their content, so
  repeating a request is safe: it reports `already_deleted` and completes any
  reassessment an interrupted or pending request left behind. An experience
  ingested again
  after deletion is new data: it can support patterns again, but evidence and
  knowledge recorded before the deletion stay withdrawn and do not start
  counting again.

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
  is stored only as a stable pseudonym (`pseudonym:` followed by a SHA-256
  prefix), and a request without a principal is attributed to `learnweave`.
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
- `page` returns at most `limit` records ordered by one indexed field value and
  then identifier, both descending, starting strictly below a
  `(value, identifier)` cursor and stopping at a lower bound. LearnWeave reads
  long histories this way, page by page, so no page has to hold the whole
  history.

A PostgreSQL implementation needs one table and one index table, which is
roughly what the SQLite repository does, and declares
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
`LearnWeave.state` reports a `LifecycleState`:

![Instance lifecycle](../assets/diagrams/instance-lifecycle.png){ .diagram }

- A failed or cancelled `start` releases everything it opened before the error
  propagates, so `start` can be retried. If that release also fails, the next
  `start` retries it first.
- `close` waits for a running `start`, rejects new operations with
  `ClosedError`, and attempts every release even when one fails. Cancellation
  never interrupts a release midway. When a release fails, the first error is
  raised with the others attached as notes, the state is `cleanup_pending`, and
  calling `close` again retries only what is still open.
- A closed instance cannot be started again; create a new one.

LearnWeave closes only what it owns:

| Component | Owner |
| --- | --- |
| Repository, default or passed in `Components(repository=...)` | LearnWeave |
| Default in-memory RetrievalLoom engine | LearnWeave |
| RetrievalLoom engine passed in `Components(retrieval_engine=...)` | You |
| Model provider; it closes only HTTP clients it created | LearnWeave |
