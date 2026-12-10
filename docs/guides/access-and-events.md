# Access control and events

## Scopes

Every request carries a `Scope(tenant_id=..., namespace=...)`, and every record
is stored under exactly one scope. Reads, searches, learning runs and retrieval
never cross scopes: patterns are discovered per scope, evidence and knowledge
are resolved per scope, and the RetrievalLoom index is queried with the same
scope. Use the tenant for isolation between customers, and the namespace for
separate domains within one customer, such as `ops` and `support`.

## Who is responsible for what

LearnWeave **authorizes** operations; it does not **authenticate** callers.
The host application verifies who the caller is (with sessions, tokens, mTLS
or whatever it already uses) and passes that identity as the request's
`principal`. LearnWeave then asks its access policy whether that principal may
perform the operation in the request's scope. A scope is a data boundary, never
proof of identity: knowing a tenant identifier grants nothing.

![Security model](../assets/diagrams/security-model.png){ .diagram }

Every public operation calls the policy before doing any work, with the
principal, the scope, an action class (`read`, `write`, `learn`, `govern`,
`promote`, `delete`, `maintain`) and the operation name, such as
`governance.review`. The check **fails closed**: a policy that raises, or
returns anything other than `True`, denies the operation. A refusal raises
`AccessDeniedError` with a message that does not reveal whether the target
exists.

Learning runs keep the caller's authority. Each stage of a run is authorized
again with the principal that started the run, so a run cannot do what its
caller could not do directly, such as promoting skills without `promote`
permission. A denied stage is recorded as failed, stages that depend on it are
skipped, and the run finishes as partial or failed.

## Choosing a policy

| Policy | Behaviour | Use it for |
| --- | --- | --- |
| `ScopedAccessPolicy` | Denies everything except operations covered by an explicit `AccessGrant` | Multi-tenant services and any production deployment |
| `DenyAllPolicy` | Denies everything | A locked-down placeholder while wiring a deployment |
| `AllowAllPolicy` | Permits everything | Development, tests and single-user notebooks |
| Your own `AccessPolicy` | Whatever your identity system decides | Delegating to an existing authorization service |

`AllowAllPolicy` remains the default so that a notebook or a test works without
setup. It performs **no authorization at all**, which is why production
deployments refuse it.

### Production configuration

Set `deployment=Deployment.PRODUCTION`. LearnWeave then refuses to start with
`AllowAllPolicy` or with a repository that does not declare
`Durability.DURABLE` (such as in-memory storage), so a missing setting fails
loudly instead of silently running without protection:

```python
from pathlib import Path

from learnweave import Components, Deployment, LearnWeave, LearnWeaveConfig
from learnweave.config import StorageConfig
from learnweave.core import AccessGrant, Action, ScopedAccessPolicy, SourceKind

READ_WRITE = frozenset({Action.READ, Action.WRITE, Action.LEARN})

policy = ScopedAccessPolicy(
    [
        # The ingestion service may write and learn for one tenant.
        AccessGrant(principal="svc-ingest", tenant_id="acme", actions=READ_WRITE),
        # A reviewer may govern and promote, but only in the "ops" namespace.
        AccessGrant(
            principal="alice",
            tenant_id="acme",
            namespaces=frozenset({"ops"}),
            actions=frozenset({Action.READ, Action.GOVERN, Action.PROMOTE}),
            # Established by your identity provider: alice is a person.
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

Requests without a principal, principals without a grant, and grants for
another tenant or namespace are all denied.

### Human decisions

Approving or rejecting knowledge and skill proposals, and verifying an
observation as a person, are human decisions. Permission alone is not enough:
`AccessPolicy.identify` must also report the principal as `SourceKind.HUMAN`.
`ScopedAccessPolicy` reports the `principal_kind` declared on the principal's
grants (conflicting declarations identify nobody), `AllowAllPolicy` treats every
named principal as a human, and the base class identifies nobody, so a policy
that does not implement `identify` refuses all human decisions. A failing
`identify` also refuses them.

### Development configuration

```python
from learnweave import LearnWeave, LearnWeaveConfig

# In-memory storage and AllowAllPolicy: nothing persists and nothing is checked.
async with LearnWeave(LearnWeaveConfig()) as lw:
    ...
```

### A custom policy

Implement `AccessPolicy` to delegate to an existing authorization service:

```python
from learnweave.core import AccessCheck, AccessPolicy, Action, Identity, SourceKind


class TenantPolicy(AccessPolicy):
    def __init__(self, grants: dict[str, set[str]], governors: set[str]) -> None:
        self._grants = grants
        self._governors = governors

    async def allows(self, check: AccessCheck) -> bool:
        if check.principal is None or check.scope.tenant_id not in self._grants.get(
            check.principal, set()
        ):
            return False
        if check.action in {Action.GOVERN, Action.PROMOTE, Action.DELETE}:
            return check.principal in self._governors
        return True

    async def identify(self, principal: str | None) -> Identity | None:
        # Only governors are known to be people; everyone else stays unidentified.
        if principal is None or principal not in self._governors:
            return None
        return Identity(principal=principal, kind=SourceKind.HUMAN)
```

Keep policies fast and side-effect free; they run on every operation.

## Events

Implement `EventSink` to react to changes, for example to notify reviewers or
start a learning run after ingestion:

```python
from learnweave.core import EventSink, LearnWeaveEvent


class QueueSink(EventSink):
    async def publish(self, event: LearnWeaveEvent) -> None:
        await queue.put(event.model_dump(mode="json"))
```

Events are published after their change is committed. Each carries its type,
the scope, the subject identifier, the time and small non-sensitive details.
The event types are:

| Type | Published when |
| --- | --- |
| `experience.ingested` | An experience is accepted |
| `experience.corrected` | An experience is corrected or superseded |
| `experience.deleted` | An experience is deleted (details hold only the reason code) |
| `knowledge.changed` | A knowledge artifact gains a version or changes status |
| `learning.run_finished` | A learning run completes, fails or is cancelled |
| `skill.proposed` | A skill promotion proposal is created |
| `skill.proposal_decided` | A proposal is approved or rejected |
| `skill.synchronized` | A linked skill is synchronized with its knowledge |

Delivery is best effort for every type except `experience.deleted`: a failing
sink is logged and never undoes state. Use the audit trail, not events, when
you need a complete record.

`experience.deleted` is delivered at least once, because downstream systems
may have to erase their own copies. When a sink is configured, the deletion
commits a `DeletionEvent` in the same transaction as the deletion itself. The
event is marked delivered only after `publish` returns; until then it stays
pending across failures and restarts:

```python
from learnweave.experiences import DeliverDeletionEventsRequest

report = await lw.experiences.deliver_deletion_events(
    DeliverDeletionEventsRequest(scope=scope)
)
```

Run this periodically, for example from the same scheduler that runs learning.
`DeletionImpact.events_pending` and `report.failed` name events that are still
pending, and `lw.experiences.deletion_events` lists them with their attempt
count and the type of the last error. A sink may receive the same event more
than once, for example when the acknowledgement could not be stored, so
consumers should deduplicate by `event.id`. Fan-out to several consumers is the
sink's responsibility: acknowledge only after every consumer has the event.