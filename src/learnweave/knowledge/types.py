"""Knowledge classification and lifecycle states."""

from __future__ import annotations

from enum import StrEnum


class KnowledgeType(StrEnum):
    """Dimension of learned knowledge."""

    DECLARATIVE = "declarative"
    """A fact about the world or a system."""
    PROCEDURAL = "procedural"
    """How to perform a task or recover from a situation."""
    STRATEGIC = "strategic"
    """Which approach works better under which conditions."""
    BEHAVIORAL = "behavioral"
    """How an actor, system or process tends to behave."""
    CONSTRAINT = "constraint"
    """A limit or rule that must be respected."""
    TOOL = "tool"
    """Reliability, cost or behaviour of a tool."""
    FAILURE = "failure"
    """A recurring failure mode and its conditions."""
    SUCCESS = "success"
    """Conditions that lead to success."""
    PREFERENCE = "preference"
    """A stated or observed preference."""
    COORDINATION = "coordination"
    """How several actors or steps should work together."""


class KnowledgeStatus(StrEnum):
    """Governance state of a knowledge artifact version."""

    CANDIDATE = "candidate"
    ASSESSED = "assessed"
    PENDING_REVIEW = "pending_review"
    VALIDATED = "validated"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    RETIRED = "retired"
    REVOKED = "revoked"
    SUPERSEDED = "superseded"
    REJECTED = "rejected"

    @property
    def is_terminal(self) -> bool:
        """Return whether no further transition is possible."""
        return self in _TERMINAL


_TERMINAL = frozenset(
    {
        KnowledgeStatus.RETIRED,
        KnowledgeStatus.REVOKED,
        KnowledgeStatus.SUPERSEDED,
        KnowledgeStatus.REJECTED,
    }
)

ALLOWED_TRANSITIONS: dict[KnowledgeStatus, frozenset[KnowledgeStatus]] = {
    KnowledgeStatus.CANDIDATE: frozenset({KnowledgeStatus.ASSESSED, KnowledgeStatus.REJECTED}),
    KnowledgeStatus.ASSESSED: frozenset(
        {
            KnowledgeStatus.ASSESSED,
            KnowledgeStatus.PENDING_REVIEW,
            KnowledgeStatus.VALIDATED,
            KnowledgeStatus.REJECTED,
        }
    ),
    KnowledgeStatus.PENDING_REVIEW: frozenset(
        {
            KnowledgeStatus.ASSESSED,
            KnowledgeStatus.PENDING_REVIEW,
            KnowledgeStatus.VALIDATED,
            KnowledgeStatus.REJECTED,
        }
    ),
    KnowledgeStatus.VALIDATED: frozenset(
        {
            KnowledgeStatus.ASSESSED,
            KnowledgeStatus.ACTIVE,
            KnowledgeStatus.PENDING_REVIEW,
            KnowledgeStatus.SUSPENDED,
            KnowledgeStatus.RETIRED,
            KnowledgeStatus.REVOKED,
        }
    ),
    KnowledgeStatus.ACTIVE: frozenset(
        {
            KnowledgeStatus.ACTIVE,
            KnowledgeStatus.PENDING_REVIEW,
            KnowledgeStatus.SUSPENDED,
            KnowledgeStatus.RETIRED,
            KnowledgeStatus.REVOKED,
            KnowledgeStatus.SUPERSEDED,
        }
    ),
    KnowledgeStatus.SUSPENDED: frozenset(
        {
            KnowledgeStatus.ASSESSED,
            KnowledgeStatus.PENDING_REVIEW,
            KnowledgeStatus.ACTIVE,
            KnowledgeStatus.RETIRED,
            KnowledgeStatus.REVOKED,
            KnowledgeStatus.SUPERSEDED,
        }
    ),
    KnowledgeStatus.RETIRED: frozenset(),
    KnowledgeStatus.REVOKED: frozenset(),
    KnowledgeStatus.SUPERSEDED: frozenset(),
    KnowledgeStatus.REJECTED: frozenset(),
}
"""Lifecycle transitions governance permits."""

WITHDRAWN = frozenset(
    {
        KnowledgeStatus.SUSPENDED,
        KnowledgeStatus.RETIRED,
        KnowledgeStatus.REVOKED,
        KnowledgeStatus.SUPERSEDED,
    }
)
"""States in which previously usable knowledge must no longer be consumed."""
