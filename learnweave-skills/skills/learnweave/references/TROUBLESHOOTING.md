# Troubleshooting

Start with the symptom. Each row gives the most common cause first.

## Contents

- [Nothing was learned](#nothing-was-learned)
- [Retrieval returns nothing](#retrieval-returns-nothing)
- [Errors](#errors)
- [Learning runs](#learning-runs)
- [Ingestion and deletion](#ingestion-and-deletion)

## Nothing was learned

| Symptom | Cause | Fix |
| --- | --- | --- |
| `knowledge.list` is empty after `learning.run` | Fewer than five similar experiences, fewer than two `source_id`s, or no outcomes | Ingest more, from real sources, with `outcome=OutcomeInput(...)` |
| Artifacts stay `assessed` | Evidence below the governance policy | Read `status_reason`; see [governance.md](governance.md) |
| Preference knowledge stays `assessed` | Unverified statements give weak evidence | Record a person's own preference as `VerificationStatus.VERIFIED`, or add a preference policy |
| `patterns.list` is empty | The default detectors don't fit your data | Check `context` keys and outcomes; a custom detector is a `learnweave-extend` task |
| Run status `partial` | A stage failed or was denied | Read `run.stages[*].detail`; rerun with the same `idempotency_key` |

## Retrieval returns nothing

Print `result.excluded` and `result.warnings` first.

| Symptom | Cause | Fix |
| --- | --- | --- |
| `unknown_applicability` | `context` lacks an attribute a condition needs | Pass it, for example `context={"actor": "customer-42"}` |
| `not_applicable` | The context contradicts a condition | Correct behaviour; the knowledge is for another case |
| `not_active` | Not approved yet, or suspended | `governance.review_queue` and `governance.review` |
| `excluded` and `items` both empty, warning `retrieval lexical_only` | The default engine only matches shared words, and the query shares none with active knowledge | Reword the query, or pass a RetrievalLoom engine with an embedding model |
| `excluded` and `items` both empty | Nothing active matched the query, or the index is out of sync | Check `knowledge.list`; run `knowledge.reconcile_index` |
| Items disappear after a restart with your own engine | Your engine lost its index | `knowledge.reconcile_index` |

## Errors

| Error | Usual cause | Fix |
| --- | --- | --- |
| `ConfigurationError` at start | Production with `AllowAllPolicy` or non-durable storage; or an inconsistent setting | Follow the message; see [production.md](production.md) |
| `ClosedError` | Using an instance after `close()` | Create a new `LearnWeave` |
| `AccessDeniedError` | The principal lacks a grant for this scope and action, or a review was made by a principal not identified as human | Check the `principal` and grants; reviewers need `principal_kind=SourceKind.HUMAN` |
| `GovernanceError` on approve | The artifact is not `pending_review` (approving active knowledge again is an error), or its evidence no longer meets the policy | Check `artifact.status`; collect more evidence |
| `ConflictError` | Stale `expected_version` | Re-read with `knowledge.get` and retry |
| `InvalidTransitionError` | The lifecycle forbids the change from this status | Check `artifact.status` |
| `NotFoundError` | Wrong identifier or wrong scope | Use the scope the record was created in |
| `pydantic.ValidationError` | A request field is wrong, such as a naive datetime | Use timezone-aware datetimes and the documented field names |
| `StorageError` | Bad path, permissions, disk full, newer database version | Fix the cause; nothing was written |
| `RetrievalIntegrationError` / `ModelIntegrationError` | An integration failed | Check `retryable`; stored state is unchanged |
| `OperationTimeoutError` | Batch too large for `limits.operation_timeout` | Smaller batches or a higher limit |

## Learning runs

`learning.run` returns a `LearningRun` whose `stages` each report `completed`,
`failed` or `skipped` with a `detail`. Earlier stages stay committed. Repeat
the request with the same `idempotency_key` to resume; a new key starts a new
run. The index stage reports `indexed: 0` while new knowledge waits for review:
only active knowledge is indexed, and activation indexes it immediately.

## Ingestion and deletion

| Symptom | Cause | Fix |
| --- | --- | --- |
| `IngestStatus.duplicate` | Same `(source_id, external_id)` and same content | Nothing to do |
| `IngestStatus.conflict` | Same `(source_id, external_id)`, different content | Use `experiences.correct` to fix a recorded experience |
| `DeletionImpact.not_found` lists the reference | Wrong `source_id`/`external_id` pair or scope | Use the pair the experience was ingested with |
| `DeletionImpact.pending_patterns` not empty | Surviving history exceeds `limits.max_reassessment_records` | Raise the limit, then repeat the deletion |
| `events_pending` not empty | The event sink failed | Run `experiences.deliver_deletion_events` later |
