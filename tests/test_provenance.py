"""One provenance classification decides human authorship for every operation."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any, override

import pytest
from pydantic import ValidationError

from learnweave import AccessDeniedError, InvalidRequestError
from learnweave.core import (
    AllowAllPolicy,
    CollectionMethod,
    Identity,
    ModelProvenance,
    Provenance,
    ProvenanceOrigin,
    SourceKind,
)
from learnweave.evidence import EvidenceInput, EvidenceType
from learnweave.experiences import (
    EvaluationMethod,
    IngestExperiencesRequest,
    ObservationBasis,
    ObservationCategory,
    ObservationInput,
    OutcomeInput,
    OutcomeStatus,
    RecordObservationRequest,
    RecordOutcomeRequest,
    VerificationStatus,
    VerifyObservationRequest,
)
from learnweave.knowledge import KnowledgeType, SynthesisMethod
from learnweave.learning import ListCandidatesRequest, ProposeKnowledgeRequest
from tests.support import SCOPE, START, recovery

if TYPE_CHECKING:
    from learnweave import LearnWeave
    from tests.conftest import Factory

STEP = ModelProvenance(model="m", task="t", template_version="1", output_schema="s")
MODEL_DERIVED = {
    ProvenanceOrigin.MODEL_GENERATED,
    ProvenanceOrigin.MODEL_EXTRACTED,
    ProvenanceOrigin.HYBRID,
}


def prov(kind: SourceKind, source: str = "sre-lead", **fields: Any) -> Provenance:
    return Provenance(source_id=source, source_kind=kind, **fields)


HUMAN = prov(SourceKind.HUMAN)
HYBRID = prov(SourceKind.HUMAN, method=CollectionMethod.MODEL_EXTRACTION, model=STEP)
EXTRACTED = prov(SourceKind.HUMAN, method=CollectionMethod.MODEL_EXTRACTION)
MODEL = prov(SourceKind.MODEL, "gpt", model=STEP)
AGENT = prov(SourceKind.AGENT, "agent-7")
SENSOR = prov(SourceKind.SENSOR, "probe-1")


@pytest.mark.parametrize(
    ("provenance", "origin"),
    [
        (HUMAN, ProvenanceOrigin.HUMAN_AUTHORED),
        (
            prov(SourceKind.HUMAN, method=CollectionMethod.MANUAL_ENTRY),
            ProvenanceOrigin.HUMAN_AUTHORED,
        ),
        (HYBRID, ProvenanceOrigin.HYBRID),
        (EXTRACTED, ProvenanceOrigin.HYBRID),
        (MODEL, ProvenanceOrigin.MODEL_GENERATED),
        (prov(SourceKind.MODEL, "gpt"), ProvenanceOrigin.MODEL_GENERATED),
        (
            prov(SourceKind.AUTOMATION, "etl", method=CollectionMethod.MODEL_EXTRACTION),
            ProvenanceOrigin.MODEL_EXTRACTED,
        ),
        (
            prov(SourceKind.AGENT, "a", method=CollectionMethod.MODEL_EXTRACTION),
            ProvenanceOrigin.MODEL_EXTRACTED,
        ),
        (AGENT, ProvenanceOrigin.AGENT_GENERATED),
        (SENSOR, ProvenanceOrigin.SYSTEM_OBSERVED),
        (prov(SourceKind.EXTERNAL_SYSTEM, "pager"), ProvenanceOrigin.SYSTEM_OBSERVED),
        (
            prov(SourceKind.AUTOMATION, "etl", method=CollectionMethod.DERIVATION),
            ProvenanceOrigin.DERIVED,
        ),
        (prov(SourceKind.LEARNWEAVE, "learnweave"), ProvenanceOrigin.DERIVED),
    ],
)
def test_origin_considers_every_provenance_field(
    provenance: Provenance, origin: ProvenanceOrigin
) -> None:
    assert provenance.origin is origin
    assert provenance.model_derived is (origin in MODEL_DERIVED)


def test_model_step_details_require_a_model_kind_or_extraction() -> None:
    with pytest.raises(ValidationError, match="model provenance requires"):
        prov(SourceKind.HUMAN, model=STEP)


# --- knowledge proposals ---------------------------------------------------------------


def proposal(provenance: Provenance, **fields: Any) -> ProposeKnowledgeRequest:
    return ProposeKnowledgeRequest.model_validate(
        {
            "scope": SCOPE,
            "claim": "Drain the node before patching it.",
            "knowledge_type": KnowledgeType.PROCEDURAL,
            "subject": "node patching",
            "explanation": "Patching a loaded node dropped requests.",
            "evidence": (
                EvidenceInput(
                    type=EvidenceType.OBSERVATION,
                    summary="Requests dropped while patching a loaded node",
                    provenance=SENSOR,
                    observed_at=START,
                ),
            ),
            "provenance": provenance,
        }
        | fields
    )


@pytest.mark.parametrize("provenance", [HYBRID, EXTRACTED, MODEL])
def test_model_derived_content_is_never_proposed_as_knowledge(provenance: Provenance) -> None:
    with pytest.raises(ValidationError, match="model-derived content cannot be proposed"):
        proposal(provenance)


class Kinds(AllowAllPolicy):
    """Permits everything; identifies principals by a fixed directory."""

    @override
    async def identify(self, principal: str | None) -> Identity | None:
        kinds = {"sre-lead": SourceKind.HUMAN, "agent-7": SourceKind.AGENT}
        if principal not in kinds:
            return None
        return Identity(principal=principal, kind=kinds[principal])


async def test_agents_cannot_propose_as_humans(make: Factory) -> None:
    lw = await make(access_policy=Kinds())

    with pytest.raises(AccessDeniedError, match="agent principal cannot propose human-authored"):
        await lw.learning.propose(proposal(HUMAN, principal="agent-7"))

    agent = await lw.learning.propose(proposal(AGENT, principal="agent-7"))
    human = await lw.learning.propose(
        proposal(HUMAN, principal="sre-lead", claim="Drain the node first.")
    )
    methods = {
        candidate.artifact_id: candidate.method
        for candidate in await lw.learning.candidates(ListCandidatesRequest(scope=SCOPE))
    }
    assert methods == {
        agent.id: SynthesisMethod.SYSTEM_AUTHORED,
        human.id: SynthesisMethod.HUMAN_AUTHORED,
    }


# --- observations, outcomes and evidence -----------------------------------------------


async def experience(lw: LearnWeave) -> str:
    result = await lw.experiences.ingest(
        IngestExperiencesRequest(scope=SCOPE, experiences=(recovery(1),))
    )
    return result.items[0].experience_id


def observation(provenance: Provenance | None, **fields: Any) -> ObservationInput:
    return ObservationInput.model_validate(
        {
            "category": ObservationCategory.FACTUAL,
            "description": "the cache hit rate dropped",
            "verification": VerificationStatus.VERIFIED,
            "provenance": provenance,
        }
        | fields
    )


@pytest.mark.parametrize(
    ("provenance", "origin"),
    [(HYBRID, "hybrid"), (MODEL, "model_generated"), (AGENT, "agent_generated")],
)
def test_model_and_agent_observations_cannot_start_verified(
    provenance: Provenance, origin: str
) -> None:
    with pytest.raises(ValidationError, match=f"{origin} observations cannot start verified"):
        observation(provenance)


async def test_direct_system_and_human_observations_can_start_verified(lw: LearnWeave) -> None:
    experience_id = await experience(lw)
    for provenance in (SENSOR, HUMAN):
        recorded = await lw.experiences.record_observation(
            RecordObservationRequest(
                scope=SCOPE, experience_id=experience_id, observation=observation(provenance)
            )
        )
        assert recorded.verification is VerificationStatus.VERIFIED


async def test_inherited_agent_provenance_cannot_self_verify(lw: LearnWeave) -> None:
    experience_id = await experience(lw)
    with pytest.raises(InvalidRequestError, match="agent_generated observations cannot start"):
        await lw.experiences.record_observation(
            RecordObservationRequest(
                scope=SCOPE, experience_id=experience_id, observation=observation(None)
            )
        )


def verify(verifier: Provenance, **fields: Any) -> VerifyObservationRequest:
    return VerifyObservationRequest.model_validate(
        {
            "scope": SCOPE,
            "observation_id": "obs-1",
            "verification": VerificationStatus.VERIFIED,
            "verifier": verifier,
            "reason": "checked the dashboard",
        }
        | fields
    )


@pytest.mark.parametrize(
    ("verifier", "message"),
    [
        (HYBRID, "a model cannot change verification status"),
        (EXTRACTED, "a model cannot change verification status"),
        (MODEL, "a model cannot change verification status"),
        (AGENT, "an agent cannot verify observations"),
    ],
)
def test_model_and_agent_verifiers_are_refused(verifier: Provenance, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        verify(verifier)


async def test_human_verification_requires_the_authenticated_human(make: Factory) -> None:
    lw = await make(access_policy=Kinds())
    experience_id = await experience(lw)
    inferred = await lw.experiences.record_observation(
        RecordObservationRequest(
            scope=SCOPE,
            experience_id=experience_id,
            observation=observation(
                None, basis=ObservationBasis.INFERRED, verification=VerificationStatus.UNVERIFIED
            ),
        )
    )
    request = verify(HUMAN, observation_id=inferred.id)

    for principal, message in (
        (None, "authenticated human"),
        ("agent-7", "agent principal cannot"),
        ("stranger", "authenticated human"),
    ):
        with pytest.raises(AccessDeniedError, match=message):
            await lw.experiences.verify_observation(
                request.model_copy(update={"principal": principal})
            )
    forged = request.model_copy(
        update={"principal": "sre-lead", "verifier": prov(SourceKind.HUMAN, "cto")}
    )
    with pytest.raises(AccessDeniedError, match="must be the authenticated principal"):
        await lw.experiences.verify_observation(forged)

    verified = await lw.experiences.verify_observation(
        request.model_copy(update={"principal": "sre-lead"})
    )
    assert verified.verification is VerificationStatus.VERIFIED
    system = await lw.experiences.verify_observation(
        verify(SENSOR, observation_id=verified.id, verification=VerificationStatus.DISPUTED)
    )
    assert system.verification is VerificationStatus.DISPUTED


@pytest.mark.parametrize("provenance", [AGENT, HYBRID, MODEL, SENSOR])
def test_human_evaluations_require_human_authorship(provenance: Provenance) -> None:
    with pytest.raises(ValidationError, match="a human evaluation cannot have"):
        OutcomeInput(
            status=OutcomeStatus.SUCCESS,
            evaluator="reviewer",
            method=EvaluationMethod.HUMAN,
            provenance=provenance,
        )


async def test_inherited_agent_provenance_is_not_a_human_evaluation(lw: LearnWeave) -> None:
    experience_id = await experience(lw)
    outcome = OutcomeInput(
        status=OutcomeStatus.FAILURE, evaluator="reviewer", method=EvaluationMethod.HUMAN
    )
    with pytest.raises(InvalidRequestError, match="cannot have agent_generated provenance"):
        await lw.experiences.record_outcome(
            RecordOutcomeRequest(
                scope=SCOPE,
                experience_id=experience_id,
                outcome=outcome,
                supersedes=None,
            )
        )


@pytest.mark.parametrize("provenance", [HYBRID, EXTRACTED, MODEL])
def test_model_derived_content_is_never_evidence(provenance: Provenance) -> None:
    with pytest.raises(ValidationError, match="content cannot be recorded as evidence"):
        EvidenceInput(
            type=EvidenceType.OBSERVATION,
            summary="the model says it works",
            provenance=provenance,
            observed_at=START,
        )


@pytest.mark.parametrize("provenance", [AGENT, SENSOR])
def test_human_review_evidence_requires_human_authorship(provenance: Provenance) -> None:
    with pytest.raises(ValidationError, match="human review evidence cannot have"):
        EvidenceInput(
            type=EvidenceType.HUMAN_REVIEW,
            summary="reviewed and approved",
            provenance=provenance,
            observed_at=START + timedelta(hours=1),
        )
