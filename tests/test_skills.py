"""Skill Management: eligibility, proposals, promotion and synchronization."""

from __future__ import annotations

import importlib.util
import sys
from contextlib import contextmanager
from datetime import timedelta
from typing import TYPE_CHECKING, Any, override

import pytest
from pydantic import ValidationError

from learnweave import LearnWeaveConfig
from learnweave.config import SkillsConfig, StorageConfig, WithdrawalAction
from learnweave.core import AllowAllPolicy, Identity, SourceKind
from learnweave.core.models import Condition, ModelProvenance, RiskLevel, Volatility
from learnweave.errors import (
    AccessDeniedError,
    ClosedError,
    GovernanceError,
    NotFoundError,
    OperationTimeoutError,
    OptionalDependencyError,
    SkillIntegrationError,
    SkillManagementDisabledError,
)
from learnweave.evaluation.service import Effectiveness
from learnweave.governance import ChangeLifecycleRequest, LifecycleAction
from learnweave.governance.service import SupersedeKnowledgeRequest
from learnweave.knowledge import FreshnessState, KnowledgeArtifact, KnowledgeStatus, KnowledgeType
from learnweave.orchestration import RunLearningRequest
from learnweave.orchestration.service import RunKind
from learnweave.repositories import InMemoryRepository
from learnweave.repositories.base import Store
from learnweave.skills import (
    ApprovalState,
    DecideProposalRequest,
    IdentifyOpportunitiesRequest,
    ListOpportunitiesRequest,
    ListProposalsRequest,
    ListSkillLinksRequest,
    OpportunityState,
    PromoteSkillRequest,
    ProposeSkillRequest,
    ReconcileSkillsRequest,
    SkillCapabilityStatusRequest,
    SkillEligibilityRequest,
    SyncStatus,
)
from learnweave.skills.eligibility import assess_eligibility, procedure_steps, skill_outline
from learnweave.skills.models import MAX_SKILL_INSTRUCTIONS, SkillAction
from learnweave.skills.service import _slug
from learnweave.temporal.assessment import assess_freshness
from learnweave.temporal.service import ReassessKnowledgeRequest, ReassessmentTrigger
from tests.conftest import HAS_SKILLS_EXTRA, MODEL
from tests.support import GOOD_STEPS, SCOPE, active_procedure, approve, current, pending_procedure

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

    from learnweave import LearnWeave
    from learnweave.skills import PromotionResult, SkillLink, SkillPromotionProposal
    from tests.conftest import Factory
    from tests.support import Clock, FakeGateway, ScriptedProvider

SKILL_MODULES = ("learnweave.integrations.agskillmanager", "skill_manager", "agskillmanager")
DOWN = SkillIntegrationError("agskillmanager", "unavailable")
NO_APPROVAL = LearnWeaveConfig(skills=SkillsConfig(require_proposal_approval=False))


def config(**skills: Any) -> LearnWeaveConfig:
    return LearnWeaveConfig(skills=SkillsConfig(**skills))


async def propose(
    lw: LearnWeave, artifact: KnowledgeArtifact, **options: Any
) -> SkillPromotionProposal:
    return await lw.skills.propose(
        ProposeSkillRequest(scope=SCOPE, artifact_id=artifact.id, **options)
    )


async def decide(
    lw: LearnWeave,
    proposal_id: str,
    *,
    accept: bool = True,
    reviewer: str | None = "sre-lead",
) -> SkillPromotionProposal:
    return await lw.skills.decide(
        DecideProposalRequest(
            scope=SCOPE,
            proposal_id=proposal_id,
            approve=accept,
            principal=reviewer,
            reason="reusable runbook",
        )
    )


async def promote(lw: LearnWeave, proposal_id: str) -> PromotionResult:
    return await lw.skills.promote(PromoteSkillRequest(scope=SCOPE, proposal_id=proposal_id))


async def promoted(lw: LearnWeave, clock: Clock) -> tuple[KnowledgeArtifact, PromotionResult]:
    """Learn, propose, approve and promote the 503 recovery procedure."""
    active = await active_procedure(lw, clock)
    proposal = await propose(lw, active)
    await decide(lw, proposal.id)
    return active, await promote(lw, proposal.id)


async def link(lw: LearnWeave) -> SkillLink:
    (only,) = await lw.skills.links(ListSkillLinksRequest(scope=SCOPE))
    return only


async def reconcile(lw: LearnWeave) -> Any:
    return await lw.skills.reconcile(ReconcileSkillsRequest(scope=SCOPE))


async def change(lw: LearnWeave, artifact_id: str, action: LifecycleAction) -> KnowledgeArtifact:
    return await lw.governance.change(
        ChangeLifecycleRequest(
            scope=SCOPE, artifact_id=artifact_id, action=action, actor="sre", reason="test"
        )
    )


async def rewrite(lw: LearnWeave, artifact_id: str, **changes: Any) -> KnowledgeArtifact:
    """Write the next version of knowledge with ``changes`` through the ledger."""
    ledger = lw._skills._ledger
    previous = await ledger.require(SCOPE, artifact_id)
    return await ledger.write(
        previous.evolve(**changes), previous, action="test.rewrite", actor="tester"
    )


@contextmanager
def listener_down(lw: LearnWeave) -> Generator[None]:
    """Make the skill listener fail, as if the process stopped after the commit."""

    async def crash(*args: object, **kwargs: object) -> None:
        raise RuntimeError("listener crashed")

    with pytest.MonkeyPatch.context() as patch:
        for name in ("_record_opportunity", "_withdraw_proposal", "_withdraw_link"):
            patch.setattr(lw._skills, name, crash)
        yield


# -- capability --------------------------------------------------------------


async def test_capability_is_enabled_by_default_without_auto_promotion(lw: LearnWeave) -> None:
    status = await lw.skills.status(SkillCapabilityStatusRequest())
    assert status.enabled
    assert status.available
    assert not status.auto_promote
    assert status.require_proposal_approval
    assert not SkillsConfig().auto_promote


async def test_availability_depends_on_the_installed_dependency(
    make: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    lw = await make(skill_gateway=None)
    available = (await lw.skills.status(SkillCapabilityStatusRequest())).available
    assert available is HAS_SKILLS_EXTRA
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, package=None: None)
    assert not (await lw.skills.status(SkillCapabilityStatusRequest())).available


