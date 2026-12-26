"""Shared value objects: identifiers, scope, context, provenance and request bases."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
import unicodedata
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    model_validator,
)

_SECRET_KEY = re.compile(r"pass|secret|token|apikey|authorization|credential|privatekey|cookie")
MAX_PAYLOAD_BYTES = 256_000
"""Hard ceiling on the serialized size of one structured payload."""

_stamp_lock = threading.Lock()
_last_stamp = 0

Identifier = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$", strict=True)
]
"""1 to 128 letters, digits, ``.``, ``_``, ``:``, ``@`` or ``-``, starting alphanumerically."""

Label = Annotated[str, StringConstraints(min_length=1, max_length=200, strip_whitespace=True)]
"""A short, non-blank label."""

Text = Annotated[str, StringConstraints(min_length=1, max_length=20_000)]
"""A non-empty human-readable text of at most 20000 characters."""

ContextValue = str | int | float | bool
"""A scalar context attribute value."""


def utc_now() -> datetime:
    """Return the current time as a timezone-aware UTC datetime."""
    return datetime.now(UTC)


def new_id(prefix: str) -> str:
    """Return a new unique identifier such as ``aud_0006241f3c2a91...``.

    Identifiers created by one process sort in creation order: a fixed-width,
    strictly increasing microsecond stamp precedes 72 random bits. This keeps
    records written at the same recorded time, such as the audit events of
    one commit, in a deterministic order.
    """
    return f"{prefix}_{monotonic_stamp():014x}{secrets.token_hex(9)}"


def monotonic_stamp() -> int:
    """Return a strictly increasing microsecond stamp for ordering within a process."""
    global _last_stamp
    with _stamp_lock:
        _last_stamp = max(time.time_ns() // 1_000, _last_stamp + 1)
        return _last_stamp


def fingerprint(value: Any) -> str:
    """Return the SHA-256 of the canonical JSON form of ``value``."""
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode()).hexdigest()


def stable_id(prefix: str, *parts: object) -> str:
    """Return a deterministic identifier derived from ``parts``.

    The same parts always produce the same identifier, which makes repeated
    processing idempotent.
    """
    return f"{prefix}_{fingerprint(list(parts))[:32]}"


def compared(value: float, threshold: float, *, percent: bool = False) -> tuple[str, str]:
    """Format a value and its threshold with enough decimals to tell them apart.

    Two decimals (or whole percentages) are used unless rounding would make
    different numbers look equal, as in "0.50 is below 0.50".
    """
    places = 0 if percent else 2
    kind = "%" if percent else "f"
    while (
        places < 6
        and value != threshold
        and format(value, f".{places}{kind}") == format(threshold, f".{places}{kind}")
    ):
        places += 1
    return format(value, f".{places}{kind}"), format(threshold, f".{places}{kind}")


def is_secret_key(key: str) -> bool:
    """Return whether a mapping key looks like it names a credential."""
    normalized = unicodedata.normalize("NFKC", key).casefold()
    return bool(_SECRET_KEY.search("".join(filter(str.isalnum, normalized))))


def _safe_keys[T: dict[str, Any]](value: T) -> T:
    for key in value:
        if not key or key.startswith("_"):
            raise ValueError("keys must be non-empty and may not start with '_'")
        if is_secret_key(key):
            raise ValueError("credential-like keys are not allowed in metadata or context")
    if len(json.dumps(value)) > MAX_PAYLOAD_BYTES:
        raise ValueError(f"metadata or context exceeds {MAX_PAYLOAD_BYTES} bytes")
    return value


def _bounded_payload(value: dict[str, JsonValue]) -> dict[str, JsonValue]:
    if len(json.dumps(value, default=str)) > MAX_PAYLOAD_BYTES:
        raise ValueError(f"payload exceeds {MAX_PAYLOAD_BYTES} bytes")
    return value


Context = Annotated[
    dict[Annotated[str, StringConstraints(max_length=128)], ContextValue],
    Field(max_length=64),
    AfterValidator(_safe_keys),
]
"""Up to 64 scalar attributes, bounded by the structured payload size ceiling."""

SafeMetadata = Annotated[
    dict[Annotated[str, StringConstraints(max_length=128)], str | int | float | bool | None],
    Field(max_length=64),
    AfterValidator(_safe_keys),
]
"""Up to 64 scalar metadata entries, bounded by the structured payload size ceiling."""

Payload = Annotated[dict[str, JsonValue], AfterValidator(_bounded_payload)]
"""A bounded structured JSON payload."""


class FrozenModel(BaseModel):
    """Base for immutable, strictly validated domain records."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    def evolve(self, **changes: Any) -> Self:
        """Return a validated copy with ``changes`` applied."""
        return type(self).model_validate({**dict(self), **changes})


