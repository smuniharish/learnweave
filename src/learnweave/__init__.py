"""LearnWeave: evidence-backed, context-aware learning from experience.

Knowledge is an evidence-backed claim with context, applicability, temporal
validity, provenance and a history of reassessment.
"""

import logging as _logging
from importlib.metadata import version as _version

from learnweave.api import Components, LearnWeave, LifecycleState
from learnweave.config import Deployment, LearnWeaveConfig
from learnweave.core.models import Scope
from learnweave.errors import (
    AccessDeniedError,
    ClosedError,
    ConfigurationError,
    ConflictError,
    GovernanceError,
    IntegrationError,
    InvalidRequestError,
    InvalidTransitionError,
    LearnWeaveError,
    ModelIntegrationError,
    NotFoundError,
    OperationTimeoutError,
    OptionalDependencyError,
    RetrievalIntegrationError,
    SkillIntegrationError,
    SkillManagementDisabledError,
    StorageError,
)
from learnweave.namespaces import KnowledgeNamespace, LearningNamespace

_logging.getLogger("learnweave").addHandler(_logging.NullHandler())

__version__ = _version("learnweave")

__all__ = [
    "AccessDeniedError",
    "ClosedError",
    "Components",
    "ConfigurationError",
    "ConflictError",
    "Deployment",
    "GovernanceError",
    "IntegrationError",
    "InvalidRequestError",
    "InvalidTransitionError",
    "KnowledgeNamespace",
    "LearnWeave",
    "LearnWeaveConfig",
    "LearnWeaveError",
    "LearningNamespace",
    "LifecycleState",
    "ModelIntegrationError",
    "NotFoundError",
    "OperationTimeoutError",
    "OptionalDependencyError",
    "RetrievalIntegrationError",
    "Scope",
    "SkillIntegrationError",
    "SkillManagementDisabledError",
    "StorageError",
    "__version__",
]
