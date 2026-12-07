"""LearnWeave exception hierarchy.

Every exception raised by LearnWeave derives from `LearnWeaveError`. Messages
never contain payloads, credentials or text returned by external components:
integration failures name only the component and the original exception type.
"""

from __future__ import annotations


class LearnWeaveError(Exception):
    """Base class of every LearnWeave error."""


class ConfigurationError(LearnWeaveError):
    """The configuration or setup is invalid or inconsistent."""


class ClosedError(LearnWeaveError):
    """The LearnWeave instance is not open, or was closed."""


class NotFoundError(LearnWeaveError):
    """A record does not exist in the requested scope."""


class ConflictError(LearnWeaveError):
    """A write conflicts with existing state.

    Raised when an identifier is reused for different content, or when a
    concurrent writer changed a record first.
    """


class AccessDeniedError(LearnWeaveError):
    """The access policy refused the operation."""


class InvalidRequestError(LearnWeaveError):
    """A request is well-formed but not acceptable in the current state."""


class GovernanceError(LearnWeaveError):
    """A governance rule refused a lifecycle transition."""


class InvalidTransitionError(GovernanceError):
    """A lifecycle transition is not allowed from the current state."""


class OptionalDependencyError(LearnWeaveError, ImportError):
    """An enabled capability needs an optional dependency that is not installed."""


class SkillManagementDisabledError(LearnWeaveError):
    """Skill management is disabled in the configuration."""


class StorageError(LearnWeaveError):
    """The authoritative repository failed."""


class IntegrationError(LearnWeaveError):
    """An external component failed.

    Attributes:
        component: Name of the failing component.
        retryable: Whether repeating the call may succeed.
    """

    def __init__(self, component: str, message: str, *, retryable: bool = True) -> None:
        super().__init__(f"{component}: {message}")
        self.component = component
        self.retryable = retryable

    @classmethod
    def wrap(
        cls, component: str, error: BaseException, *, retryable: bool = True
    ) -> IntegrationError:
        """Return a sanitized error naming only the component and the error type."""
        return cls(component, f"call failed ({type(error).__name__})", retryable=retryable)


class RetrievalIntegrationError(IntegrationError):
    """RetrievalLoom failed."""


class SkillIntegrationError(IntegrationError):
    """AGSkillManager failed."""


class ModelIntegrationError(IntegrationError):
    """The model provider failed or returned unusable output."""


class OperationTimeoutError(LearnWeaveError, TimeoutError):
    """An operation exceeded its time limit."""


__all__ = [
    "AccessDeniedError",
    "ClosedError",
    "ConfigurationError",
    "ConflictError",
    "GovernanceError",
    "IntegrationError",
    "InvalidRequestError",
    "InvalidTransitionError",
    "LearnWeaveError",
    "ModelIntegrationError",
    "NotFoundError",
    "OperationTimeoutError",
    "OptionalDependencyError",
    "RetrievalIntegrationError",
    "SkillIntegrationError",
    "SkillManagementDisabledError",
    "StorageError",
]