async def test_disabled_skills_never_import_agskillmanager_and_learning_continues(
    make: Factory, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in SKILL_MODULES:
        monkeypatch.delitem(sys.modules, name, raising=False)
    lw = await make(config(enabled=False), skill_gateway=None)

    active = await active_procedure(lw, clock)
    assert active.status is KnowledgeStatus.ACTIVE
    status = await lw.skills.status(SkillCapabilityStatusRequest())
    assert (status.enabled, status.available) == (False, False)
    run = await lw.learning.run(RunLearningRequest(scope=SCOPE, kind=RunKind.SKILLS))
    assert {stage.name: stage.counts for stage in run.stages} == {
        "skills": {
            "opportunities": 0,
            "proposed": 0,
            "awaiting_approval": 0,
            "promoted": 0,
            "failed": 0,
        },
        "reconcile_skills": {},
    }
    found = await lw.skills.identify(IdentifyOpportunitiesRequest(scope=SCOPE))
    assert [item.state for item in found] == [OpportunityState.OPEN]

    with pytest.raises(SkillManagementDisabledError, match="disabled by configuration"):
        await propose(lw, active)
    with pytest.raises(SkillManagementDisabledError):
        await decide(lw, "skp_unknown")
    with pytest.raises(SkillManagementDisabledError):
        await promote(lw, "skp_unknown")
    with pytest.raises(SkillManagementDisabledError):
        await reconcile(lw)
    assert all(name not in sys.modules for name in SKILL_MODULES)


async def test_disabled_without_retention_records_no_opportunities(
    make: Factory, clock: Clock
) -> None:
    lw = await make(config(enabled=False, retain_opportunities_when_disabled=False))
    await active_procedure(lw, clock)

    report = await lw._skills.auto_promote(SCOPE, "learnweave")
    assert report.opportunities == 0
    assert await lw.skills.opportunities(ListOpportunitiesRequest(scope=SCOPE)) == []
    with pytest.raises(SkillManagementDisabledError):
        await lw.skills.identify(IdentifyOpportunitiesRequest(scope=SCOPE))


async def test_missing_dependency_is_an_actionable_error_not_fake_success(
    make: Factory, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delitem(sys.modules, "learnweave.integrations.agskillmanager", raising=False)
    monkeypatch.setitem(sys.modules, "skill_manager", None)
    lw = await make(NO_APPROVAL, skill_gateway=None)
    assert not (await lw.skills.status(SkillCapabilityStatusRequest())).available

    proposal = await propose(lw, await active_procedure(lw, clock))
    assert proposal.approval is ApprovalState.APPROVED
    with pytest.raises(OptionalDependencyError, match=r"learnweave\[skills\]") as raised:
        await promote(lw, proposal.id)
    assert isinstance(raised.value, ImportError)
    assert await lw.skills.links(ListSkillLinksRequest(scope=SCOPE)) == []
    with pytest.raises(OptionalDependencyError):
        await reconcile(lw)


async def test_withdrawal_without_the_dependency_fails_visibly_and_recovers(
    make: Factory,
    clock: Clock,
    gateway: FakeGateway,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stored = LearnWeaveConfig(storage=StorageConfig(path=tmp_path / "lw.db"))
    first = await make(stored)
    active, result = await promoted(first, clock)
    skill_id = result.link.skill_id
    await first.close()

    with monkeypatch.context() as patch:
        patch.delitem(sys.modules, "learnweave.integrations.agskillmanager", raising=False)
        patch.setitem(sys.modules, "skill_manager", None)
        second = await make(stored, skill_gateway=None)
        await change(second, active.id, LifecycleAction.REVOKE)
        failed = await link(second)
        await second.close()
    assert failed.sync is SyncStatus.FAILED
    assert failed.last_error == "OptionalDependencyError"
    assert failed.pending is SkillAction.REMOVE
    assert failed.lifecycle == "ACTIVE"
    assert skill_id in gateway.skills

    third = await make(stored)
    report = await reconcile(third)
    assert report.synced == (failed.id,)
    assert gateway.skills == {}
    assert (await link(third)).lifecycle == "REMOVED"


async def test_disabling_after_promotion_only_flags_linked_skills(
    make: Factory, clock: Clock, gateway: FakeGateway, tmp_path: Path
) -> None:
    path = tmp_path / "lw.db"
    first = await make(LearnWeaveConfig(storage=StorageConfig(path=path)))
    active, result = await promoted(first, clock)
    await first.close()

    second = await make(
        LearnWeaveConfig(storage=StorageConfig(path=path), skills=SkillsConfig(enabled=False))
    )
    await change(second, active.id, LifecycleAction.SUSPEND)
    flagged = await link(second)
    assert flagged.sync is SyncStatus.FLAGGED
    assert flagged.notes[-1] == "knowledge is suspended; skill left unchanged by policy"
    assert gateway.skills[result.link.skill_id or ""]["lifecycle"] == "ACTIVE"


# -- eligibility ---------------------------------------------------------------


def test_procedure_steps_keep_only_meaningful_scalar_steps() -> None:

    def steps(value: Any) -> tuple[str, ...]:
        artifact = KnowledgeArtifact.model_construct(representation={"steps": value})
        return procedure_steps(artifact)

    assert steps(["wait", 2, 1.5, "  ", {"nested": True}, None]) == ("wait", "2", "1.5")
    assert steps("wait") == ()
    assert procedure_steps(KnowledgeArtifact.model_construct(representation={})) == ()


async def test_only_validated_repeatable_procedures_are_eligible(
    lw: LearnWeave, clock: Clock
) -> None:
    active = await active_procedure(lw, clock)
    settings = lw.config.skills
    fresh = assess_freshness(lw.config.temporal, active, at=clock())
    unused = Effectiveness(
        artifact_id=active.id,
        applied=0,
        applied_success_rate=None,
        applied_success_interval=None,
        baseline=0,
        baseline_success_rate=None,
        lift=None,
        lift_confidence=None,
        effect=None,
        not_applicable=0,
        sufficient=False,
    )

    def unmet(
        artifact: KnowledgeArtifact = active,
        freshness: Any = fresh,
        effectiveness: Effectiveness = unused,
    ) -> tuple[str, ...]:
        return assess_eligibility(settings, artifact, freshness, effectiveness).unmet

    eligible = assess_eligibility(settings, active, fresh, unused)
    assert eligible.eligible
    assert not eligible.requires_human_approval
    assert "recorded success rate 93% meets 80%" in eligible.satisfied
    evidence = active.evidence
    cases: list[tuple[dict[str, Any], str]] = [
        ({"knowledge_type": KnowledgeType.PREFERENCE}, "preference knowledge is not"),
        ({"knowledge_type": KnowledgeType.TOOL}, "tool knowledge is not a reusable capability"),
        ({"status": KnowledgeStatus.SUSPENDED}, "knowledge is suspended"),
        ({"representation": {"steps": "wait"}}, "has no reusable steps"),
        ({"conditions": ()}, "has no applicability conditions"),
        ({"evidence": evidence.evolve(strength=0.3)}, "evidence strength 0.30 is below 0.60"),
        ({"evidence": evidence.evolve(sample_size=2)}, "needs 5 observations"),
        ({"evidence": evidence.evolve(independent_sources=1)}, "independent sources, has"),
        ({"contradicts": ("kn_other",)}, "has contradicting knowledge"),
        ({"evidence": evidence.evolve(critical_contradictions=1)}, "critical contradicting"),
        (
            {"representation": {**active.representation, "success_rate": 0.5}},
            "recorded success rate 50% is below 80%",
        ),
    ]
    for changes, reason in cases:
        found = unmet(active.evolve(**changes))
        assert any(reason in item for item in found), (changes, found)

    flagged = {**active.representation, "success_rate": True}
    assert unmet(active.evolve(representation=flagged)) == ()
    assert unmet(freshness=fresh.evolve(state=FreshnessState.EXPIRED)) == ("temporally expired",)
    measured = unused.evolve(applied=40, applied_success_rate=0.5, sufficient=True)
    assert unmet(effectiveness=measured) == ("operational success rate 50% is below 80%",)
    assert unmet(effectiveness=measured.evolve(applied_success_rate=None)) == ()
    assert unmet(effectiveness=measured.evolve(applied_success_rate=0.95)) == ()

    risky = assess_eligibility(settings, active.evolve(risk=RiskLevel.HIGH), fresh, unused)
    assert risky.eligible
    assert risky.requires_human_approval
    model = ModelProvenance(model="m", task="draft_claim", template_version="1", output_schema="s")
    worded = assess_eligibility(settings, active.evolve(model=model), fresh, unused)
    assert worded.requires_human_approval


async def test_eligibility_reports_without_recording(lw: LearnWeave, clock: Clock) -> None:
    pending = await pending_procedure(lw)
    before = await lw.skills.opportunities(ListOpportunitiesRequest(scope=SCOPE))
    result = await lw.skills.eligibility(
        SkillEligibilityRequest(scope=SCOPE, artifact_id=pending.id)
    )
    assert not result.eligible
    assert "knowledge is pending_review" in result.unmet
    assert await lw.skills.opportunities(ListOpportunitiesRequest(scope=SCOPE)) == before

    weak = await approve(lw, pending)
    result = await lw.skills.eligibility(SkillEligibilityRequest(scope=SCOPE, artifact_id=weak.id))
    assert any(item.startswith("evidence strength") for item in result.unmet)


async def test_opportunities_are_identified_per_knowledge_version(
    lw: LearnWeave, clock: Clock
) -> None:
    active = await active_procedure(lw, clock)
    everything = await lw.skills.identify(IdentifyOpportunitiesRequest(scope=SCOPE))
    assert [(item.artifact_id, item.state) for item in everything] == [
        (active.id, OpportunityState.OPEN)
    ]
    chosen = await lw.skills.identify(
        IdentifyOpportunitiesRequest(scope=SCOPE, artifact_ids=(active.id,))
    )
    assert chosen == everything
    open_ = await lw.skills.opportunities(
        ListOpportunitiesRequest(scope=SCOPE, state=OpportunityState.OPEN)
    )
    assert [item.id for item in open_] == [everything[0].id]
    ineligible = await lw.skills.opportunities(
        ListOpportunitiesRequest(scope=SCOPE, state=OpportunityState.INELIGIBLE)
    )
    assert ineligible
    assert all(item.artifact_version < active.version for item in ineligible)
    everything_listed = await lw.skills.opportunities(ListOpportunitiesRequest(scope=SCOPE))
    assert len(everything_listed) == len(ineligible) + 1


# -- proposals -------------------------------------------------------------------


async def test_proposal_describes_the_validated_procedure(lw: LearnWeave, clock: Clock) -> None:
    active = await active_procedure(lw, clock)
    proposal = await propose(lw, active, expected_version=active.version, model_wording=True)

    assert proposal.approval is ApprovalState.PENDING_APPROVAL
    assert proposal.approved_by is None
    assert proposal.model is None
    assert proposal.artifact_version == active.version
    assert proposal.idempotency_key == f"{active.id}:{active.version}"
    assert proposal.name == f"error-code-503-{active.id[-6:]}"
    assert proposal.steps == GOOD_STEPS
    assert proposal.postconditions == ("error_code is resolved and the outcome is verified.",)
    assert proposal.required_capabilities == ()
    assert len(proposal.safety_constraints) == 3
    assert len(proposal.reassessment) == 2
    assert await propose(lw, active) == proposal

    (opportunity,) = await lw.skills.opportunities(
        ListOpportunitiesRequest(scope=SCOPE, state=OpportunityState.PROPOSED)
    )
    assert opportunity.artifact_version == active.version
    again = await lw.skills.identify(IdentifyOpportunitiesRequest(scope=SCOPE))
    assert [item.state for item in again] == [OpportunityState.PROPOSED]
    listed = await lw.skills.proposals(
        ListProposalsRequest(scope=SCOPE, approval=ApprovalState.PENDING_APPROVAL)
    )
    assert listed == [proposal]
    assert await lw.skills.proposals(ListProposalsRequest(scope=SCOPE)) == [proposal]


async def test_proposal_reflects_risk_expiry_and_capabilities(lw: LearnWeave, clock: Clock) -> None:
    active = await active_procedure(lw, clock)
    expires = clock() + timedelta(days=90)
    changed = await rewrite(
        lw,
        active.id,
        risk=RiskLevel.HIGH,
        temporal=active.temporal.evolve(expires_at=expires, review_after=None),
        representation={
            "steps": ["wait", "retry"],
            "capabilities": ["http", "metrics"],
            "goal_attribute": 503,
        },
    )
    proposal = await propose(lw, changed, name="recover-503")

    assert proposal.name == "recover-503"
    assert proposal.required_capabilities == ("http", "metrics")
    assert proposal.postconditions == ("The expected outcome is verified.",)
    assert "high risk: run only with human oversight." in proposal.safety_constraints
    assert f"Do not use after {expires.isoformat()}." in proposal.safety_constraints
    assert proposal.reassessment == ("whenever the source knowledge changes version or status",)
    assert proposal.eligibility.requires_human_approval


@pytest.mark.parametrize("field", ["preconditions", "postconditions", "safety_constraints"])
async def test_each_mandatory_category_has_an_explicit_limit(
    lw: LearnWeave, clock: Clock, field: str
) -> None:
    proposal = await propose(lw, await active_procedure(lw, clock))
    bare = proposal.evolve(
        conditions=(), preconditions=(), postconditions=(), safety_constraints=(), steps=("go",)
    )
    full = bare.evolve(**{field: tuple(f"line {index}" for index in range(50))})
    assert full.instruction_count == 51
    with pytest.raises(ValidationError, match="at most 50 items"):
        bare.evolve(**{field: tuple(f"line {index}" for index in range(51))})


async def test_the_whole_skill_must_fit_or_be_refused(lw: LearnWeave, clock: Clock) -> None:
    proposal = await propose(lw, await active_procedure(lw, clock))
    bare = proposal.evolve(
        conditions=(), preconditions=(), postconditions=(), safety_constraints=(), steps=("go",)
    )
    assert (
        bare.evolve(steps=tuple(f"step {index}" for index in range(100))).instruction_count == 100
    )
    with pytest.raises(ValidationError, match="at most 100 items"):
        bare.evolve(steps=tuple(f"step {index}" for index in range(101)))
    crowded = {
        "preconditions": tuple(f"pre {index}" for index in range(30)),
        "steps": tuple(f"step {index}" for index in range(40)),
        "postconditions": tuple(f"post {index}" for index in range(10)),
        "safety_constraints": tuple(f"rule {index}" for index in range(20)),
    }
    assert bare.evolve(**crowded).instruction_count == 100
    with pytest.raises(ValidationError, match="needs 101 instructions but at most 100 fit"):
        bare.evolve(**crowded, conditions=proposal.conditions)


async def test_a_procedure_that_fits_exactly_keeps_every_safety_line(
    lw: LearnWeave, clock: Clock
) -> None:
    learned = await active_procedure(lw, clock)
    outline = skill_outline(learned)
    room = MAX_SKILL_INSTRUCTIONS - outline.instruction_count + len(outline.steps)
    steps = [f"step {index}" for index in range(room)]
    active = await rewrite(
        lw,
        learned.id,
        risk=RiskLevel.HIGH,
        representation={**learned.representation, "steps": steps[:-1]},
    )
    proposal = await propose(lw, active)
    assert proposal.instruction_count == MAX_SKILL_INSTRUCTIONS
    assert proposal.steps == tuple(steps[:-1])
    assert proposal.safety_constraints[-1] == "high risk: run only with human oversight."
    assert len(proposal.safety_constraints) == 4


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"steps": 120}, "needs 1"),
        ({"step_length": 1_001}, "has an instruction longer than 1000 characters"),
        ({"claim_length": 4_001}, "description is longer than 4000 characters"),
        ({"conditions": 51}, "has more than 50 preconditions"),
    ],
)
async def test_knowledge_that_cannot_form_a_complete_skill_is_refused(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway, change: dict[str, int], problem: str
) -> None:
    learned = await active_procedure(lw, clock)
    steps = list(procedure_steps(learned))
    claim = learned.claim
    if "steps" in change:
        steps = [f"step {index}" for index in range(change["steps"])]
    if "step_length" in change:
        steps = ["x" * change["step_length"]]
    if "claim_length" in change:
        claim = "y" * change["claim_length"]
    conditions = tuple(
        Condition(attribute=f"site_{index}", value="yes")
        for index in range(change.get("conditions", 0))
    )
    active = await rewrite(
        lw,
        learned.id,
        claim=claim,
        representation={**learned.representation, "steps": steps},
        conditions=conditions or learned.conditions,
    )

    eligibility = await lw.skills.eligibility(
        SkillEligibilityRequest(scope=SCOPE, artifact_id=active.id)
    )
    assert not eligibility.eligible
    (unmet,) = eligibility.unmet
    assert unmet.startswith("cannot form a complete skill: ")
    assert problem in unmet
    with pytest.raises(GovernanceError, match="cannot form a complete skill"):
        await propose(lw, active)
    assert gateway.calls == []


