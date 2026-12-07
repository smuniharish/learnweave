"""Audit, events, access policy and the shared runtime services of all domains."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, ClassVar, override

from pydantic import AwareDatetime

from learnweave.core.models import FrozenModel, Identifier, SafeMetadata, Scope, new_id
from learnweave.errors import AccessDeniedError
from learnweave.repositories.base import IndexValues, Insert, Record, Store, index_of

if TYPE_CHECKING:
    from collections.abc import Callable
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


class AccessPolicy(ABC):
    """Decides whether a caller may perform an operation in a scope.

    Implement this to connect LearnWeave to your identity and tenancy model.
    """

    @abstractmethod
    async def allows(self, check: AccessCheck) -> bool:
        """Return whether the operation is permitted."""


class AllowAllPolicy(AccessPolicy):
    """Permits every operation; suitable for single-tenant embedded use."""

    @override
    async def allows(self, check: AccessCheck) -> bool:
        return True


class LearnWeaveEvent(FrozenModel):
    """A notification that LearnWeave state changed.

    Attributes:
        type: Event type such as ``knowledge.status_changed``.
        scope: Scope of the subject.
        subject_id: Identifier of the changed record.
        occurred_at: When the change was committed.
        data: Small, non-sensitive event details.
    """

    type: str
    scope: Scope
    subject_id: str
    occurred_at: AwareDatetime
    data: SafeMetadata = {}


class EventSink(ABC):
    """Receives LearnWeave events after their changes are committed.

    Delivery is best effort: failures are logged and never undo state.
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
    """

    KIND: ClassVar[str] = "audit_event"
    subject_kind: str
    subject_id: str
    action: str
    actor: str
    at: AwareDatetime
    reason: str | None = None
    details: SafeMetadata = {}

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
        """Raise `AccessDeniedError` unless the access policy permits the operation."""
        check = AccessCheck(principal=principal, scope=scope, action=action, operation=operation)
        if not await self.access_policy.allows(check):
            raise AccessDeniedError(f"{operation} is not permitted in this scope")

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
    ) -> Insert:
        """Return the insert of one audit event, to be committed with the change."""
        event = AuditEvent(
            id=new_id("aud"),
            scope=scope,
            subject_kind=subject_kind,
            subject_id=subject_id,
            action=action,
            actor=actor,
            at=self.clock(),
            reason=reason,
            details=details or {},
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