class Request(FrozenModel):
    """Base for the single request object every public operation accepts.

    Attributes:
        principal: Optional identity of the caller, passed to the access policy.
    """

    principal: Identifier | None = None


class Scope(FrozenModel):
    """The isolation boundary of every record.

    Records in one scope are never visible from another. A tenant usually maps
    to a customer or organization; the namespace separates independent
    learning spaces of the same tenant, such as ``agents`` and ``operations``.

    Attributes:
        tenant_id: Owning tenant.
        namespace: Learning space within the tenant.
    """

    tenant_id: Identifier
    namespace: Identifier = "default"

    @property
    def key(self) -> str:
        """Return a stable string key for this scope."""
        return f"{self.tenant_id}/{self.namespace}"


class SourceKind(StrEnum):
    """Who or what produced a record."""

    HUMAN = "human"
    AGENT = "agent"
    APPLICATION = "application"
    WORKFLOW = "workflow"
    API = "api"
    AUTOMATION = "automation"
    TOOL = "tool"
    SENSOR = "sensor"
    EQUIPMENT = "equipment"
    EXTERNAL_SYSTEM = "external_system"
    MODEL = "model"
    LEARNWEAVE = "learnweave"


class CollectionMethod(StrEnum):
    """How information was obtained."""

    AUTOMATED_CAPTURE = "automated_capture"
    INSTRUMENTATION = "instrumentation"
    MANUAL_ENTRY = "manual_entry"
    SURVEY = "survey"
    IMPORT = "import"
    MEASUREMENT = "measurement"
    MODEL_EXTRACTION = "model_extraction"
    DERIVATION = "derivation"


class ModelValidation(StrEnum):
    """Result of validating a model output locally."""

    ACCEPTED = "accepted"
    REJECTED = "rejected"


class ModelProvenance(FrozenModel):
    """Identity of a model-assisted processing step.

    Never holds credentials, request headers or prompt contents.

    Attributes:
        model: Model identifier reported by the provider.
        task: Assisted task name.
        template_version: Version of the prompt template used.
        output_schema: Name of the schema the output was validated against.
        input_refs: Identifiers of the records given to the model.
        requested_model: Model identifier LearnWeave was configured to use.
        integration: Provider-neutral name of the integration that served the request.
        generated_at: When the output was received.
        validation: Whether the output passed local validation.
        validation_detail: Why the output was rejected.
        verified_by: Model that confirmed the output means the same as its
            source, such as an NLI model; ``None`` when no such check ran.
    """

    model: Label
    task: Label
    template_version: Label
    output_schema: Label
    input_refs: tuple[str, ...] = ()
    requested_model: Label | None = None
    integration: Label | None = None
    generated_at: AwareDatetime | None = None
    validation: ModelValidation = ModelValidation.ACCEPTED
    validation_detail: Annotated[str, StringConstraints(max_length=2000)] | None = None
    verified_by: Label | None = None


class ProvenanceOrigin(StrEnum):
    """Trust class of a record's provenance, derived from all of its fields.

    The declared ``source_kind`` alone never decides the class: any model
    involvement (``source_kind`` ``model``, ``model_extraction`` collection or
    model step details) makes a record model-derived.
    """

    HUMAN_AUTHORED = "human_authored"
    """Written or decided by a person, without model involvement."""
    SYSTEM_OBSERVED = "system_observed"
    """Captured directly by an application, tool, sensor or other system."""
    AGENT_GENERATED = "agent_generated"
    """Produced by an autonomous agent; not human-authored."""
    DERIVED = "derived"
    """Computed from other records, such as LearnWeave pattern analysis."""
    MODEL_GENERATED = "model_generated"
    """Produced by a model."""
    MODEL_EXTRACTED = "model_extracted"
    """Extracted from source material by a model on behalf of a system."""
    HYBRID = "hybrid"
    """Attributed to a person but produced or extracted with a model; treated as model-derived."""

    @property
    def model_derived(self) -> bool:
        """Return whether a model produced or shaped the content."""
        return self in _MODEL_DERIVED


_MODEL_DERIVED = frozenset(
    {ProvenanceOrigin.MODEL_GENERATED, ProvenanceOrigin.MODEL_EXTRACTED, ProvenanceOrigin.HYBRID}
)


