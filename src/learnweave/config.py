"""Validated LearnWeave configuration."""

from __future__ import annotations

import os
from datetime import timedelta
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Self

from pydantic import Field, HttpUrl, SecretStr, model_validator

from learnweave.core.models import FrozenModel, Identifier, Label, RiskLevel, Volatility
from learnweave.knowledge.types import KnowledgeType

if TYPE_CHECKING:
    from collections.abc import Mapping

Fraction = Annotated[float, Field(ge=0.0, le=1.0)]
PositiveSeconds = Annotated[float, Field(gt=0.0, le=3600.0)]


class RetryPolicy(FrozenModel):
    """Bounded exponential backoff for external calls.

    Attributes:
        max_attempts: Total attempts including the first.
        initial_delay: Seconds before the first retry.
        multiplier: Growth factor between retries.
        max_delay: Upper bound for one delay.
        jitter: Largest fraction randomly removed from each delay, so callers
            that failed together do not retry in lockstep.
    """

    max_attempts: Annotated[int, Field(ge=1, le=10)] = 3
    initial_delay: Annotated[float, Field(ge=0.0, le=60.0)] = 0.2
    multiplier: Annotated[float, Field(ge=1.0, le=10.0)] = 2.0
    max_delay: Annotated[float, Field(ge=0.0, le=300.0)] = 5.0
    jitter: Fraction = 0.2


class OperationLimits(FrozenModel):
    """Resource bounds applied to every operation.

    Attributes:
        max_concurrency: Concurrent calls to external components.
        operation_timeout: Seconds allowed for one external call.
        run_timeout: Seconds allowed for one learning run.
        retry: Retry policy for external calls.
        max_batch_size: Most items accepted by one batch request.
        max_records_per_run: Most experiences analysed by one learning run;
            a discovery over a longer history analyses the newest ones and
            reports that its analysis was incomplete.
        max_reassessment_records: Most surviving experiences a deletion
            holds in memory to recompute affected patterns from the complete
            surviving history. When more survive, the affected patterns are
            left pending reassessment instead of being judged on part of the
            history; repeating the deletion with a higher bound completes it.
    """

    max_concurrency: Annotated[int, Field(ge=1, le=256)] = 8
    operation_timeout: PositiveSeconds = 30.0
    run_timeout: PositiveSeconds = 600.0
    retry: RetryPolicy = RetryPolicy()
    max_batch_size: Annotated[int, Field(ge=1, le=10_000)] = 500
    max_records_per_run: Annotated[int, Field(ge=1, le=1_000_000)] = 50_000
    max_reassessment_records: Annotated[int, Field(ge=1, le=10_000_000)] = 1_000_000


class StorageConfig(FrozenModel):
    """Authoritative storage.

    Attributes:
        path: SQLite database file, created with owner-only permissions where
            the platform supports them. ``None`` keeps all state in memory, so
            it is lost when the process ends; production deployments reject it.
    """

    path: Path | None = None


class DetectionConfig(FrozenModel):
    """Pattern discovery thresholds.

    No universal minimum occurrence count exists: each detector applies its
    own evidence requirement, and critical signals may be meaningful once.

    Attributes:
        min_support: Experiences a recurring pattern needs.
        min_independent_sources: Distinct sources a recurring pattern needs.
        min_lift: Smallest ratio between a conditional and a base rate that counts as a pattern.
        anomaly_threshold: Robust z-score above which a metric value is anomalous.
        critical_categories: Experience categories meaningful from a single occurrence.
        trend_min_points: Measurements a trend needs.
        trend_min_relative_slope: Smallest relative change per day that counts as a trend.
        sequence_min_support: Occurrences a step sequence needs.
        max_condition_values: Distinct values of one context attribute analysed.
    """

    min_support: Annotated[int, Field(ge=1, le=10_000)] = 5
    min_independent_sources: Annotated[int, Field(ge=1, le=1_000)] = 2
    min_lift: Annotated[float, Field(gt=1.0, le=100.0)] = 1.5
    anomaly_threshold: Annotated[float, Field(gt=0.0, le=100.0)] = 3.5
    critical_categories: frozenset[Label] = frozenset({"safety", "failure"})
    trend_min_points: Annotated[int, Field(ge=3, le=10_000)] = 6
    trend_min_relative_slope: Annotated[float, Field(gt=0.0, le=10.0)] = 0.02
    sequence_min_support: Annotated[int, Field(ge=2, le=10_000)] = 3
    max_condition_values: Annotated[int, Field(ge=2, le=1_000)] = 25