async def test_proposals_require_current_eligible_knowledge(lw: LearnWeave, clock: Clock) -> None:
    pending = await pending_procedure(lw)
    with pytest.raises(GovernanceError, match="not eligible for promotion: knowledge is pending"):
        await propose(lw, pending)
    (opportunity,) = [
        item
        for item in await lw.skills.opportunities(ListOpportunitiesRequest(scope=SCOPE))
        if item.artifact_id == pending.id and item.artifact_version == pending.version
    ]
    assert opportunity.state is OpportunityState.INELIGIBLE

    active = await active_procedure(lw, clock)
    with pytest.raises(GovernanceError, match="reassess first"):
        await propose(lw, active, expected_version=active.version - 1)
    with pytest.raises(NotFoundError):
        await decide(lw, "skp_missing")


async def test_policy_may_approve_proposals_without_a_person(make: Factory, clock: Clock) -> None:
    lw = await make(NO_APPROVAL)
    proposal = await propose(lw, await active_procedure(lw, clock))
    assert proposal.approval is ApprovalState.APPROVED
    assert proposal.approved_by == "policy"
    assert proposal.decision_reason == "configuration permits promotion without human approval"


async def test_model_wording_always_needs_a_person(
    make: Factory, clock: Clock, provider: ScriptedProvider
) -> None:
    lw = await make(
        LearnWeaveConfig(model=MODEL, skills=SkillsConfig(require_proposal_approval=False)),
        model_provider=provider,
    )
    active = await active_procedure(lw, clock)
    wording = {
        "name": "recover-payments-503",
        "purpose": "Recover the payments API from HTTP 503.",
        "description": "Waits, retries with backoff and verifies health.",
    }
    provider.script("draft_skill", wording)
    proposal = await propose(lw, active, model_wording=True)

    assert proposal.name == "recover-payments-503"
    assert proposal.purpose == wording["purpose"]
    assert proposal.description == wording["description"]
    assert proposal.model is not None
    assert proposal.model.task == "draft_skill"
    assert proposal.approval is ApprovalState.PENDING_APPROVAL

    renamed = await rewrite(lw, active.id)
    provider.script("draft_skill", wording)
    named = await propose(lw, renamed, model_wording=True, name="my-name")
    assert named.name == "my-name"
    assert named.model is not None