class Provenance(FrozenModel):
    """Where a record came from and how it was obtained.

    Attributes:
        source_id: Identity of the producing system, person or device.
        source_kind: Kind of producer.
        method: How the information was collected.
        reference: Optional locator such as a run URL or ticket number.
        collected_at: When the producer captured the information.
        derived_from: Identifiers of records this one was derived from.
        model: Model step details when a model produced or extracted the record.
    """

    source_id: Identifier
    source_kind: SourceKind
    method: CollectionMethod = CollectionMethod.AUTOMATED_CAPTURE
    reference: Annotated[str, StringConstraints(max_length=2048)] | None = None
    collected_at: AwareDatetime | None = None
    derived_from: tuple[str, ...] = ()
    model: ModelProvenance | None = None

    @model_validator(mode="after")
    def _model_requires_model_kind(self) -> Self:
        if (
            self.model is not None
            and self.source_kind is not SourceKind.MODEL
            and self.method is not CollectionMethod.MODEL_EXTRACTION
        ):
            raise ValueError(
                "model provenance requires source_kind 'model' or method 'model_extraction'"
            )
        if self.model is not None and self.model.validation is ModelValidation.REJECTED:
            raise ValueError("rejected model output cannot be the provenance of a record")
        return self

    @property
    def origin(self) -> ProvenanceOrigin:
        """Return the trust class of this provenance; see `ProvenanceOrigin`."""
        model_involved = (
            self.model is not None
            or self.source_kind is SourceKind.MODEL
            or self.method is CollectionMethod.MODEL_EXTRACTION
        )
        if model_involved:
            if self.source_kind is SourceKind.MODEL:
                return ProvenanceOrigin.MODEL_GENERATED
            if self.source_kind is SourceKind.HUMAN:
                return ProvenanceOrigin.HYBRID
            return ProvenanceOrigin.MODEL_EXTRACTED
        if self.source_kind is SourceKind.AGENT:
            return ProvenanceOrigin.AGENT_GENERATED
        if self.method is CollectionMethod.DERIVATION or self.source_kind is SourceKind.LEARNWEAVE:
            return ProvenanceOrigin.DERIVED
        if self.source_kind is SourceKind.HUMAN:
            return ProvenanceOrigin.HUMAN_AUTHORED
        return ProvenanceOrigin.SYSTEM_OBSERVED

    @property
    def model_derived(self) -> bool:
        """Return whether a model produced or shaped the content, whatever ``source_kind`` says."""
        return self.origin.model_derived


class ConditionOperator(StrEnum):
    """Comparison used by an applicability condition."""

    EQ = "eq"
    NE = "ne"
    IN = "in"
    NOT_IN = "not_in"
    GT = "gt"
    GTE = "gte"
    LT = "lt"
    LTE = "lte"
    EXISTS = "exists"


_SYMBOLS = {
    ConditionOperator.EQ: "==",
    ConditionOperator.NE: "!=",
    ConditionOperator.GT: ">",
    ConditionOperator.GTE: ">=",
    ConditionOperator.LT: "<",
    ConditionOperator.LTE: "<=",
    ConditionOperator.IN: "in",
    ConditionOperator.NOT_IN: "not in",
}


class Condition(FrozenModel):
    """One explicit applicability condition over a context attribute.

    Attributes:
        attribute: Context attribute name.
        operator: Comparison.
        value: Compared value; a tuple for ``in`` and ``not_in``; unused for ``exists``.
    """

    attribute: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    operator: ConditionOperator = ConditionOperator.EQ
    value: ContextValue | tuple[ContextValue, ...] | None = None

    @model_validator(mode="after")
    def _value_matches_operator(self) -> Self:
        many = self.operator in {ConditionOperator.IN, ConditionOperator.NOT_IN}
        if self.operator is ConditionOperator.EXISTS:
            if self.value is not None:
                raise ValueError("'exists' takes no value")
        elif self.value is None or many != isinstance(self.value, tuple):
            raise ValueError(f"operator {self.operator.value!r} requires a matching value")
        return self

    def describe(self) -> str:
        """Return a short human-readable form such as ``tool_version == 2``."""
        if self.operator is ConditionOperator.EXISTS:
            return f"{self.attribute} is set"
        return f"{self.attribute} {_SYMBOLS[self.operator]} {self.value}"


class RiskLevel(StrEnum):
    """Consequence of acting on incorrect knowledge."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class Volatility(StrEnum):
    """How quickly knowledge of a kind tends to change."""

    STABLE = "stable"
    MODERATE = "moderate"
    VOLATILE = "volatile"
