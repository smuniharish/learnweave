# Access control and events

## Scopes

Every request carries a `Scope(tenant_id=..., namespace=...)`, and every record
is stored under exactly one scope. Reads, searches, learning runs and retrieval
never cross scopes: patterns are discovered per scope, evidence and knowledge
are resolved per scope, and the RetrievalLoom index is queried with the same
scope. Use the tenant for isolation between customers, and the namespace for
separate domains within one customer, such as `ops` and `support`.

## Access policy

By default, `AllowAllPolicy` permits everything. That is appropriate when
LearnWeave is embedded in a single-tenant service that authorizes its callers
before calling LearnWeave. To enforce permissions inside LearnWeave, implement
`AccessPolicy`:

```python
from learnweave import Components, LearnWeave
from learnweave.core import AccessCheck, AccessPolicy, Action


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


lw = LearnWeave(config, components=Components(access_policy=TenantPolicy(grants, governors)))
```

Every public operation calls the policy before doing any work, with the
request's `principal`, scope, an action class (`read`, `write`, `learn`,
`govern`, `promote`, `delete`, `maintain`) and the operation name, such as
`governance.review`. A refusal raises `AccessDeniedError` with a message that
does not reveal whether the target exists.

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
| `knowledge.changed` | A knowledge artifact gains a version or changes status |
| `learning.run_finished` | A learning run completes, fails or is cancelled |
| `skill.proposed` | A skill promotion proposal is created |
| `skill.proposal_decided` | A proposal is approved or rejected |
| `skill.synchronized` | A linked skill is synchronized with its knowledge |

Delivery is best effort: a failing sink is logged and never undoes state. Use
the audit trail, not events, when you need a complete record.
