# Implementation notes

How LearnWeave is built inside. Everything on this page may change in any
release; applications must use only the [API reference](../docs/api/index.md).

## Package layout

| Responsibility | Package |
| --- | --- |
| Experience collection, observations and outcomes | `learnweave.experiences` |
| Pattern discovery and pattern lifecycle | `learnweave.intelligence` |
| Knowledge synthesis and proposals | `learnweave.learning`, `learnweave.knowledge` |
| Evidence and confidence | `learnweave.evidence` |
| Governance, policy and audit | `learnweave.governance` |
| Temporal reassessment and retention | `learnweave.temporal` |
| Retrieval qualification and index synchronization | `learnweave.consumption` |
| Usage and learning evaluation | `learnweave.evaluation` |
| Learning runs | `learnweave.orchestration` |
| Shared models, scope, runtime, resilience | `learnweave.core` |
| Storage contract and repositories | `learnweave.repositories` |
| RetrievalLoom and model adapters | `learnweave.integrations` |

`learnweave.api` builds the services and the namespaces in
`learnweave.namespaces`, which are the objects behind the facade attributes.
Both modules are internal: the facade and its operations are the contract.

## Service wiring

- **One runtime.** Services share a small runtime holding the configuration,
  clock, store, access policy, event sink and a bounded runner for external
  calls. The facade wires services explicitly; there is no dependency-injection
  framework or service locator.
- **One write path.** Every change is a single repository commit of new
  records, versions and audit entries. Services never mutate a stored record.
- **Domain events after commit.** Events describe committed changes and are
  advisory. The audit trail is the record of truth.
- **Adapters at the edges.** RetrievalLoom is reached through
  `integrations.retrievalloom.RetrievalLoomIndex`, and models through
  `ModelProvider`, with
  `integrations.llm.ChatCompletionsProvider` as the built-in implementation.
  Domain models never contain external types.

## SQLite repository

- Every `commit` batch is one `BEGIN IMMEDIATE` transaction, so writers are
  serialized and a batch applies completely or not at all.
- Write-ahead logging and `synchronous=FULL` are required; opening fails with
  `StorageError` when the file system cannot provide them. Foreign keys are on
  and `busy_timeout` is 5 seconds.
- Calls run serialized in one worker thread. A cancelled call still finishes or
  rolls back before the next starts, and `close` waits for the running call.
- Records are stored as validated JSON with a separate index table holding the
  values each record kind declares for lookups. `page` orders by
  `(value, identifier)` descending below a cursor.
- Migrations are numbered and recorded in `schema_migrations`. Each runs in
  its own transaction and is re-checked once the write lock is held, so
  concurrent first opens apply it once. A database written by a newer version
  is refused.
- `secure_delete` is on, so SQLite overwrites the content of deleted rows in
  the pages it frees. After a commit that deletes records, the repository
  attempts `wal_checkpoint(TRUNCATE)`. While another connection reads, the
  checkpoint cannot complete; a warning is logged and it is retried on later
  writes and on close. This reduces, but cannot guarantee the absence of,
  remnants: see [Security](../docs/security.md#retention-and-deletion).
- New directories and files are created with owner-only permissions on POSIX
  systems.

## Pattern membership

A pattern stores at most `MAX_REFERENCES` supporting and contradicting
experience identifiers. Those lists exist for presentation and storage
efficiency only. Dependency tracking is complete and separate: every pattern
version writes one `pattern_membership` record per supporting and per
contradicting experience, indexed by pattern and by experience. Each pattern
write commits the membership difference (deletes, then inserts, in sorted order)
in the same revision-checked transaction, so membership always matches the
pattern's current version. Inserting an identical record and deleting a missing
one are no-ops, which makes retries idempotent. Retired and superseded patterns
keep no members.

Patterns written before membership tracking have `members_indexed` false. One
whose reference lists reached the bound is treated as depending on every
experience in its scope until it is next revised, so a deletion never misses it.
One with complete lists is judged by those lists. Revising either kind writes its
complete membership.

## Deletion and pattern reassessment

`experiences.delete` runs in three steps:

1. **One transaction** deletes the experiences with their observations and
   outcomes, writes content-free tombstones, audit events and outbox events,
   and versions every affected pattern. Affected patterns come from the
   membership records of the deleted experiences, never from the bounded
   reference lists. Each tombstone records the pattern versions current at
   deletion, and analysis evidence of those versions is withdrawn.
2. **Event delivery** publishes the outbox events and records each
   acknowledgement.
3. **Knowledge reassessment** withdraws derived knowledge, then marks the
   tombstones resolved.

Affected patterns are recomputed by running every detector over the complete
surviving history, read newest first in pages of 500 experiences, with their
corrections, observations and outcomes fetched per page. The surviving history
is bounded by `limits.max_reassessment_records`, not by
`limits.max_records_per_run`. When it exceeds that bound the history is not
reassessed partially: the affected patterns get a
`pending_reassessment` version that carries no new evidence, and the
tombstones keep them in `pending_patterns`. Repeating the deletion retries the
reassessment, and a complete discovery also settles them. A partial discovery
(one limited by `max_records_per_run`) never retires a pattern or settles a
pending one, because absence from part of the history is not evidence.
Reassessment is idempotent: a pattern whose recomputed content equals its
current version is left unchanged.

## Model output validation

A rewording of a synthesized claim is accepted only if it keeps every fact of
the original. Both texts are reduced to normalized facts; quantities are
compared as multisets so a repeated number must stay repeated:

| Fact | Rule |
| --- | --- |
| Quantities, including signs, scientific notation, scale words and number words | Same values, same written precision, same count |
| Units and prefixes | Kept with the value; unit names equal their symbols |
| Ranges, ratios, rates, currencies, dates and times of day | Boundaries, denominators and currencies preserved |
| Identifiers and names | Preserved |
| Negation, bounds, hedges and alternatives | Same count of each |
| Certainty and causal wording | Must not be added |
| Conditions and exclusivity | Must not be dropped or weakened |
| Comparisons, order, direction, polarity and outcome | Same sides and direction; the converse of a comparison is accepted |
| Vocabulary | Every content word of the rewording comes from the original, and none is dropped |
| Hidden and control characters | Never accepted |

With `Components(claim_entailment=...)`, an NLI model must then judge
entailment in both directions with at least `ModelConfig.min_claim_entailment`
confidence. Any failure keeps the deterministic claim.

## Detector algorithms

| Detector | Method |
| --- | --- |
| Procedure | Groups step sequences per goal and context; success or failure rate against the alternatives |
| Outcome association | Lift of a condition, or a pair of conditions, over the baseline rate; numeric correlations |
| Preference | Recurring stated preferences in feedback |
| Performance | Conditions under which a metric is consistently higher |
| Trend | Least-squares slope whose 95% interval excludes zero and whose sign survives leaving out any one point; confidence from a t-test on the slope |
| Temporal | UTC time-of-day windows with unusually high failure rates |
| Anomaly | Robust z-score against the median |
| Critical event | Any failure in a critical category |

Each draft carries an `OutcomePolarity`: success-rate claims are beneficial,
failure-rate claims harmful, and metric-level claims neutral.

## Claim confidence

Statistics with a baseline are compared one-sided (is the rate higher than
the baseline?). One stratum uses the two-proportion z-test; several use the
Cochran–Mantel–Haenszel test, so each statistic is compared only with its own
baseline. Statistics without a baseline are excluded from a comparison and
reported as `uncompared_sample_size`; only when no statistic has a baseline is
the Wilson lower bound of the pooled rate used.
