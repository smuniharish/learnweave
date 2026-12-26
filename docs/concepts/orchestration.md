# Learning runs

`learning.run` executes a bounded sequence of stages for one scope. It is not a
workflow engine or an agent runtime: the stages are fixed per run kind, they run
in process, and every run is recorded.

![Learning run](../assets/diagrams/orchestration-run.png){ .diagram }

## Kinds

| Kind | Stages |
| --- | --- |
| `incremental` | `discover` (within `since`/`until`), `reassess_patterns`, `synthesize`, `index` |
| `historical` | The same stages over all experiences; patterns without support are retired. |
| `reassessment` | `reassess` everything in the scope under the `policy` trigger, then `index`. |
| `temporal_review` | `temporal_review` of everything due, then `index`. |
| `reconcile` | `index`: reconcile the retrieval index with authoritative state. |

A stage that depends on an earlier one is `skipped` if that one failed. For
example, `synthesize` is skipped when `discover` failed.

## Reliability

| Property | How |
| --- | --- |
| Idempotency | With an `idempotency_key`, repeating a run returns the finished run instead of doing the work again. The key is bound to the request (kind, time window, model wording and principal): reusing it for a different request raises `ConflictError`. |
| Resumability | A run with a key that was interrupted (crash, cancellation, timeout) resumes from the start on the next call. The stages are idempotent, so the work already done is recognized, and `attempts` increments. |
| Serialization | Runs in the same scope run one at a time, also across processes sharing a repository. Each run holds a scope lease stored in the repository for `run_timeout` plus a 30-second grace period. Another process starting a run in that scope gets `ConflictError`, or, when it repeats the key of the running run, gets that run back instead of running it twice. A crashed holder's lease is taken over after it expires. |
| Timeouts | `limits.run_timeout` bounds the whole run, and `limits.operation_timeout` bounds each external call. A timed-out run ends `partial` if any stage completed, otherwise `failed`. |
| Cancellation | Cancelling the calling task records the run as `cancelled` and re-raises. |
| Retries | External calls (RetrievalLoom, the model endpoint) retry transient failures with bounded exponential backoff and random jitter, so many callers do not retry in lockstep. Permanent failures are not retried, and only operations that are safe to repeat are retried. |
| Partial failure | A failed stage is recorded with its error type and later stages continue. The run ends `partial`. Stored experiences and knowledge are never rolled back because an external call failed. |
| Audit | The start and finish of every run, with each stage's status, are audit events. A `learning.run_finished` event is emitted. |

Each `StageResult` carries counts, such as patterns created, knowledge revised
and documents indexed. `learning.get_run` and `learning.runs` return past runs.
They also expose stage results already saved for a running attempt. An expired
attempt's completed stages are progress records, not instructions to skip work:
a resumed attempt replays the stages against authoritative state.

When discovery exceeds `limits.max_records_per_run`, it publishes no patterns,
reports the number of experiences loaded, and skips dependent stages. Index
reconciliation can still run. A reconciliation report with failed entries
also marks the stage failed, even when some entries were synchronized. These
runs are not reported as completed. After raising the limit or fixing the
dependency, use a new idempotency key to rerun a finished partial run.

Scheduled reassessment covers every artifact in the scope in batches of
`limits.max_reassessment_records`. Progress is saved after each batch, so a
crash repeats at most one batch, and the stage reports `reassessed`, `changed`
and `batches`. A direct `temporal.reassess` without artifact ids processes one
batch per call and returns `complete=False` while more remain; call it again
to continue. Temporal review pages through the scope and keeps only the most
urgent `limit` artifacts in memory.

Only active knowledge is indexed, and a run produces knowledge that is still
waiting for review, so a first run usually reports `indexed: 0`. Knowledge is
indexed the moment a reviewer activates it; the index stage of a later run
only repairs anything that fell out of step.

`learning.run_finished` carries the run identifier, kind, status, attempt count,
and elapsed seconds since the first attempt started. A host can forward those
events and aggregate stage counts without installing an observability SDK.

## Scheduling

LearnWeave has no scheduler of its own. Call `learning.run` from whatever your
application already uses (cron, a task queue, an orchestrator, or an event
handler after ingestion), with an idempotency key such as the time window, so
retries and duplicate deliveries are safe.