async def test_model_wording_falls_back_to_deterministic_text(
    make: Factory, clock: Clock, provider: ScriptedProvider
) -> None:
    lw = await make(
        LearnWeaveConfig(model=MODEL, skills=SkillsConfig(require_proposal_approval=False)),
        model_provider=provider,
    )
    active = await active_procedure(lw, clock)
    proposal = await propose(lw, active, model_wording=True)

    assert proposal.model is None
    assert proposal.description == active.claim
    assert proposal.name == f"error-code-503-{active.id[-6:]}"
    assert proposal.approval is ApprovalState.APPROVED


def test_skill_names_are_safe_slugs() -> None:
    assert _slug("Error Code = 503!", "kn_ABC123") == "error-code-503-abc123"
    assert _slug("???", "kn_abc123") == "skill-abc123"
    assert _slug("retry", "kn_______") == "retry-skill"


# -- decisions -------------------------------------------------------------------


class Kinds(AllowAllPolicy):
    """Permits everything; identifies principals by their declared kind."""

    @override
    async def identify(self, principal: str | None) -> Identity | None:
        kinds = {
            "gpt": SourceKind.MODEL,
            "bot": SourceKind.AGENT,
            "sre-lead": SourceKind.HUMAN,
            "someone-else": SourceKind.HUMAN,
        }
        if principal not in kinds:
            return None
        return Identity(principal=principal, kind=kinds[principal])


async def test_people_decide_proposals_and_models_cannot(make: Factory, clock: Clock) -> None:
    lw = await make(access_policy=Kinds())
    proposal = await propose(lw, await active_procedure(lw, clock))
    for principal, reason in (
        ("gpt", "a model principal cannot"),
        ("bot", "a agent principal cannot"),
        ("stranger", "authenticated human"),
        (None, "authenticated human"),
    ):
        with pytest.raises(AccessDeniedError, match=reason):
            await decide(lw, proposal.id, reviewer=principal)
    assert (await lw.skills.proposals(ListProposalsRequest(scope=SCOPE))) == [proposal]

    approved = await decide(lw, proposal.id)
    assert approved.approval is ApprovalState.APPROVED
    assert approved.approved_by == "sre-lead"
    assert approved.revision == proposal.revision + 1
    assert await decide(lw, proposal.id) == approved
    with pytest.raises(GovernanceError, match="proposal is approved"):
        await decide(lw, proposal.id, reviewer="someone-else")
    assert await lw.skills.proposals(
        ListProposalsRequest(scope=SCOPE, approval=ApprovalState.APPROVED)
    ) == [approved]


async def test_rejected_proposals_are_never_promoted(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway
) -> None:
    proposal = await propose(lw, await active_procedure(lw, clock))
    rejected = await decide(lw, proposal.id, accept=False)
    assert rejected.approval is ApprovalState.REJECTED
    with pytest.raises(GovernanceError, match="proposal is rejected, not approved"):
        await promote(lw, proposal.id)
    assert gateway.calls == []


