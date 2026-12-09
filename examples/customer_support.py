"""Customer support: the model-assisted interpretation boundary.

A support ticket's free text is turned into a draft experience. Without a
model, LearnWeave uses a deterministic draft. With a model, the output is
validated against a strict schema, marked as inferred and unverified, and
never ingested or activated on its own: a person decides. Model output that
tries to verify facts or make governance decisions is rejected.

The model here is a tiny scripted ``ModelProvider``; no network is used.

Illustrative only: the data is synthetic and the scenario demonstrates
LearnWeave's behaviour; it is not operational, medical, financial or
safety guidance.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, override

from learnweave import Components, LearnWeave, LearnWeaveConfig, Scope
from learnweave.config import ModelConfig, SkillsConfig
from learnweave.core import Provenance, SourceKind
from learnweave.errors import ModelIntegrationError
from learnweave.evidence import EvidenceInput, EvidenceType, Statistic
from learnweave.experiences import (
    IngestExperiencesRequest,
    InterpretExperienceRequest,
    VerificationStatus,
)
from learnweave.governance import ReviewSummaryRequest
from learnweave.integrations.llm import ModelProvider, ModelRequest, ModelResponse
from learnweave.knowledge import GetKnowledgeRequest, KnowledgeType
from learnweave.learning import ProposeKnowledgeRequest

SCOPE = Scope(tenant_id="acme", namespace="support")
NOW = datetime(2026, 7, 6, 14, 0, tzinfo=UTC)
TICKET = (
    "Customer could not log in after the password reset email expired. "
    "I sent a new reset link and asked them to clear cookies; login worked."
)
AGENT = Provenance(source_id="support-agent-7", source_kind=SourceKind.HUMAN)


class ScriptedModel(ModelProvider):
    """Returns prepared JSON objects per task, in order, like a recorded model."""

    def __init__(self, script: dict[str, list[dict[str, Any]]]) -> None:
        self.script = script

    @override
    async def complete(self, request: ModelRequest) -> ModelResponse:
        outputs = self.script.get(request.task)
        if not outputs:
            raise ModelIntegrationError("model", "nothing scripted", retryable=False)
        return ModelResponse(model="scripted-support-model", data=outputs.pop(0))


GOOD = {
    "type": "recovery",
    "categories": ["login", "password_reset"],
    "description": "Restored a customer's login after an expired password reset link",
    "context": {"issue": "expired-reset-link", "channel": "email"},
    "steps": ["send a new password reset link", "ask the customer to clear cookies"],
    "observations": [
        {"category": "error", "description": "password reset link had expired", "values": {}}
    ],
    "outcome": "success",
    "outcome_summary": "the customer could log in",
}
# Models may not invent verification, evidence or provenance.
OVERREACHING = {**GOOD, "verification": "verified", "evidence_ids": ["evd_made_up"]}
# Nor may they make governance decisions.
DECIDING = {"summary": "Looks right.", "concerns": [], "decision": "approve"}


def request() -> InterpretExperienceRequest:
    return InterpretExperienceRequest(scope=SCOPE, text=TICKET, provenance=AGENT, occurred_at=NOW)


async def main() -> None:
    print("== without a model ==")
    async with LearnWeave(
        LearnWeaveConfig(skills=SkillsConfig(enabled=False)),
        components=Components(clock=lambda: NOW),
    ) as lw:
        result = await lw.experiences.interpret(request())
        print(f"model assisted: {result.model_assisted} ({result.fallback_reason})")
        print(f"draft: type={result.draft.type.value} steps={result.draft.steps}")

    print("== with a scripted model ==")
    model = ScriptedModel(
        {"interpret_experience": [GOOD, OVERREACHING], "review_summary": [DECIDING]}
    )
    config = LearnWeaveConfig(
        model=ModelConfig(base_url="https://models.invalid/v1", model="scripted-support-model"),
        skills=SkillsConfig(enabled=False),
    )
    async with LearnWeave(
        config, components=Components(clock=lambda: NOW, model_provider=model)
    ) as lw:
        result = await lw.experiences.interpret(request())
        draft = result.draft
        (observation,) = draft.observations
        print(f"model assisted: {result.model_assisted}; steps={draft.steps}")
        print(
            f"  observation is {observation.basis.value}/{observation.verification.value}, "
            f"outcome evaluated by {draft.outcome.method.value if draft.outcome else None}"
        )
        # Nothing is stored until a person accepts the draft.
        ingested = await lw.experiences.ingest(
            IngestExperiencesRequest(scope=SCOPE, experiences=(draft,))
        )
        print(f"  ingested after the agent confirmed it: {ingested.created}")

        rejected = await lw.experiences.interpret(request())
        print(
            f"overreaching output -> model assisted: {rejected.model_assisted} "
            f"({rejected.fallback_reason})"
        )

        pending = await lw.learning.propose(
            ProposeKnowledgeRequest(
                scope=SCOPE,
                claim="Expired password reset links are fixed by sending a new link and "
                "clearing cookies.",
                knowledge_type=KnowledgeType.PROCEDURAL,
                subject="expired-reset-link",
                explanation="Resolution data from the support desk.",
                representation={"steps": list(GOOD["steps"])},
                evidence=(
                    EvidenceInput(
                        type=EvidenceType.STATISTICAL_ANALYSIS,
                        subject_ids=("support-report-2026-06",),
                        summary="June tickets: 58 of 60 expired-link cases resolved this way",
                        provenance=Provenance(
                            source_id="support-bi", source_kind=SourceKind.AUTOMATION
                        ),
                        source_credibility=0.8,
                        origin_sources=("helpdesk-eu", "helpdesk-us"),
                        verification=VerificationStatus.VERIFIED,
                        observed_at=NOW - timedelta(days=5),
                        statistic=Statistic(sample_size=60, successes=58),
                    ),
                ),
                provenance=Provenance(source_id="support-lead", source_kind=SourceKind.HUMAN),
            )
        )
        summary = await lw.governance.review_summary(
            ReviewSummaryRequest(scope=SCOPE, artifact_id=pending.id)
        )
        after = await lw.knowledge.get(GetKnowledgeRequest(scope=SCOPE, artifact_id=pending.id))
        print(f"model tried to approve -> summary fallback: {summary.fallback_reason}")
        print(f"  knowledge is still {after.status.value} at version {after.version}")


if __name__ == "__main__":
    asyncio.run(main())
