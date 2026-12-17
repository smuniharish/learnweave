# Access policies and event sinks

## Contents

- [Access policies](#access-policies)
- [Testing a policy](#testing-a-policy)
- [Event sinks](#event-sinks)
- [Deletion events](#deletion-events)

## Access policies

LearnWeave authorizes; your application authenticates. The `principal` on a
request is whatever the host put there, so verify the caller first.

```python
from learnweave.core import AccessCheck, AccessPolicy, Action, Identity, SourceKind


class DirectoryPolicy(AccessPolicy):
    def __init__(self, directory: Directory) -> None:
        self._directory = directory  # your existing authorization service

    async def allows(self, check: AccessCheck) -> bool:
        if check.principal is None:
            return False
        tenant = check.scope.tenant_id
        if check.action in {Action.GOVERN, Action.DELETE, Action.MAINTAIN}:
            return await self._directory.is_admin(check.principal, tenant)
        return await self._directory.is_member(check.principal, tenant)

    async def identify(self, principal: str | None) -> Identity | None:
        if principal is None or not await self._directory.is_person(principal):
            return None
        return Identity(principal=principal, kind=SourceKind.HUMAN)
```

`AccessCheck` carries `principal`, `scope`, `action` and `operation` (for
example `governance.review`). `Action` values are `read`, `write`, `learn`,
`govern`, `delete` and `maintain`.

- **Fail closed.** Anything other than `True`, including an exception, is a
  denial. Deny a missing principal.
- **Implement `identify`.** Approving knowledge and verifying an observation
  as a person require a `SourceKind.HUMAN` identity. The base class
  identifies nobody, so without `identify` every review is refused with
  `AccessDeniedError`.
- **Keep it fast and side-effect free.** It runs on every operation, and on
  each stage of a learning run with the caller's principal. Cache
  directory lookups if they are slow.
- **Don't use the scope as identity.** Knowing a tenant ID must grant
  nothing.
- Prefer the bundled `ScopedAccessPolicy` with `AccessGrant(principal,
  tenant_id, namespaces, actions, principal_kind)` when static grants are
  enough.

`AllowAllPolicy` is for development; `Deployment.PRODUCTION` refuses it.

## Testing a policy

Test through a real instance, so the checks run where LearnWeave calls them:

- an allowed principal can ingest and retrieve;
- a principal of another tenant gets `AccessDeniedError`;
- a request without a principal gets `AccessDeniedError`;
- a non-human principal with `GOVERN` cannot approve knowledge;
- a human reviewer can approve;
- a policy that raises denies.

## Event sinks

```python
from learnweave.core import EventSink, LearnWeaveEvent


class QueueSink(EventSink):
    def __init__(self, producer: Producer) -> None:
        self._producer = producer

    async def publish(self, event: LearnWeaveEvent) -> None:
        await self._producer.send(
            topic=f"learnweave.{event.type}",
            key=event.id,
            value=event.model_dump_json(),
        )
```

Pass it with `Components(event_sink=QueueSink(...))`. `LearnWeaveEvent` has
`type`, `scope`, `subject_id`, `occurred_at`, `data` and `id`.

| `type` | Published when |
| --- | --- |
| `experience.ingested` | An experience is accepted |
| `experience.corrected` | An experience is corrected or superseded |
| `experience.deleted` | An experience is deleted; `data` holds only the reason code |
| `knowledge.changed` | Knowledge gains a version or changes status |
| `learning.run_finished` | A learning run completes, fails or is cancelled |

Events are published after the change commits. Returning from `publish`
acknowledges the event; raising reports a failure. Except for deletions,
delivery is best effort: a failure is logged and never undoes state. Use
`governance.audit_trail` when you need a complete record.

## Deletion events

`experience.deleted` is delivered at least once, because downstream systems
may have to erase their own copies:

- With a sink configured, each deletion stores a pending deletion event in
  the same transaction.
- It is marked delivered only after `publish` returns. Until then it stays
  pending across failures and restarts.
- Redeliver from a scheduler with
  `lw.experiences.deliver_deletion_events(DeliverDeletionEventsRequest(scope=scope))`;
  `lw.experiences.deletion_events(...)` lists pending ones with attempt counts.

So a sink must:

- acknowledge only after every downstream consumer has the event;
- be safe to call twice with the same `event.id`; consumers deduplicate by it;
- never put experience content in the message; the event carries none.
