"""End-to-end learning lifecycle through the public facade."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from learnweave import ClosedError, ConfigurationError, LearnWeave, LearnWeaveConfig
from learnweave.config import StorageConfig
from learnweave.consumption import RetrieveKnowledgeRequest
from learnweave.evaluation import EvaluateLearningRequest
from learnweave.governance import ChangeLifecycleRequest, LifecycleAction
from learnweave.knowledge import KnowledgeStatus
from learnweave.orchestration import RunLearningRequest, RunStatus
from learnweave.skills import (
    DecideProposalRequest,
    ListSkillLinksRequest,
    PromoteSkillRequest,
    ProposeSkillRequest,
    SyncStatus,
)
from tests.conftest import MODEL
from tests.support import (
    RECOVERY_CONTEXT,
    SCOPE,
    ScriptedProvider,
    active_procedure,
    pending_procedure,
)

if TYPE_CHECKING:
    from pathlib import Path

    from tests.conftest import Factory
    from tests.support import Clock, FakeGateway


async def test_experience_becomes_governed_retrievable_skill(
    lw: LearnWeave, clock: Clock, gateway: FakeGateway
) -> None:
    pending = await pending_procedure(lw)
    assert pending.status is KnowledgeStatus.PENDING_REVIEW
    found = await lw.knowledge.retrieve(RetrieveKnowledgeRequest(scope=SCOPE, query="recover 503"))
    assert found.items == ()

    active = await active_procedure(lw, clock)
    assert active.status is KnowledgeStatus.ACTIVE
    assert active.evidence.strength >= 0.6
    found = await lw.knowledge.retrieve(
        RetrieveKnowledgeRequest(scope=SCOPE, query="recover from 503", context=RECOVERY_CONTEXT)
    )
    assert [item.artifact.id for item in found.items] == [active.id]
    assert found.warnings == ()

    proposal = await lw.skills.propose(
        ProposeSkillRequest(
            scope=SCOPE, artifact_id=active.id, expected_version=active.version, name="recover-503"
        )
    )
    await lw.skills.decide(
        DecideProposalRequest(
            scope=SCOPE, proposal_id=proposal.id, approve=True, principal="sre", reason="reusable"
        )
    )
    result = await lw.skills.promote(PromoteSkillRequest(scope=SCOPE, proposal_id=proposal.id))
    assert result.completed
    assert result.link.sync is SyncStatus.SYNCED
    skill_id = result.link.skill_id
    assert skill_id is not None
    assert gateway.skills[skill_id]["lifecycle"] == "ACTIVE"

    await lw.governance.change(
        ChangeLifecycleRequest(
            scope=SCOPE,
            artifact_id=active.id,
            action=LifecycleAction.REVOKE,
            actor="sre",
            reason="runbook replaced",
        )
    )
    assert gateway.skills == {}
    (link,) = await lw.skills.links(ListSkillLinksRequest(scope=SCOPE))
    assert link.sync is SyncStatus.SYNCED
    found = await lw.knowledge.retrieve(RetrieveKnowledgeRequest(scope=SCOPE, query="recover 503"))
    assert found.items == ()
    health = await lw.evaluation.evaluate(EvaluateLearningRequest(scope=SCOPE))
    assert health.knowledge_by_status == {"revoked": 1}


async def test_runs_are_idempotent_by_key(lw: LearnWeave) -> None:
    await pending_procedure(lw)
    first = await lw.learning.run(RunLearningRequest(scope=SCOPE, idempotency_key="nightly"))
    again = await lw.learning.run(RunLearningRequest(scope=SCOPE, idempotency_key="nightly"))
    assert first.status is RunStatus.COMPLETED
    assert again == first


async def test_sqlite_state_survives_restart(make: Factory, tmp_path: Path, clock: Clock) -> None:
    config = LearnWeaveConfig(storage=StorageConfig(path=tmp_path / "learnweave.db"))
    first = await make(config)
    active = await active_procedure(first, clock)
    await first.close()

    second = await make(config)
    found = await second.knowledge.retrieve(
        RetrieveKnowledgeRequest(scope=SCOPE, query="recover from 503", context=RECOVERY_CONTEXT)
    )
    assert [item.artifact.id for item in found.items] == [active.id]


async def test_lifecycle_is_explicit_and_closed_instances_stay_closed(
    provider: ScriptedProvider,
) -> None:
    lw = LearnWeave(LearnWeaveConfig(model=MODEL), components=None)
    await lw.close()
    with pytest.raises(ClosedError):
        await lw.start()

    async with LearnWeave() as lw:
        await lw.start()
    await lw.close()

    with pytest.raises(ConfigurationError):
        LearnWeave(components=__import__("learnweave").Components(model_provider=provider))
