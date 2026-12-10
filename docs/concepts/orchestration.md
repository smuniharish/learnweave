# Learning runs

`learning.run` executes a bounded sequence of stages for one scope. It is not a
workflow engine or an agent runtime: the stages are fixed per run kind, they run
in process, and every run is recorded.

![Learning run](../assets/diagrams/orchestration-run.png){ .diagram }

## Kinds

| Kind | Stages |
| --- | --- |
| `incremental` | `discover` (within `since`/`until`), `reassess_patterns`, `synthesize`, `index`, `skills` |
| `historical` | The same stages over all experiences; patterns without support are retired. |
| `reassessment` | `reassess` everything in the scope under the `policy` trigger, then `index` and `skills`. |
| `temporal_review` | `temporal_review` of everything due, then `index`. |
| `skills` | `skills` (opportunities and, with `auto_promote`, promotion), then `reconcile_skills`. |
| `reconcile` | `index` and `reconcile_skills`. |

A stage that depends on an earlier one is `skipped` if that one failed. For
example, `synthesize` is skipped when `discover` failed.

## Reliability

| Property | How |
| --- | --- |
| Idempotency | With an `idempotency_key`, repeating a run returns the finished run instead of doing the work again. The key is bound to the request (kind, time window, model wording and principal): reusing it for a different request raises `ConflictError`. |
| Resumability | A run with a key that was interrupted (crash, cancellation, timeout) resumes from the start on the next call. The stages are idempotent, so the work already done is recognized, and `attempts` increments. |
| Serialization | Runs in the same scope run one at a time. A keyed run holds a lease of `run_timeout` plus a grace period, so another process repeating the key gets the running run back instead of running it twice, and takes over only after the lease expires. |
| Timeouts | `limits.run_timeout` bounds the whole run, and `limits.operation_timeout` bounds each external call. A timed-out run ends `partial` if any stage completed, otherwise `failed`. |
| Cancellation | Cancelling the calling task records the run as `cancelled` and re-raises. |
| Retries | External calls (RetrievalLoom, AGSkillManager, the model endpoint) retry transient failures with bounded exponential backoff and random jitter, so many callers do not retry in lockstep. Permanent failures are not retried, and only operations that are safe to repeat are retried. |
| Partial failure | A failed stage is recorded with its error type and later stages continue. The run ends `partial`. Stored experiences and knowledge are never rolled back because an external call failed. |
| Audit | The start and finish of every run, with each stage's status, are audit events. A `learning.run_finished` event is emitted. |

Each `StageResult` carries counts, such as patterns created, knowledge revised
and skills promoted. `learning.get_run` and `learning.runs` return past runs.

## Scheduling

LearnWeave has no scheduler of its own. Call `learning.run` from whatever your
application already uses (cron, a task queue, an orchestrator, or an event
handler after ingestion), with an idempotency key such as the time window, so
retries and duplicate deliveries are safe.