class GovernancePolicy(FrozenModel):
    """Requirements knowledge must meet before it may become active.

    A policy applies to artifacts matching every selector it sets; the first
    matching policy in `GovernanceConfig.policies` wins.

    Attributes:
        name: Policy name recorded in audit events.
        knowledge_types: Selected knowledge types; empty selects all.
        namespaces: Selected namespaces; empty selects all.
        min_risk: Smallest selected risk level.
        min_evidence_strength: Required evidence strength.
        min_independent_sources: Required independent sources.
        min_confidence: Required claim confidence.
        require_human_review: Whether a human must approve activation.
        auto_activate: Whether validated knowledge becomes active without a separate step.
        suspend_on_critical_contradiction: Whether critical contradicting evidence suspends active knowledge.
    """

    name: Identifier
    knowledge_types: frozenset[KnowledgeType] = frozenset()
    namespaces: frozenset[Identifier] = frozenset()
    min_risk: RiskLevel = RiskLevel.LOW
    min_evidence_strength: Fraction = 0.5
    min_independent_sources: Annotated[int, Field(ge=1, le=1_000)] = 2
    min_confidence: Fraction = 0.5
    require_human_review: bool = True
    auto_activate: bool = False
    suspend_on_critical_contradiction: bool = True

    def selects(self, knowledge_type: KnowledgeType, namespace: str, risk: RiskLevel) -> bool:
        """Return whether this policy applies to an artifact."""
        order = list(RiskLevel)
        return (
            (not self.knowledge_types or knowledge_type in self.knowledge_types)
            and (not self.namespaces or namespace in self.namespaces)
            and order.index(risk) >= order.index(self.min_risk)
        )


_DEFAULT_POLICIES = (
    GovernancePolicy(
        name="high-risk",
        min_risk=RiskLevel.HIGH,
        min_evidence_strength=0.6,
        min_independent_sources=3,
        min_confidence=0.6,
    ),
    GovernancePolicy(name="default"),
)


class GovernanceConfig(FrozenModel):
    """Knowledge governance.

    Attributes:
        policies: Ordered policies; the last one must select everything, so
            every artifact is governed by a policy written for it.
    """

    policies: Annotated[tuple[GovernancePolicy, ...], Field(min_length=1)] = _DEFAULT_POLICIES

    @model_validator(mode="after")
    def _last_policy_selects_everything(self) -> Self:
        last = self.policies[-1]
        if last.knowledge_types or last.namespaces or last.min_risk is not RiskLevel.LOW:
            raise ValueError(
                f"the last governance policy ({last.name}) must select every artifact: "
                "set no knowledge_types or namespaces and min_risk=low"
            )
        return self

    def policy_for(
        self, knowledge_type: KnowledgeType, namespace: str, risk: RiskLevel
    ) -> GovernancePolicy:
        """Return the first policy selecting an artifact; the last selects everything."""
        for policy in self.policies[:-1]:
            if policy.selects(knowledge_type, namespace, risk):
                return policy
        return self.policies[-1]


class TemporalProfile(FrozenModel):
    """Temporal behaviour of one volatility class.

    Attributes:
        review_interval: Time after validation when a review becomes due.
        half_life: Time after which recency weight halves.
    """

    review_interval: timedelta
    half_life: timedelta


class TemporalConfig(FrozenModel):
    """Temporal intelligence.

    Review intervals, explicit expiry, decay and event-driven invalidation are
    independent; there is no single time-to-live.

    Attributes:
        profiles: Review interval and decay half-life per volatility class.
        usage_failure_threshold: Failure rate of recorded usage that triggers reassessment.
        usage_min_samples: Usage records needed before usage can trigger reassessment.
        drift_threshold: Absolute change in success rate treated as drift.
    """

    profiles: dict[Volatility, TemporalProfile] = Field(
        default_factory=lambda: {
            Volatility.STABLE: TemporalProfile(
                review_interval=timedelta(days=180), half_life=timedelta(days=365)
            ),
            Volatility.MODERATE: TemporalProfile(
                review_interval=timedelta(days=30), half_life=timedelta(days=90)
            ),
            Volatility.VOLATILE: TemporalProfile(
                review_interval=timedelta(days=7), half_life=timedelta(days=14)
            ),
        }
    )
    usage_failure_threshold: Fraction = 0.4
    usage_min_samples: Annotated[int, Field(ge=1, le=10_000)] = 5
    drift_threshold: Fraction = 0.2

    @model_validator(mode="after")
    def _all_profiles(self) -> Self:
        if set(self.profiles) != set(Volatility):
            raise ValueError("a temporal profile is required for every volatility class")
        return self


class RetrievalConfig(FrozenModel):
    """Knowledge consumption through RetrievalLoom.

    Attributes:
        collection: RetrievalLoom collection holding knowledge representations.
        candidate_multiplier: Extra candidates requested so that eligibility
            filtering can still fill ``top_k``.
        max_top_k: Largest accepted ``top_k``.
    """

    collection: Identifier = "learnweave-knowledge"
    candidate_multiplier: Annotated[int, Field(ge=1, le=10)] = 3
    max_top_k: Annotated[int, Field(ge=1, le=200)] = 50


class WithdrawalAction(StrEnum):
    """What happens to a promoted skill when its knowledge is withdrawn."""

    REMOVE = "remove"
    """Reject pending skills and remove active skills in AGSkillManager."""
    FLAG = "flag"
    """Record that the skill needs attention, without changing AGSkillManager."""