async def test_changed_knowledge_withdraws_open_proposals(lw: LearnWeave, clock: Clock) -> None:
    active = await active_procedure(lw, clock)
    proposal = await propose(lw, active)
    newer = await rewrite(lw, active.id)

    (withdrawn,) = await lw.skills.proposals(
        ListProposalsRequest(scope=SCOPE, approval=ApprovalState.WITHDRAWN)
    )
    assert withdrawn.id == proposal.id
    assert withdrawn.decision_reason == f"source knowledge became active v{newer.version}"
    with pytest.raises(GovernanceError, match="proposal is withdrawn"):
        await decide(lw, proposal.id)
    assert (await propose(lw, newer)).artifact_version == newer.version


async def test_decision_rechecks_knowledge_a_failed_listener_missed(
    lw: LearnWeave, clock: Clock
) -> None:
    active = await active_procedure(lw, clock)
    proposal = await propose(lw, active)
    with listener_down(lw):
        await rewrite(lw, active.id)

    moved = f"source knowledge moved from v{active.version} to v{active.version + 1}"
    with pytest.raises(GovernanceError, match=f"^{moved}; propose again$"):
        await decide(lw, proposal.id)
    (withdrawn,) = await lw.skills.proposals(ListProposalsRequest(scope=SCOPE))
    assert withdrawn.approval is ApprovalState.WITHDRAWN
    assert withdrawn.decision_reason == f"{moved} before approval"


async def test_promotion_rechecks_knowledge_a_failed_listener_missed(
    make: Factory, clock: Clock, gateway: FakeGateway
) -> None:
    lw = await make(NO_APPROVAL)
    active = await active_procedure(lw, clock)
    proposal = await propose(lw, active)
    with listener_down(lw):
        await change(lw, active.id, LifecycleAction.SUSPEND)

    with pytest.raises(GovernanceError, match="knowledge is suspended; propose again"):
        await promote(lw, proposal.id)
    assert gateway.skills == {}
    (withdrawn,) = await lw.skills.proposals(ListProposalsRequest(scope=SCOPE))
    assert withdrawn.decision_reason == "knowledge is suspended before promotion"


# -- promotion ---------------------------------------------------------------------


async def test_promotion_registers_and_publishes_once(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway
) -> None:
    active, result = await promoted(lw, clock)
    assert result.completed
    created = result.link
    assert created.sync is SyncStatus.SYNCED
    assert created.lifecycle == "ACTIVE"
    assert created.pending is None
    assert created.skill_id in gateway.skills
    assert created.artifact_version == active.version
    assert created.publication == f"memory://{created.skill_id}"
    assert created.notes == ("promotion started", f"registered as {created.skill_id}", "published")
    assert gateway.calls == ["find", "register", "approve"]

    again = await promote(lw, result.proposal.id)
    assert again.completed
    assert again.link == created
    assert gateway.calls == ["find", "register", "approve"]
    assert len(gateway.skills) == 1
    assert await lw.skills.links(ListSkillLinksRequest(scope=SCOPE, artifact_id=active.id)) == [
        created
    ]
    assert await lw.skills.links(ListSkillLinksRequest(scope=SCOPE, artifact_id="kn_other")) == []
    assert gateway.started

    await lw.close()
    assert gateway.closed


async def test_a_closed_skill_service_never_starts_a_gateway(
    make: Factory, gateway: FakeGateway
) -> None:
    lw = await make()
    await lw._skills.close()
    with pytest.raises(ClosedError):
        await lw._skills._gateway()
    assert not gateway.started


async def test_closing_never_starts_an_unused_gateway(make: Factory, gateway: FakeGateway) -> None:
    lw = await make()
    await lw.close()
    assert not gateway.started
    assert not gateway.closed


async def test_promotion_continues_a_skill_the_manager_already_has(
    make: Factory, clock: Clock, gateway: FakeGateway
) -> None:
    lw = await make(NO_APPROVAL)
    proposal = await propose(lw, await active_procedure(lw, clock))
    gateway.skills["sk_existing"] = {
        "proposal": proposal.id,
        "version": "1.0.0",
        "lifecycle": "ACTIVE",
        "name": proposal.name,
    }
    result = await promote(lw, proposal.id)
    assert result.completed
    assert result.link.skill_id == "sk_existing"
    assert gateway.calls == ["find"]


async def test_failed_registration_stays_pending_and_is_retried(
    make: Factory, clock: Clock, gateway: FakeGateway
) -> None:
    lw = await make(NO_APPROVAL)
    proposal = await propose(lw, await active_procedure(lw, clock))
    gateway.fail("register", DOWN)

    failed = await promote(lw, proposal.id)
    assert not failed.completed
    assert failed.link.sync is SyncStatus.FAILED
    assert failed.link.pending is SkillAction.REGISTER
    assert failed.link.attempts == 1
    assert failed.link.last_error == "SkillIntegrationError"
    assert failed.link.skill_id is None
    assert gateway.skills == {}

    retried = await promote(lw, proposal.id)
    assert retried.completed
    assert retried.link.sync is SyncStatus.SYNCED
    assert retried.link.attempts == 0
    assert retried.link.last_error is None
    assert retried.link.notes[0] == "promotion started"


async def test_failed_publication_is_completed_by_reconciliation(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway
) -> None:
    gateway.fail("approve", OperationTimeoutError("timed out"), DOWN)
    _, result = await promoted(lw, clock)
    assert not result.completed
    assert result.link.lifecycle == "PENDING_APPROVAL"
    assert result.link.pending is SkillAction.APPROVE
    assert result.link.last_error == "OperationTimeoutError"

    report = await reconcile(lw)
    assert report.failed == (result.link.id,)
    assert (await link(lw)).attempts == 2

    report = await reconcile(lw)
    assert report.synced == (result.link.id,)
    synced = await link(lw)
    assert synced.lifecycle == "ACTIVE"
    assert gateway.skills[synced.skill_id or ""]["lifecycle"] == "ACTIVE"


# -- automatic promotion -----------------------------------------------------------


async def test_learning_runs_only_identify_opportunities_by_default(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway
) -> None:
    await active_procedure(lw, clock)
    report = await lw._skills.auto_promote(SCOPE, "learnweave")
    assert report.opportunities == 1
    assert report.proposed == ()
    assert await lw.skills.proposals(ListProposalsRequest(scope=SCOPE)) == []
    assert gateway.calls == []


async def test_auto_promotion_through_a_learning_run(
    make: Factory, clock: Clock, gateway: FakeGateway
) -> None:
    lw = await make(config(auto_promote=True, require_proposal_approval=False))
    await active_procedure(lw, clock)
    run = await lw.learning.run(RunLearningRequest(scope=SCOPE, kind=RunKind.SKILLS))
    counts = {stage.name: stage.counts for stage in run.stages}
    assert counts["skills"]["promoted"] == 1
    assert counts["reconcile_skills"] == {"synced": 1, "failed": 0, "flagged": 0}
    (skill,) = gateway.skills.values()
    assert skill["lifecycle"] == "ACTIVE"


