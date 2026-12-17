# Writing a storage backend

LearnWeave stores everything as opaque JSON records. A backend only has to
keep them safely, find them by a few indexed values, and apply batches
atomically. It never needs to understand the domain.

## Contents

- [The methods](#the-methods)
- [Table layout](#table-layout)
- [Commit rules](#commit-rules)
- [Durability](#durability)
- [Running the contract](#running-the-contract)
- [Common failures](#common-failures)

## The methods

| Method | Must return or do |
| --- | --- |
| `get(kind, scope, record_id)` | The `StoredRecord`, or `None` if it does not exist in that scope |
| `find(kind, scope, *, field=None, value=None, limit=None)` | Records of the kind in the scope, optionally those with an index value, ordered by `id` |
| `find_any(kind, scope, *, field, values)` | Records having any of `values` for `field`, each once, ordered by `id` |
| `page(kind, scope, *, field, limit, lower=None, below=None)` | At most `limit` records that have a value for `field`, ordered by `(value, id)` descending; only values `>= lower` and pairs strictly below the `below` cursor |
| `commit(operations)` | Apply a sequence of `Insert`, `Put` and `Delete` atomically and in order |
| `scopes(kind)` | Scope keys holding at least one record of the kind, sorted |
| `initialize()` / `close()` | Optional; both idempotent. Run migrations in `initialize` |
| `durability` | A `Durability`; see below |

`StoredRecord` has `kind`, `scope`, `id`, `revision` (1 after creation, +1
per put), `digest` (content fingerprint) and `data`.

## Table layout

Two tables cover the contract on a relational database:

```sql
CREATE TABLE records (
    kind TEXT, scope TEXT, id TEXT,
    revision INTEGER NOT NULL, digest TEXT NOT NULL, data JSONB NOT NULL,
    PRIMARY KEY (kind, scope, id)
);
CREATE TABLE record_index (
    kind TEXT, scope TEXT, id TEXT, field TEXT, value TEXT,
    PRIMARY KEY (kind, scope, field, value, id),
    FOREIGN KEY (kind, scope, id) REFERENCES records ON DELETE CASCADE
);
```

An operation's `index` maps a field to a tuple of values; store one row per
value. A `Put` replaces all index rows of the record. `find`, `find_any` and
`page` query `record_index` joined to `records`; `page` orders by
`(value, id) DESC` and compares the `below` cursor on that pair.

Scope is part of every key and every query. A record must be invisible from
any other scope.

## Commit rules

| Operation | Rule |
| --- | --- |
| `Insert` | New id: create with revision 1. Same id and same digest: no-op. Same id, different digest: `ConflictError` |
| `Put` | `expected_revision=0` requires that the record does not exist; a positive value requires that exact current revision. Mismatch: `ConflictError`. Success increments the revision and replaces the index |
| `Delete` | Remove the record and its index rows; a missing record is a no-op |

- The whole batch is one transaction. On `ConflictError`, a driver error or
  cancellation, nothing from the batch may remain.
- Later operations in a batch see earlier ones: a second `Put` of the same
  record expects the revision the first produced.
- Compute the digest from the data deterministically, for example SHA-256 of
  the JSON with sorted keys.
- Wrap driver exceptions in `StorageError`; raise `ClosedError` after
  `close`.
- Concurrent commits from one process must still be atomic. Use database
  transactions, and serialize in-process if the driver needs it.

## Durability

```python
@property
def durability(self) -> Durability:
    return Durability.DURABLE
```

Declare `DURABLE` only when a committed batch survives a process crash and a
host restart: synchronous commit on, no write-behind cache. `EPHEMERAL`
means records die with the process. Not overriding it leaves `UNKNOWN`, which
production refuses.

## Running the contract

```text
python <skill>/scripts/check_repository.py mypackage.storage:factory
python <skill>/scripts/check_repository.py storage:factory --path src --json
```

`factory` is a zero-argument callable returning a new, empty, unopened
repository. Point it at a disposable database or schema; the contract
writes and deletes records. The twelve promises are listed in
`assets/test_repository_contract.py`; the last one runs ingestion and a
learning run through LearnWeave on the repository. It does not restart the
process, so a durable backend also needs a restart test of its own: commit,
close, open a new instance on the same database, read back.

Exit codes: 0 every promise held, 1 at least one broken, 2 the factory could
not be loaded or did not return a `Repository`.

## Common failures

| Broken promise | Usual cause |
| --- | --- |
| `commit_is_atomic` | Operations committed one by one, or a conflict detected after earlier writes |
| `insert_with_new_data_conflicts` | Insert implemented as upsert |
| `put_checks_the_expected_revision` | `expected_revision=0` not checked for an existing record |
| `find_filters_by_index_and_orders_by_id` | Missing `ORDER BY id`, or the scope left out of the query |
| `find_any_returns_each_record_once` | A join over index rows without `DISTINCT` |
| `page_walks_values_newest_first` | Cursor compared on value only instead of `(value, id)` |
| `put_replaces_the_index` | Old index rows not deleted on put |
| `scopes_are_isolated` | A query or key without the scope |
| `closed_repository_refuses_work` | `close` does not mark the repository closed |
| `learnweave_runs_on_it` | Any of the above under real load; read the error it reports |

Schema changes in a later release of your backend belong in `initialize`,
which must be safe when two processes run it at once.
