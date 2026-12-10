"""Audit, events, access policy and the shared runtime services of all domains."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, ClassVar, override

from pydantic import AwareDatetime, Field

from learnweave.core.models import (
    FrozenModel,
    Identifier,
    SafeMetadata,
    Scope,
    SourceKind,
    monotonic_stamp,
    new_id,
)
from learnweave.errors import AccessDeniedError
from learnweave.repositories.base import IndexValues, Insert, Record, Store, index_of

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from datetime import datetime

    from learnweave.config import LearnWeaveConfig
    from learnweave.core.resilience import ExternalCaller

logger = logging.getLogger("learnweave")


class Action(StrEnum):
    """Operation classes checked by the access policy."""

    READ = "read"
    WRITE = "write"
    LEARN = "learn"
    GOVERN = "govern"
    PROMOTE = "promote"
    DELETE = "delete"
    MAINTAIN = "maintain"


class AccessCheck(FrozenModel):
    """One access decision request.

    Attributes:
        principal: Caller identity from the request, if any.
        scope: Target scope.
        action: Operation class.
        operation: Public operation name, such as ``knowledge.retrieve``.
    """

    principal: Identifier | None
    scope: Scope
    action: Action
    operation: str


class Identity(FrozenModel):
    """Authenticated identity behind a request principal.

    Attributes:
        principal: Authenticated principal identifier.
        kind: What the principal is; only ``human`` principals can make
            human decisions such as approving knowledge.
    """

    principal: Identifier
    kind: SourceKind


class AccessPolicy(ABC):
    """Decides whether a caller may perform an operation in a scope.

    Implement this to connect LearnWeave to your identity and tenancy model.
    LearnWeave does not authenticate callers: ``principal`` is whatever the
    host application put on the request, so the host must authenticate the
    caller before passing its identity. A scope is a data boundary, never
    proof of identity.

    LearnWeave treats an exception or any result other than ``True`` as a
    denial.
    """

    @abstractmethod
    async def allows(self, check: AccessCheck) -> bool:
        """Return whether the operation is permitted."""

    async def identify(self, principal: str | None) -> Identity | None:  # noqa: ARG002
        """Return the authenticated identity of ``principal``, or ``None`` if unknown.

        Human decisions, such as approving knowledge or verifying an
        observation as a person, are recorded under this identity and are
        refused unless it is a ``human`` identity. The default knows no
        identities, so such decisions are refused.
        """
        return None


class AllowAllPolicy(AccessPolicy):
    """Permits every operation without any authorization.

    Intended for development, tests and single-user embedded processes. It is
    the default only in development deployments; production deployments
    reject it. It trusts every non-empty principal as a human identity.
    """

    @override
    async def allows(self, check: AccessCheck) -> bool:
        return True

    @override
    async def identify(self, principal: str | None) -> Identity | None:
        return None if principal is None else Identity(principal=principal, kind=SourceKind.HUMAN)


class DenyAllPolicy(AccessPolicy):
    """Denies every operation; useful as a locked-down placeholder."""

    @override
    async def allows(self, check: AccessCheck) -> bool:
        return False


class AccessGrant(FrozenModel):
    """Permission for one principal to perform actions in a tenant.

    Attributes:
        principal: Authenticated caller identity the grant applies to.
        tenant_id: Tenant the grant covers.
        namespaces: Namespaces the grant covers; empty covers every
            namespace of the tenant.
        actions: Permitted operation classes.
        principal_kind: What the principal is, as established by the host's
            authentication; ``None`` when unknown. Human decisions require a
            ``human`` principal.
    """

    principal: Identifier
    tenant_id: Identifier
    namespaces: frozenset[Identifier] = frozenset()
    actions: Annotated[frozenset[Action], Field(min_length=1)]
    principal_kind: SourceKind | None = None

    def covers(self, check: AccessCheck) -> bool:
        """Return whether this grant permits ``check``."""
        return (
            check.principal == self.principal
            and check.scope.tenant_id == self.tenant_id
            and (not self.namespaces or check.scope.namespace in self.namespaces)
            and check.action in self.actions
        )


class ScopedAccessPolicy(AccessPolicy):
    """Deny-by-default policy that permits only explicitly granted operations.

    Requests without a principal are denied, as is every operation that no
    grant covers, so tenants and namespaces are isolated unless a grant
    joins them.

    Args:
        grants: Permissions to allow.
    """

    def __init__(self, grants: Iterable[AccessGrant]) -> None:
        self._grants: dict[str, tuple[AccessGrant, ...]] = {}
        for grant in grants:
            self._grants[grant.principal] = (*self._grants.get(grant.principal, ()), grant)

    @override
    async def allows(self, check: AccessCheck) -> bool:
        if check.principal is None:
            return False
        return any(grant.covers(check) for grant in self._grants.get(check.principal, ()))

    @override
    async def identify(self, principal: str | None) -> Identity | None:
        kinds = {
            grant.principal_kind
            for grant in self._grants.get(principal or "", ())
            if grant.principal_kind is not None
        }
        # Conflicting declarations identify nobody.
        if principal is None or len(kinds) != 1:
            return None
        return Identity(principal=principal, kind=kinds.pop())


class LearnWeaveEvent(FrozenModel):
    """A notification that LearnWeave state changed.

    Attributes:
        type: Event type such as ``knowledge.status_changed``.
        scope: Scope of the subject.
        subject_id: Identifier of the changed record.
        occurred_at: When the change was committed.
        data: Small, non-sensitive event details.
        id: Stable identifier of a durably delivered event, such as
            ``experience.deleted``; such events are delivered at least once,
            so consumers deduplicate by it. ``None`` for best-effort events.
    """

    type: str
    scope: Scope
    subject_id: str
    occurred_at: AwareDatetime
    data: SafeMetadata = {}
    id: str | None = None


class EventSink(ABC):
    """Receives LearnWeave events after their changes are committed.

    Returning normally acknowledges the event. Most events are best effort:
    failures are logged and never undo state. ``experience.deleted`` events
    are durable: they are retried until acknowledged and may be delivered
    more than once.
    """

    @abstractmethod
    async def publish(self, event: LearnWeaveEvent) -> None:
        """Deliver one event."""


class AuditEvent(Record):
    """Append-only record of a state change or decision.

    Attributes:
        subject_kind: Kind of the affected record.
        subject_id: Identifier of the affected record.
        action: What happened, such as ``knowledge.activated``.
        actor: Who or what caused it.
        at: When it happened.
        reason: Human-readable justification.
        details: Non-sensitive details.
        sequence: Order among events recorded at the same time, such as the
            events of one commit; their identifiers may be deterministic and
            so do not sort in creation order.
    """

    KIND: ClassVar[str] = "audit_event"
    subject_kind: str
    subject_id: str
    action: str
    actor: str
    at: AwareDatetime
    reason: str | None = None
    details: SafeMetadata = {}
    sequence: int = 0

    @override
    def index_values(self) -> IndexValues:
        return index_of(subject=self.subject_id)


@dataclass(slots=True)
class Runtime:
    """Services shared by all LearnWeave domains."""

    config: LearnWeaveConfig
    store: Store
    clock: Callable[[], datetime]
    caller: ExternalCaller
    access_policy: AccessPolicy
    event_sink: EventSink | None

    async def authorize(
        self, principal: str | None, scope: Scope, action: Action, operation: str
    ) -> None:
        """Raise `AccessDeniedError` unless the access policy permits the operation.

        Fails closed: a policy that raises, or returns anything but ``True``,
        denies the operation.

        Raises:
            ClosedError: The owning instance is closing or closed.
            AccessDeniedError: The policy does not permit the operation.
        """
        self.store.require_open()
        check = AccessCheck(principal=principal, scope=scope, action=action, operation=operation)
        try:
            allowed = await self.access_policy.allows(check)
        except Exception as error:
            logger.error(
                "access policy failed; denying",
                extra={"operation": operation, "error": type(error).__name__},
            )
            raise AccessDeniedError(f"{operation} is not permitted: access check failed") from error
        if allowed is not True:
            raise AccessDeniedError(f"{operation} is not permitted in this scope")

    async def identify(self, principal: str | None) -> Identity | None:
        """Return the identity the access policy establishes for ``principal``.

        A failing lookup, an identity for a different principal, or a value
        that is not an `Identity` all count as unknown.
        """
        if principal is None:
            return None
        try:
            identity = await self.access_policy.identify(principal)
        except Exception as error:
            logger.error(
                "identity lookup failed; treating the principal as unidentified",
                extra={"error": type(error).__name__},
            )
            return None
        if not isinstance(identity, Identity) or identity.principal != principal:
            return None
        return identity

    async def human(self, principal: str | None, operation: str) -> str:
        """Return the authenticated human principal making a human decision.

        The identity comes from the access policy, never from the request
        body, so a caller cannot record a decision under another name.

        Raises:
            AccessDeniedError: The principal is unknown, could not be
                identified, or is not a human.
        """
        identity = await self.identify(principal)
        if identity is None:
            raise AccessDeniedError(f"{operation} requires an authenticated human principal")
        if identity.kind is not SourceKind.HUMAN:
            raise AccessDeniedError(
                f"{operation} is a human decision; a {identity.kind.value} principal cannot make it"
            )
        return identity.principal

    def audit(
        self,
        scope: Scope,
        *,
        subject_kind: str,
        subject_id: str,
        action: str,
        actor: str,
        reason: str | None = None,
        details: dict[str, str | int | float | bool | None] | None = None,
        event_id: str | None = None,
    ) -> Insert:
        """Return the insert of one audit event, to be committed with the change.

        A deterministic ``event_id`` makes the audit part of an idempotent
        write: a concurrent writer recording a different event under the
        same id fails with `ConflictError` instead of adding a second record.
        """
        event = AuditEvent(
            id=event_id or new_id("aud"),
            scope=scope,
            subject_kind=subject_kind,
            subject_id=subject_id,
            action=action,
            actor=actor,
            at=self.clock(),
            reason=reason,
            details=details or {},
            sequence=monotonic_stamp(),
        )
        return Store.insert(event)

    async def emit(
        self,
        event_type: str,
        scope: Scope,
        subject_id: str,
        **data: str | int | float | bool | None,
    ) -> None:
        """Publish an event, logging and ignoring delivery failures."""
        if self.event_sink is None:
            return
        event = LearnWeaveEvent(
            type=event_type, scope=scope, subject_id=subject_id, occurred_at=self.clock(), data=data
        )
        try:
            await self.event_sink.publish(event)
        except Exception as error:
            logger.warning(
                "event delivery failed", extra={"event": event_type, "error": type(error).__name__}
            )