async def test_auto_promotion_waits_for_people_and_reports_failures(
    make: Factory, clock: Clock, gateway: FakeGateway
) -> None:
    waiting = await make(config(auto_promote=True))
    await active_procedure(waiting, clock)
    report = await waiting._skills.auto_promote(SCOPE, "learnweave")
    assert report.awaiting_approval == report.proposed
    assert len(report.proposed) == 1
    assert gateway.calls == []

    failing = await make(config(auto_promote=True, require_proposal_approval=False))
    await active_procedure(failing, clock)
    gateway.fail("register", DOWN)
    report = await failing._skills.auto_promote(SCOPE, "learnweave")
    assert report.failed == report.proposed
    assert report.promoted == ()


# -- knowledge changes and withdrawal ------------------------------------------------


@pytest.mark.parametrize(
    "action", [LifecycleAction.SUSPEND, LifecycleAction.REVOKE, LifecycleAction.RETIRE]
)
async def test_withdrawn_knowledge_removes_its_skill(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway, action: LifecycleAction
) -> None:
    active, result = await promoted(lw, clock)
    changed = await change(lw, active.id, action)

    removed = await link(lw)
    assert gateway.skills == {}
    assert removed.lifecycle == "REMOVED"
    assert removed.sync is SyncStatus.SYNCED
    assert removed.pending is None
    assert removed.notes[-2:] == (
        f"knowledge is {changed.status.value}",
        "removed from AGSkillManager",
    )
    assert removed.notes[:3] == result.link.notes
    (withdrawn,) = await lw.skills.proposals(ListProposalsRequest(scope=SCOPE))
    assert withdrawn.approval is ApprovalState.WITHDRAWN
    assert withdrawn.decision_reason == f"knowledge is {changed.status.value}"
    with pytest.raises(GovernanceError, match="proposal is withdrawn"):
        await promote(lw, result.proposal.id)

    if action is LifecycleAction.SUSPEND:
        await change(lw, active.id, LifecycleAction.REACTIVATE)
        assert await link(lw) == removed


async def test_superseded_knowledge_removes_its_skill(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway
) -> None:
    active, _ = await promoted(lw, clock)
    ledger = lw._skills._ledger
    replacement = await ledger.write(
        active.evolve(id="kn_replacement01"), None, action="test.create", actor="tester"
    )
    await lw.governance.supersede(
        SupersedeKnowledgeRequest(
            scope=SCOPE,
            artifact_id=active.id,
            replacement_id=replacement.id,
            actor="sre",
            reason="better runbook",
        )
    )
    assert gateway.skills == {}
    assert (await link(lw)).notes[-2] == "knowledge is superseded"


async def test_expired_knowledge_removes_its_skill(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway
) -> None:
    active, _ = await promoted(lw, clock)
    await rewrite(
        lw, active.id, temporal=active.temporal.evolve(expires_at=clock() + timedelta(days=1))
    )
    clock.advance(days=3)
    await lw.temporal.reassess(
        ReassessKnowledgeRequest(
            scope=SCOPE,
            trigger=ReassessmentTrigger.TIME,
            reason="nightly review",
            artifact_ids=frozenset({active.id}),
        )
    )
    assert (await current(lw, active.id)).status is KnowledgeStatus.RETIRED
    assert gateway.skills == {}
    assert (await link(lw)).lifecycle == "REMOVED"


async def test_flag_policy_leaves_the_skill_unchanged(
    make: Factory, clock: Clock, gateway: FakeGateway
) -> None:
    lw = await make(config(on_knowledge_withdrawn=WithdrawalAction.FLAG))
    active, result = await promoted(lw, clock)
    await change(lw, active.id, LifecycleAction.REVOKE)

    flagged = await link(lw)
    assert flagged.sync is SyncStatus.FLAGGED
    assert flagged.lifecycle == "ACTIVE"
    assert flagged.notes[-1] == "knowledge is revoked; skill left unchanged by policy"
    assert gateway.skills[result.link.skill_id or ""]["lifecycle"] == "ACTIVE"
    assert "remove" not in gateway.calls


async def test_withdrawal_rejects_skills_still_awaiting_approval(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway
) -> None:
    gateway.fail("approve", DOWN)
    active, result = await promoted(lw, clock)
    assert result.link.lifecycle == "PENDING_APPROVAL"
    await change(lw, active.id, LifecycleAction.REVOKE)

    rejected = await link(lw)
    assert rejected.lifecycle == "REJECTED"
    assert rejected.sync is SyncStatus.SYNCED
    assert rejected.pending is None
    assert rejected.notes[-1] == "rejected in AGSkillManager"
    assert gateway.skills[rejected.skill_id or ""]["lifecycle"] == "REJECTED"


async def test_withdrawal_before_registration_confirms_nothing_was_registered(
    make: Factory, clock: Clock, gateway: FakeGateway
) -> None:
    lw = await make(NO_APPROVAL)
    active = await active_procedure(lw, clock)
    proposal = await propose(lw, active)
    gateway.fail("register", DOWN)
    await promote(lw, proposal.id)
    await change(lw, active.id, LifecycleAction.RETIRE)

    closed = await link(lw)
    assert closed.sync is SyncStatus.SYNCED
    assert closed.pending is None
    assert closed.skill_id is None
    assert closed.notes[-2:] == ("knowledge is retired", "never registered in AGSkillManager")
    assert gateway.calls == ["find", "register", "find"]


async def test_removal_is_claimed_only_after_the_manager_confirms(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway
) -> None:
    active, result = await promoted(lw, clock)
    gateway.fail("remove", OperationTimeoutError("timed out"))
    await change(lw, active.id, LifecycleAction.REVOKE)

    failed = await link(lw)
    assert failed.sync is SyncStatus.FAILED
    assert failed.lifecycle == "ACTIVE"
    assert failed.pending is SkillAction.REMOVE
    assert result.link.skill_id in gateway.skills

    report = await reconcile(lw)
    assert report.synced == (failed.id,)
    assert gateway.skills == {}
    assert (await link(lw)).lifecycle == "REMOVED"


async def test_reconciliation_applies_withdrawals_a_failed_listener_missed(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway
) -> None:
    active, _ = await promoted(lw, clock)
    with listener_down(lw):
        await change(lw, active.id, LifecycleAction.SUSPEND)
    assert (await link(lw)).lifecycle == "ACTIVE"

    report = await reconcile(lw)
    assert report.synced == ((await link(lw)).id,)
    assert gateway.skills == {}
    assert (await reconcile(lw)).synced == report.synced


async def test_reconciliation_flags_missed_withdrawals_by_policy(
    make: Factory, clock: Clock, gateway: FakeGateway
) -> None:
    lw = await make(config(on_knowledge_withdrawn=WithdrawalAction.FLAG))
    active, _ = await promoted(lw, clock)
    with listener_down(lw):
        await change(lw, active.id, LifecycleAction.SUSPEND)
    report = await reconcile(lw)
    flagged = await link(lw)
    assert report.flagged == (flagged.id,)
    assert len(gateway.skills) == 1
    assert (await reconcile(lw)).flagged == report.flagged
    assert await link(lw) == flagged


