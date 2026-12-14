# Security

LearnWeave stores what organizations learn from their own operations. That data
can be sensitive, and it can also be wrong or hostile. This page describes the
threats LearnWeave is designed for and the controls it applies. To report a
vulnerability, follow the [security policy](https://github.com/smuniharish/learnweave/blob/main/SECURITY.md).

## Threat model

| Threat | Control |
| --- | --- |
| One tenant reads or influences another tenant's knowledge | A mandatory scope on every request and record; per-scope queries, learning, evidence resolution and retrieval |
| A caller performs operations it should not | An `AccessPolicy` consulted by every public operation and every learning-run stage, failing closed, with action classes for reading, writing, governance, promotion and deletion |
| Unverified or false content becomes trusted knowledge | Governance policies, evidence thresholds with independent-source counting, and human review by default |
| A model adds or strengthens facts while rewording a claim | Deterministic validation that the rewording preserves every fact of the original, with fallback to the deterministic claim |
| Deleted experiences keep supporting patterns or knowledge | Patterns recomputed from the complete surviving history or retired with the deletion, held as pending when the history is too large to reassess, and derived knowledge withdrawn for review |
| A deletion record retains the content it erased | Reason codes instead of free text, pseudonymous actors, and content-free tombstones and audit events |
| Data is silently lost in production | Production deployments require a repository that declares `Durability.DURABLE`; undeclared durability fails closed |
| A stale retrieval index resurfaces withdrawn knowledge | Every retrieval hit re-checked against the authoritative record |
| Prompt injection through experience text | Untrusted content is quoted as an inert data block, model output is schema-validated, and models cannot change status or create evidence |
| Credentials leak through logs, errors or prompts | Credential-like keys are refused in context and metadata, text is redacted before reaching a model, and errors name only the component and the error type |
| History is rewritten to hide a decision | Immutable records and versions, plus an audit event written in the same commit |
| A failing dependency causes inconsistent state | External calls run after commits, recorded only when confirmed, and reconciled later |
| Resource exhaustion | Bounded request sizes, payload limits, timeouts, retries and a concurrency limit for external calls |

## Controls in detail

### Scope and access

Scopes are part of every record's identity in storage. A request cannot read a
record from another scope, even when it knows the identifier. Access checks run
before any work, and a refusal does not reveal whether the target exists.
LearnWeave does not authenticate callers: the embedding application
establishes the principal, and the access policy decides.

Authorization fails closed: a policy that raises or returns anything other
than `True` denies the operation. Learning runs re-check every stage with the
principal that started them. `ScopedAccessPolicy` denies everything that no
explicit grant covers, and a `Deployment.PRODUCTION` configuration refuses to
start with the permit-everything development policy or with a repository that
does not declare durable storage.
See [Access control](guides/access-and-events.md).

### Input validation

All requests are validated, immutable models. Identifiers, labels and text have
maximum lengths. Structured payloads are limited in size, and context and
metadata are limited to 64 scalar attributes. Keys that look like credentials
(for example `password`, `token` or `api_key`) are refused in context and
metadata, so secrets do not end up in indexed fields or events. Experience
payloads are stored as provided: do not put secrets in them.

### Model safety

- Untrusted text is redacted, stripped of control characters, length-limited
  and serialized as JSON inside a delimited block. The system prompt instructs
  the model to treat it as data.
- Responses must match a strict JSON schema, and then pass local rules. For
  example, observations drafted by a model are always recorded as inferred and
  unverified, and model wording never changes the evidence references that the
  deterministic synthesis attached.
- A model cannot activate knowledge, change verification or validation status,
  create evidence, or approve a skill. Model-worded skill proposals always
  require human approval.
- Rejected or failed model output falls back to the deterministic path, and the
  fallback is reported.

### Secrets

The model API key is a `SecretStr`. It is sent only in the `Authorization`
header, and never logged or included in errors. LearnWeave's own log messages
contain identifiers and counts, not content. Integration errors never repeat
the text of an external component's error, which may contain request data.

### Retention and deletion

Deleting experiences removes them together with their observations and
outcomes, and records tombstones and audit events that do not copy the deleted
content. The request takes a reason code, not free text, and the actor is kept
as a pseudonymous identifier. In the same transaction, derived patterns are
recomputed from the complete surviving history or retired, or held pending
reassessment when that history is too large to load; evidence from deleted
experiences stops counting. Derived knowledge is then withdrawn for review.
Until that finishes, the tombstones stay unresolved, and repeating the
deletion completes it.

Deletion is logical: once committed, the content can no longer be read,
retrieved or learned from. The SQLite repository also asks SQLite to overwrite
deleted content and clear its write-ahead log, but remnants can remain while
readers or transactions are active, and LearnWeave cannot erase copies in
backups, snapshots, file-system journals or flash media. Deletion does not
reach systems outside LearnWeave's repository either; repeat deletions after
restoring an older backup. See
[Physical erasure](guides/storage.md#physical-erasure).

## Operational guidance

- Set `deployment=Deployment.PRODUCTION` so unsafe defaults fail at startup.
- Keep the SQLite database and its backups on encrypted storage. LearnWeave
  creates new database files readable only by their owner on POSIX systems;
  keep the service account dedicated.
- Use `ScopedAccessPolicy` or your own `AccessPolicy`, never `AllowAllPolicy`,
  wherever more than one caller or tenant exists.
- Keep the default human review for high-risk knowledge, and keep
  `require_proposal_approval=True` for skills that act on production systems.
- Provide model credentials through a secret store or environment variables,
  never through committed files.
