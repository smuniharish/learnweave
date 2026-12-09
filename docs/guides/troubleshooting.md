# Troubleshooting

## Errors

Every LearnWeave error derives from `LearnWeaveError`. Messages never include
payloads, credentials or text returned by external components.

| Error | Meaning | What to do |
| --- | --- | --- |
| `ConfigurationError` | The configuration or setup is inconsistent | Fix the configuration; the message names the setting |
| `ClosedError` | The instance is not open or was closed | Use `async with LearnWeave(...)` or call `start()`; a closed instance cannot be reopened, create a new one |
| `NotFoundError` | The record does not exist in this scope | Check the identifier and the scope |
| `ConflictError` | An identifier was reused for different content, or another writer changed the record first | For `expected_version` conflicts, reload and retry |
| `AccessDeniedError` | The access policy refused the operation | Check the principal and the policy |
| `InvalidRequestError` | The request is valid but not acceptable in the current state | Read the message; for example, correct a record that has not been superseded |
| `GovernanceError` | A governance rule refused the transition, for example missing evidence | Add evidence or follow the review path |
| `InvalidTransitionError` | The lifecycle does not allow this transition from the current status | Check the artifact's status |
| `OptionalDependencyError` | An enabled capability needs an extra that is not installed | Install `learnweave[skills]`, or disable skills |
| `SkillManagementDisabledError` | Skill management is disabled | Enable it, or don't call skill operations |
| `StorageError` | The repository failed | Check the database path, permissions and disk |
| `RetrievalIntegrationError` | RetrievalLoom failed | See `retryable`; the authoritative state is unchanged |
| `SkillIntegrationError` | AGSkillManager failed | Run `skills.reconcile` later; nothing is claimed until confirmed |
| `ModelIntegrationError` | The model failed or returned unusable output | The operation falls back where it can; check the endpoint |
| `OperationTimeoutError` | An operation exceeded its time limit | Increase the limit or reduce the batch |

`IntegrationError` subclasses carry `component` and `retryable`.

When `close()` fails to release a resource, it still attempts the others and
raises the first failure, with any further failures attached as notes.
`LearnWeave.state` is then `cleanup_pending`: fix the cause and call `close()`
again, which retries only what is still open.

## Why is knowledge missing from retrieval results?

`RetrievedKnowledge.excluded` lists every result that RetrievalLoom returned but
LearnWeave did not qualify, with a reason:

| Reason | Meaning |
| --- | --- |
| `not_found` | The index refers to an artifact that no longer exists. The index entry is removed. |
| `scope_mismatch` | The record belongs to another scope. This needs a repository that ignores scopes. |
| `not_active` | The artifact is not active, for example suspended or superseded. The index is updated. |
| `stale_index` | The index holds an older version. The index is updated. |
| `not_applicable` | A condition contradicts the request context. |
| `unknown_applicability` | The context does not say whether a condition holds. Add the context, or set `allow_unknown_applicability`. |
| `temporally_invalid` | The artifact is expired, not yet valid or no longer valid. |
| `not_fresh` | The consumer policy requires fresh knowledge, and this artifact is stale or due for review. |
| `consumer_policy` | Type, confidence, evidence strength or risk does not meet the consumer policy. |

Knowledge that is not in `excluded` either was never active, was not
synchronized with the index (check `warnings`), or was not relevant enough for
RetrievalLoom to return it.

## Warnings

Qualified items carry warnings that do not exclude them, such as a review that
is due, unknown applicability that the policy allowed, contradicting knowledge
or contradicting evidence. The result itself carries warnings about index
synchronization failures and warnings reported by RetrievalLoom.

## Knowledge is never activated

The default governance policies require human review. Check
`governance.review_queue` and approve with `governance.review`. Approval also
re-checks the evidence requirement, so knowledge with too few independent
sources or too little evidence strength is refused with `GovernanceError`.

## A skill is not promoted

Call `skills.eligibility` and read the failed checks. Common causes are a
knowledge type that is not procedural, strategic or coordination; no steps; too
few independent sources; a success rate below the threshold; or contradictions.
Eligible proposals then wait for approval if the policy requires it, and are
promoted only by `skills.promote` or a learning run with `auto_promote=True`.

## A learning run stops partway

Read the returned `LearningRun`. Its status is `partial` or `failed`, and each
entry in `stages` has its own status (`completed`, `failed` or `skipped`) and a
`detail` message. Stages that depend on a failed stage are skipped, and
earlier stages remain committed. Run again with the same `idempotency_key` to
resume the unfinished stages.