async def test_unchanged_revisions_keep_the_skill_and_its_link_current(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway
) -> None:
    active, result = await promoted(lw, clock)
    same = await rewrite(lw, active.id)
    kept = await link(lw)
    assert kept.sync is SyncStatus.SYNCED
    assert kept.artifact_version == same.version
    assert kept.notes == result.link.notes
    assert [p.approval for p in await lw.skills.proposals(ListProposalsRequest(scope=SCOPE))] == [
        ApprovalState.APPROVED
    ]
    assert len(gateway.skills) == 1


def _changes(artifact: KnowledgeArtifact) -> dict[str, dict[str, Any]]:
    steps = [*procedure_steps(artifact), "page the on-call engineer"]
    return {
        "risk": {"risk": RiskLevel.HIGH},
        "volatility": {"volatility": Volatility.VOLATILE},
        "conditions": {
            "conditions": (*artifact.conditions, Condition(attribute="region", value="eu"))
        },
        "representation": {"representation": {**artifact.representation, "steps": steps}},
        "claim": {"claim": "Retry 503s with backoff, then verify health."},
        "expiry": {
            "temporal": artifact.temporal.evolve(
                expires_at=artifact.created_at + timedelta(days=400)
            )
        },
        "dependencies": {"dependencies": {"tool_version": 3}},
    }


@pytest.mark.parametrize(
    "field",
    ["risk", "volatility", "conditions", "representation", "claim", "expiry", "dependencies"],
)
async def test_any_change_to_what_a_skill_reflects_removes_it(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway, field: str
) -> None:
    active, _ = await promoted(lw, clock)
    changed = await rewrite(lw, active.id, **_changes(active)[field])

    removed = await link(lw)
    assert gateway.skills == {}
    assert removed.lifecycle == "REMOVED"
    assert removed.artifact_version == active.version
    assert removed.notes[-2:] == (
        f"source knowledge v{changed.version} changed what the skill reflects",
        "removed from AGSkillManager",
    )
    (withdrawn,) = await lw.skills.proposals(ListProposalsRequest(scope=SCOPE))
    assert withdrawn.approval is ApprovalState.WITHDRAWN


async def test_a_skill_whose_knowledge_left_active_is_removed(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway
) -> None:
    active, _ = await promoted(lw, clock)
    await rewrite(lw, active.id, status=KnowledgeStatus.PENDING_REVIEW)
    assert gateway.skills == {}
    assert (await link(lw)).notes[-2] == "knowledge is pending_review"


async def test_a_skill_whose_knowledge_lost_eligibility_is_removed(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway
) -> None:
    active, _ = await promoted(lw, clock)
    await rewrite(lw, active.id, evidence=active.evidence.evolve(strength=0.1))
    assert gateway.skills == {}
    reason = (await link(lw)).notes[-2]
    assert reason.startswith("source knowledge is no longer eligible: evidence strength 0.10")


async def test_flag_policy_tracks_revisions_without_touching_the_skill(
    make: Factory, clock: Clock, gateway: FakeGateway
) -> None:
    lw = await make(config(on_knowledge_withdrawn=WithdrawalAction.FLAG))
    active, result = await promoted(lw, clock)

    reworded = await rewrite(lw, active.id, claim="Retry 503s with backoff, then verify health.")
    outdated = await link(lw)
    assert outdated.sync is SyncStatus.OUTDATED
    assert outdated.notes[-1] == (
        f"source knowledge v{reworded.version} changed what the skill reflects; "
        "skill left unchanged by policy"
    )

    restored = await rewrite(lw, active.id, claim=active.claim)
    confirmed = await link(lw)
    assert confirmed.sync is SyncStatus.SYNCED
    assert confirmed.artifact_version == restored.version
    assert confirmed.notes[-1] == f"confirmed by v{restored.version}"

    review = await rewrite(lw, active.id, status=KnowledgeStatus.PENDING_REVIEW)
    flagged = await link(lw)
    assert flagged.sync is SyncStatus.FLAGGED
    assert flagged.notes[-1] == "knowledge is pending_review; skill left unchanged by policy"

    reactivated = await approve(lw, review)
    assert (await link(lw)).notes[-1] == f"confirmed by v{reactivated.version}"
    assert gateway.skills[result.link.skill_id or ""]["lifecycle"] == "ACTIVE"
    assert "remove" not in gateway.calls


async def test_reconciliation_removes_a_skill_a_failed_listener_left_stale(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway
) -> None:
    active, result = await promoted(lw, clock)
    with listener_down(lw):
        await rewrite(lw, active.id, risk=RiskLevel.HIGH)
    assert (await link(lw)).sync is SyncStatus.SYNCED
    assert result.link.skill_id in gateway.skills

    report = await reconcile(lw)
    assert report.synced == (result.link.id,)
    assert gateway.skills == {}
    assert (await link(lw)).lifecycle == "REMOVED"


async def test_reconciliation_removes_skills_whose_knowledge_expired(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway
) -> None:
    learned = await active_procedure(lw, clock)
    active = await rewrite(
        lw, learned.id, temporal=learned.temporal.evolve(expires_at=clock() + timedelta(days=1))
    )
    proposal = await propose(lw, active)
    await decide(lw, proposal.id)
    assert (await promote(lw, proposal.id)).completed

    clock.advance(days=3)
    await reconcile(lw)
    assert gateway.skills == {}
    expired = await link(lw)
    assert expired.notes[-2] == "source knowledge is no longer eligible: temporally expired"


async def test_removal_is_verified_and_retried_until_the_skill_is_gone(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway
) -> None:
    active, result = await promoted(lw, clock)
    gateway.ignored_removals = 1
    await change(lw, active.id, LifecycleAction.SUSPEND)

    stuck = await link(lw)
    assert stuck.sync is SyncStatus.FAILED
    assert stuck.pending is SkillAction.REMOVE
    assert stuck.lifecycle == "ACTIVE"
    assert stuck.last_error == "SkillIntegrationError"
    assert result.link.skill_id in gateway.skills

    # The next knowledge change retries the outstanding removal.
    await change(lw, active.id, LifecycleAction.REACTIVATE)
    assert gateway.skills == {}
    assert (await link(lw)).lifecycle == "REMOVED"


# -- revalidation on every promotion attempt -------------------------------------


@pytest.mark.parametrize("source", ["suspended", "revoked", "new version", "expired"])
async def test_a_promotion_retry_revalidates_its_source(
    make: Factory, clock: Clock, gateway: FakeGateway, source: str
) -> None:
    lw = await make(NO_APPROVAL)
    active = await active_procedure(lw, clock)
    if source == "expired":
        active = await rewrite(
            lw, active.id, temporal=active.temporal.evolve(expires_at=clock() + timedelta(days=1))
        )
    proposal = await propose(lw, active)
    gateway.fail("register", DOWN)
    assert (await promote(lw, proposal.id)).link.pending is SkillAction.REGISTER

    with listener_down(lw):
        if source == "suspended":
            await change(lw, active.id, LifecycleAction.SUSPEND)
        elif source == "revoked":
            await change(lw, active.id, LifecycleAction.REVOKE)
        elif source == "new version":
            await rewrite(lw, active.id)
        else:
            clock.advance(days=3)
    expected = {
        "suspended": "knowledge is suspended",
        "revoked": "knowledge is revoked",
        "new version": f"source knowledge moved from v{active.version} to v{active.version + 1}",
        "expired": "source knowledge is no longer eligible: temporally expired",
    }[source]

    with pytest.raises(GovernanceError, match=f"^{expected}; propose again$"):
        await promote(lw, proposal.id)
    assert gateway.skills == {}
    assert gateway.calls == ["find", "register", "find"]
    closed = await link(lw)
    assert closed.pending is None
    assert closed.notes[-2:] == (expected, "never registered in AGSkillManager")
    with pytest.raises(GovernanceError, match="proposal is withdrawn"):
        await promote(lw, proposal.id)


