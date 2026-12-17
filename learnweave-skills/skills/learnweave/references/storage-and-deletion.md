# Storage and deletion

## Contents

- [Choosing storage](#choosing-storage)
- [Lifecycle and ownership](#lifecycle-and-ownership)
- [Concurrency and retries](#concurrency-and-retries)
- [Deleting experiences](#deleting-experiences)
- [Backups](#backups)

## Choosing storage

| Need | Configuration |
| --- | --- |
| Tests, notebooks, demos | Default: in-memory, lost when the process ends |
| One process, persistent | `LearnWeaveConfig(storage=StorageConfig(path=Path("var/learnweave.db")))` |
| Another database or several processes | A custom `Repository`; see the `learnweave-extend` skill |

The SQLite repository needs no server or extra dependency. Commits are atomic
and durable, database work runs off the event loop, and an older database
schema is upgraded in place on open. Keep the file on local storage and run one
LearnWeave process per file.

## Lifecycle and ownership

```python
async with LearnWeave(config) as lw:
    ...
```

or call `await lw.start()` and `await lw.close()` yourself. `close` is safe to
repeat and retries a failed release. After `close`, every call raises
`ClosedError`; a closed instance cannot start again.

| Component | Closed by |
| --- | --- |
| Repository, default or `Components(repository=...)` | LearnWeave |
| Default RetrievalLoom engine | LearnWeave |
| `Components(retrieval_engine=...)` | You |
| Model provider | LearnWeave |

## Concurrency and retries

- Re-ingesting identical data reports `duplicate`; different data under the
  same `(source_id, external_id)` reports `conflict`. Neither raises.
- A write based on a stale version raises `ConflictError`. Read the current
  state (for example `knowledge.get`) and retry with the new
  `expected_version`.
- A learning run that stops partway is resumed by repeating it with the same
  `RunLearningRequest.idempotency_key`.
- `StorageError` on a write means nothing was written; fix the cause and retry.

## Deleting experiences

Delete by your own identifiers, the ones the experience was ingested with:

```python
from learnweave.experiences import (
    DeleteExperiencesRequest,
    DeletionReason,
    ExternalReference,
)

impact = await lw.experiences.delete(
    DeleteExperiencesRequest(
        scope=scope,
        external_refs=frozenset(
            {ExternalReference(source_id="feedback-api", external_id="ticket-42")}
        ),
        reason=DeletionReason.DATA_SUBJECT_REQUEST,
    )
)
```

`experience_ids` (LearnWeave identifiers) works too; never rebuild those
identifiers yourself. In one transaction the deletion removes the experience
with its observations and outcomes, recomputes every pattern that depended on
it from the surviving history (revising or retiring it), and withdraws derived
knowledge for review. Knowledge whose pattern was revised gets a new version
rebuilt from the surviving experiences, so a reviewer can approve it straight
away.

Read the returned `DeletionImpact`:

| Field | Meaning |
| --- | --- |
| `deleted`, `already_deleted`, `not_found` | What happened to each named experience |
| `affected_patterns`, `revised_patterns`, `retired_patterns` | Pattern consequences |
| `pending_patterns` | Patterns left `pending_reassessment` because the surviving history exceeds `limits.max_reassessment_records`; repeat the request after raising the limit |
| `affected_artifacts` | Knowledge withdrawn for review |
| `events_pending` | Deletion events not yet delivered to the event sink |

Deletion is idempotent: repeating a request is safe and completes whatever an
interrupted or pending one left. The reason is a `DeletionReason` code, never
free text, so erased content is not repeated in the audit trail. Use a
pseudonymous `principal`.

Deletion reaches only LearnWeave's repository. Backups, your own logs, event
sinks and model providers that already received text need separate handling.

## Backups

Use SQLite's online backup (`sqlite3 learnweave.db ".backup backup.db"`)
while running; copying the `.db` file alone misses the `-wal` file. To
restore, stop LearnWeave, replace the file, remove leftover `-wal`/`-shm`
files and start again. Repeat deletions made after the backup was taken.
