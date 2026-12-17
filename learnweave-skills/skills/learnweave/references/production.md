# Production checklist

Set `deployment=Deployment.PRODUCTION`. LearnWeave then refuses to start
(raising `ConfigurationError`) with `AllowAllPolicy` or a repository that does
not declare `Durability.DURABLE`, so a missing setting fails loudly.

## Contents

- [Configuration](#configuration)
- [Access control](#access-control)
- [Events and deletion delivery](#events-and-deletion-delivery)
- [Scheduling](#scheduling)
- [Model endpoint](#model-endpoint)
- [Checklist](#checklist)

## Configuration

```python
from pathlib import Path

from learnweave import Components, Deployment, LearnWeave, LearnWeaveConfig
from learnweave.config import StorageConfig
from learnweave.core import AccessGrant, Action, ScopedAccessPolicy, SourceKind

policy = ScopedAccessPolicy(
    [
        AccessGrant(
            principal="svc-ingest",
            tenant_id="acme",
            actions=frozenset({Action.READ, Action.WRITE, Action.LEARN}),
        ),
        AccessGrant(
            principal="alice",
            tenant_id="acme",
            namespaces=frozenset({"ops"}),
            actions=frozenset({Action.READ, Action.GOVERN}),
            principal_kind=SourceKind.HUMAN,
        ),
    ]
)
config = LearnWeaveConfig(
    deployment=Deployment.PRODUCTION,
    storage=StorageConfig(path=Path("/var/lib/learnweave/learnweave.db")),
)
lw = LearnWeave(config, components=Components(access_policy=policy))
```

`LearnWeaveConfig` also holds `limits` (`OperationLimits`: concurrency,
timeouts, `max_batch_size`, `max_records_per_run`,
`max_reassessment_records`, `retry`), `detection`, `governance`, `temporal`,
`retrieval` and `model`. Keep the defaults until a measurement says otherwise.

## Access control

LearnWeave authorizes; it does not authenticate. Your application verifies the
caller and passes the identity as each request's `principal`. Every operation
is checked against the policy with an `Action` class (`read`, `write`,
`learn`, `govern`, `delete`, `maintain`) and fails closed with
`AccessDeniedError`.

- Grant service accounts `READ`, `WRITE`, `LEARN` for their tenant.
- Grant reviewers `GOVERN` with `principal_kind=SourceKind.HUMAN`; approval
  requires a human identity, not just permission.
- Grant `DELETE` and `MAINTAIN` (index reconciliation) narrowly.
- Learning runs re-check each stage with the caller's principal.
- Use the tenant for customer isolation and the namespace for domains within
  a customer. Knowing a scope grants nothing.

To delegate to an existing authorization service, subclass `AccessPolicy`
(`allows` and `identify`); see the `learnweave-extend` skill.

## Events and deletion delivery

An `EventSink` passed as `Components(event_sink=...)` receives
`experience.ingested`, `experience.corrected`, `experience.deleted`,
`knowledge.changed` and `learning.run_finished` after each commit. Delivery is
best effort except `experience.deleted`, which is stored with the deletion and
retried until acknowledged:

```python
from learnweave.experiences import DeliverDeletionEventsRequest

await lw.experiences.deliver_deletion_events(DeliverDeletionEventsRequest(scope=scope))
```

Consumers deduplicate by `event.id`.

## Scheduling

Run these from your scheduler; LearnWeave has no background workers.

| Job | Call |
| --- | --- |
| Learn from new experiences | `learning.run(RunLearningRequest(scope=..., idempotency_key=...))` |
| Re-check due knowledge | `temporal.due(...)` then `temporal.reassess(...)` |
| Measure effectiveness | `evaluation.evaluate(...)` after `record_usage` calls accumulate |
| Deliver deletion events | `experiences.deliver_deletion_events(...)` |
| After restoring a backup | `knowledge.reconcile_index(...)` and repeat later deletions |

Use a deterministic `idempotency_key` per scheduled window so a retried run
resumes instead of starting over.

## Model endpoint

Optional. `ModelConfig.from_env()` reads `LEARNWEAVE_LLM_BASE_URL`,
`LEARNWEAVE_LLM_MODEL` and `LEARNWEAVE_LLM_API_KEY` and returns `None` when
they are missing. The key is a `SecretStr`, sent as a bearer token; use
`https` for any non-local endpoint. Model output is drafted text only; it
never activates knowledge or changes evidence.

## Checklist

- [ ] `deployment=Deployment.PRODUCTION`
- [ ] SQLite on local durable storage, or a custom repository declaring `DURABLE`
- [ ] `ScopedAccessPolicy` or a custom `AccessPolicy` with `identify`
- [ ] Every request carries the authenticated `principal`
- [ ] Reviewers identified as `SourceKind.HUMAN`
- [ ] Scheduled learning, reassessment and deletion-event delivery
- [ ] Online SQLite backups with an expiry; deletions replayed after a restore
- [ ] Callers log `RetrievedKnowledge.warnings` and `excluded`