@pytest.mark.parametrize("entry", ["promote", "reconcile"])
async def test_a_failed_publication_is_never_completed_for_an_unsafe_source(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway, entry: str
) -> None:
    gateway.fail("approve", DOWN)
    active, result = await promoted(lw, clock)
    assert result.link.pending is SkillAction.APPROVE
    with listener_down(lw):
        await change(lw, active.id, LifecycleAction.SUSPEND)

    if entry == "promote":
        with pytest.raises(GovernanceError, match="knowledge is suspended"):
            await promote(lw, result.proposal.id)
    else:
        await reconcile(lw)
    rejected = await link(lw)
    assert rejected.lifecycle == "REJECTED"
    assert gateway.skills[rejected.skill_id or ""]["lifecycle"] == "REJECTED"
    assert gateway.calls.count("approve") == 1


async def test_a_source_change_during_registration_stops_publication(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    active = await active_procedure(lw, clock)
    proposal = await propose(lw, active)
    await decide(lw, proposal.id)
    register = gateway.register

    async def register_then_suspend(item: SkillPromotionProposal) -> Any:
        state = await register(item)
        with listener_down(lw):
            await change(lw, active.id, LifecycleAction.SUSPEND)
        return state

    monkeypatch.setattr(gateway, "register", register_then_suspend)
    result = await promote(lw, proposal.id)
    assert result.link.lifecycle == "REJECTED"
    assert "approve" not in gateway.calls
    assert result.link.notes[-2:] == ("knowledge is suspended", "rejected in AGSkillManager")


async def test_a_live_listener_during_registration_withdraws_cleanly(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    active = await active_procedure(lw, clock)
    proposal = await propose(lw, active)
    await decide(lw, proposal.id)
    register = gateway.register

    async def register_then_suspend(item: SkillPromotionProposal) -> Any:
        state = await register(item)
        await change(lw, active.id, LifecycleAction.SUSPEND)
        return state

    monkeypatch.setattr(gateway, "register", register_then_suspend)
    result = await promote(lw, proposal.id)
    assert result.link.pending is None
    assert result.link.lifecycle == "REJECTED"
    assert "found unrecorded sk_1 in AGSkillManager" in result.link.notes
    assert gateway.skills["sk_1"]["lifecycle"] == "REJECTED"
    assert "approve" not in gateway.calls
    report = await lw.skills.reconcile(ReconcileSkillsRequest(scope=SCOPE))
    assert report.failed == ()
    (stored,) = await lw.skills.proposals(ListProposalsRequest(scope=SCOPE))
    assert stored.approval is ApprovalState.WITHDRAWN


async def test_a_listener_that_crashes_mid_withdrawal_during_registration_is_completed(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    active = await active_procedure(lw, clock)
    proposal = await propose(lw, active)
    await decide(lw, proposal.id)
    register = gateway.register

    async def crash(*_: object, **__: object) -> SkillLink:
        raise RuntimeError("listener crashed")

    async def register_then_suspend(item: SkillPromotionProposal) -> Any:
        state = await register(item)
        with monkeypatch.context() as patch:
            patch.setattr(lw._skills, "_withdraw_link", crash)
            await change(lw, active.id, LifecycleAction.SUSPEND)
        return state

    monkeypatch.setattr(gateway, "register", register_then_suspend)
    result = await promote(lw, proposal.id)
    assert result.link.lifecycle == "REJECTED"
    assert "approve" not in gateway.calls
    (stored,) = await lw.skills.proposals(ListProposalsRequest(scope=SCOPE))
    assert stored.approval is ApprovalState.WITHDRAWN
    assert stored.decision_reason == "knowledge is suspended"


async def test_knowledge_missing_from_storage_withdraws_the_skill(
    make: Factory, clock: Clock, gateway: FakeGateway
) -> None:
    repository = InMemoryRepository()
    lw = await make(repository=repository)
    active = await active_procedure(lw, clock)
    proposal = await propose(lw, active)
    await decide(lw, proposal.id)
    await promote(lw, proposal.id)
    await Store(repository).commit([Store.delete(KnowledgeArtifact, SCOPE, active.id)])

    await lw.skills.reconcile(ReconcileSkillsRequest(scope=SCOPE))
    (link,) = await lw.skills.links(ListSkillLinksRequest(scope=SCOPE))
    assert link.lifecycle == "REMOVED"
    assert link.notes[-2] == "source knowledge no longer exists"
    assert gateway.skills == {}


async def test_policy_approval_is_rechecked_when_configuration_tightens(
    make: Factory, clock: Clock, gateway: FakeGateway, tmp_path: Path
) -> None:
    path = tmp_path / "lw.db"
    first = await make(
        LearnWeaveConfig(
            storage=StorageConfig(path=path), skills=SkillsConfig(require_proposal_approval=False)
        )
    )
    proposal = await propose(first, await active_procedure(first, clock))
    assert proposal.approved_by == "policy"
    await first.close()

    second = await make(LearnWeaveConfig(storage=StorageConfig(path=path)))
    with pytest.raises(GovernanceError, match="promotion now requires human approval"):
        await promote(second, proposal.id)
    assert gateway.calls == []


async def test_reconciliation_verifies_skills_still_exist(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway
) -> None:
    _, result = await promoted(lw, clock)
    skill_id = result.link.skill_id or ""

    assert (await reconcile(lw)).synced == (result.link.id,)
    assert await link(lw) == result.link

    gateway.fail("find", DOWN)
    assert (await reconcile(lw)).synced == (result.link.id,)
    unverified = await link(lw)
    assert unverified.last_error == "SkillIntegrationError"
    assert unverified.notes == result.link.notes

    gateway.skills[skill_id]["lifecycle"] = "DEPRECATED"
    await reconcile(lw)
    deprecated = await link(lw)
    assert deprecated.lifecycle == "DEPRECATED"
    assert deprecated.notes[-1] == "AGSkillManager reports DEPRECATED"
    assert (await reconcile(lw)).synced == (result.link.id,)
    assert await link(lw) == deprecated


async def test_reconciliation_flags_skills_removed_outside_learnweave(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway
) -> None:
    _, result = await promoted(lw, clock)
    gateway.skills.clear()

    report = await reconcile(lw)
    assert report.flagged == (result.link.id,)
    missing = await link(lw)
    assert missing.lifecycle == "REMOVED"
    assert missing.notes[-1] == "skill no longer exists in AGSkillManager"
    assert (await reconcile(lw)).flagged == (result.link.id,)