class SkillsConfig(FrozenModel):
    """Skill management capability.

    Attributes:
        enabled: Whether skill management is active. When ``False``
            AGSkillManager is never imported or called.
        auto_promote: Whether learning runs promote eligible knowledge
            without an explicit promotion request.
        require_proposal_approval: Whether a person must approve a proposal
            before it reaches AGSkillManager.
        retain_opportunities_when_disabled: Whether opportunities are still
            identified and stored while disabled.
        skills_directory: Directory AGSkillManager stores generated skills in;
            ``None`` uses a private temporary directory.
        on_knowledge_withdrawn: Action when source knowledge is suspended,
            revoked, retired, superseded or expired.
        min_evidence_strength: Evidence strength a promotable artifact needs.
        min_success_rate: Success rate a promotable procedure needs.
        min_support: Supporting experiences a promotable artifact needs.
    """

    enabled: bool = True
    auto_promote: bool = False
    require_proposal_approval: bool = True
    retain_opportunities_when_disabled: bool = True
    skills_directory: Path | None = None
    on_knowledge_withdrawn: WithdrawalAction = WithdrawalAction.REMOVE
    min_evidence_strength: Fraction = 0.6
    min_success_rate: Fraction = 0.8
    min_support: Annotated[int, Field(ge=1, le=10_000)] = 5


class ModelConfig(FrozenModel):
    """Connection to an OpenAI-compatible chat-completions endpoint.

    Attributes:
        base_url: Endpoint base URL, for example ``https://host/v1``.
        model: Model identifier.
        api_key: Bearer credential; never logged.
        timeout: Seconds allowed per request.
        max_output_tokens: Token limit for one response.
        max_input_chars: Characters of untrusted content placed in one prompt.
        temperature: Sampling temperature.
        min_claim_entailment: Confidence an NLI judgement needs before a
            model-reworded claim counts as meaning the same as the detected
            claim. Used only with ``Components(claim_entailment=...)``.
    """

    base_url: HttpUrl
    model: Label
    api_key: SecretStr | None = None
    timeout: PositiveSeconds = 60.0
    max_output_tokens: Annotated[int, Field(ge=16, le=32_000)] = 1_200
    max_input_chars: Annotated[int, Field(ge=500, le=200_000)] = 12_000
    temperature: Annotated[float, Field(ge=0.0, le=2.0)] = 0.0
    min_claim_entailment: Annotated[float, Field(gt=0.5, le=1.0)] = 0.9

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Self | None:
        """Build a configuration from ``LEARNWEAVE_LLM_*`` variables.

        Reads ``LEARNWEAVE_LLM_BASE_URL``, ``LEARNWEAVE_LLM_MODEL`` and
        ``LEARNWEAVE_LLM_API_KEY``. Returns ``None`` when the base URL or the
        model is missing.
        """
        env = os.environ if environ is None else environ
        base_url, model = env.get("LEARNWEAVE_LLM_BASE_URL"), env.get("LEARNWEAVE_LLM_MODEL")
        if not base_url or not model:
            return None
        key = env.get("LEARNWEAVE_LLM_API_KEY")
        return cls.model_validate(
            {"base_url": base_url, "model": model, "api_key": SecretStr(key) if key else None}
        )


class Deployment(StrEnum):
    """How strictly LearnWeave checks that its configuration is safe to run.

    ``DEVELOPMENT`` accepts in-memory storage and the permit-everything access
    policy. ``PRODUCTION`` refuses both: it requires durable storage and an
    access policy that actually authorizes callers.
    """

    DEVELOPMENT = "development"
    PRODUCTION = "production"


class LearnWeaveConfig(FrozenModel):
    """Complete LearnWeave configuration.

    Every section has a safe default, so ``LearnWeaveConfig()`` is a working
    in-memory development configuration with skill management enabled and
    automatic promotion disabled. Set ``deployment`` to
    `Deployment.PRODUCTION` to require durable storage and a real access policy.
    """

    deployment: Deployment = Deployment.DEVELOPMENT
    storage: StorageConfig = StorageConfig()
    limits: OperationLimits = OperationLimits()
    detection: DetectionConfig = DetectionConfig()
    governance: GovernanceConfig = GovernanceConfig()
    temporal: TemporalConfig = TemporalConfig()
    retrieval: RetrievalConfig = RetrievalConfig()
    skills: SkillsConfig = SkillsConfig()
    model: ModelConfig | None = None


__all__ = [
    "Deployment",
    "DetectionConfig",
    "GovernanceConfig",
    "GovernancePolicy",
    "LearnWeaveConfig",
    "ModelConfig",
    "OperationLimits",
    "RetrievalConfig",
    "RetryPolicy",
    "SkillsConfig",
    "StorageConfig",
    "TemporalConfig",
    "TemporalProfile",
    "WithdrawalAction",
]
