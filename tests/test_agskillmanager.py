"""Contract tests for the AGSkillManager adapter against the installed package."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError
from skill_manager import (
    FilesystemSkillSource,
    FilesystemSkillSourceConfig,
    SkillLifecycleState,
    SkillManager,
    SkillManagerConfig,
    SkillManagerSetup,
    SkillQuery,
)

from learnweave import Components, LearnWeave, LearnWeaveConfig
from learnweave.config import OperationLimits, RetryPolicy, SkillsConfig
from learnweave.core.resilience import ExternalCaller
from learnweave.errors import OptionalDependencyError, SkillIntegrationError
from learnweave.governance import ChangeLifecycleRequest, LifecycleAction
from learnweave.integrations import agskillmanager as adapter
from learnweave.integrations.agskillmanager import (
    PROPOSAL_KEY,
    AGSkillManagerGateway,
    skill_content,
)
from learnweave.skills import (
    DecideProposalRequest,
    ListSkillLinksRequest,
    PromoteSkillRequest,
    ProposeSkillRequest,
    ReconcileSkillsRequest,
    SyncStatus,
)
from tests.support import SCOPE, active_procedure

if TYPE_CHECKING:
    from learnweave.skills import PromotionResult, SkillPromotionProposal
    from tests.conftest import Factory
    from tests.support import Clock

SECRET = "external-detail-that-must-not-leak"
MISSING = "sk_01ARZ3NDEKTSV4RRFFQ69G5FAV"


@pytest.fixture
def caller() -> ExternalCaller:
    return ExternalCaller(OperationLimits(retry=RetryPolicy(max_attempts=1)))


@pytest.fixture
async def proposal(lw: LearnWeave, clock: Clock) -> SkillPromotionProposal:
    active = await active_procedure(lw, clock)
    return await lw.skills.propose(ProposeSkillRequest(scope=SCOPE, artifact_id=active.id))


def owned_setup(root: Path) -> SkillManagerSetup:
    return SkillManagerSetup(
        config=SkillManagerConfig(allow_agent_skill_creation=True, require_human_approval=True),
        sources=(FilesystemSkillSource(FilesystemSkillSourceConfig(root=root)),),
    )


async def promote_through(lw: LearnWeave, clock: Clock) -> PromotionResult:
    active = await active_procedure(lw, clock)
    proposal = await lw.skills.propose(ProposeSkillRequest(scope=SCOPE, artifact_id=active.id))
    await lw.skills.decide(
        DecideProposalRequest(
            scope=SCOPE, proposal_id=proposal.id, approve=True, principal="sre", reason="reusable"
        )
    )
    return await lw.skills.promote(PromoteSkillRequest(scope=SCOPE, proposal_id=proposal.id))


async def test_learnweave_owned_manager_promotes_and_removes_skills(
    make: Factory, clock: Clock, tmp_path: Path
) -> None:
    directory = tmp_path / "skills"
    lw = await make(
        LearnWeaveConfig(skills=SkillsConfig(skills_directory=directory)), skill_gateway=None
    )
    result = await promote_through(lw, clock)

    assert result.completed
    created = result.link
    assert created.sync is SyncStatus.SYNCED
    assert created.lifecycle == "ACTIVE"
    assert created.skill_version == f"{result.proposal.artifact_version}.0.0"
    assert created.publication == (f"agskillmanager://skills/{created.skill_id}?revision=1")
    assert created.validation == "valid"
    assert any(directory.rglob("*"))
    report = await lw.skills.reconcile(ReconcileSkillsRequest(scope=SCOPE))
    assert report.synced == (created.id,)

    await lw.governance.change(
        ChangeLifecycleRequest(
            scope=SCOPE,
            artifact_id=result.proposal.artifact_id,
            action=LifecycleAction.REVOKE,
            actor="sre",
            reason="replaced",
        )
    )
    (removed,) = await lw.skills.links(ListSkillLinksRequest(scope=SCOPE))
    assert removed.lifecycle == "REMOVED"
    assert removed.sync is SyncStatus.SYNCED
    await lw.close()
    assert directory.exists()


async def test_caller_supplied_manager_is_used_and_left_open(
    make: Factory, clock: Clock, tmp_path: Path
) -> None:
    async with SkillManager(owned_setup(tmp_path)) as manager:
        lw = await make(skill_gateway=None, skill_manager=manager)
        result = await promote_through(lw, clock)
        await lw.close()

        (skill,) = await manager.list_skills(SkillQuery())
        assert skill.skill_id == result.link.skill_id
        assert skill.lifecycle.state is SkillLifecycleState.ACTIVE
        assert skill.provenance.generation_context[PROPOSAL_KEY] == result.proposal.id
        assert skill.metadata.name == result.proposal.name
        assert skill.metadata.tags == ("learnweave", result.proposal.risk.value)


async def test_gateway_lifecycle_contract(
    caller: ExternalCaller, proposal: SkillPromotionProposal, tmp_path: Path
) -> None:
    gateway = AGSkillManagerGateway(caller, directory=tmp_path / "store")
    with pytest.raises(SkillIntegrationError, match="not started") as raised:
        await gateway.find(proposal.id)
    assert not raised.value.retryable

    await gateway.start()
    await gateway.start()
    assert await gateway.find(proposal.id) is None
    registered = await gateway.register(proposal)
    assert registered.lifecycle == "PENDING_APPROVAL"
    assert registered.version == f"{proposal.artifact_version}.0.0"
    assert await gateway.find(proposal.id) == registered
    assert await gateway.find("skp_unknown") is None

    approved = await gateway.approve(
        registered.skill_id, reviewer="sre", reason="ok" * 600, idempotency_key="k-approve"
    )
    assert approved.lifecycle == "ACTIVE"
    assert approved.skill_id == registered.skill_id

    other = proposal.evolve(id="skp_other", name="other-skill")
    pending = await gateway.register(other)
    rejected = await gateway.reject(
        pending.skill_id, reviewer="sre", reason="withdrawn", idempotency_key="k-reject"
    )
    assert rejected.lifecycle == "REJECTED"

    await gateway.remove(approved.skill_id)
    assert await gateway.find(proposal.id) is None
    await gateway.remove(approved.skill_id)
    await gateway.close()
    await gateway.close()
    assert (tmp_path / "store").exists()


async def test_manager_errors_become_sanitized_learnweave_errors(
    caller: ExternalCaller, proposal: SkillPromotionProposal, tmp_path: Path
) -> None:
    gateway = AGSkillManagerGateway(caller, directory=tmp_path)
    await gateway.start()
    try:
        with pytest.raises(SkillIntegrationError) as missing:
            await gateway.approve(MISSING, reviewer="sre", reason=SECRET, idempotency_key="a")
        assert str(missing.value) == "agskillmanager: approve failed (SkillNotFoundError)"
        assert not missing.value.retryable
        assert missing.value.__cause__ is None

        state = await gateway.register(proposal)
        await gateway.reject(state.skill_id, reviewer="sre", reason=SECRET, idempotency_key="r")
        with pytest.raises(SkillIntegrationError, match=r"remove failed \(SkillLifecycleError\)"):
            await gateway.remove(state.skill_id)
        with pytest.raises(SkillIntegrationError, match=r"reject failed \(SkillLifecycleError\)"):
            await gateway.reject(
                state.skill_id, reviewer="sre", reason=SECRET, idempotency_key="r2"
            )
    finally:
        await gateway.close()


async def test_foreign_manager_failures_are_retryable_and_sanitized(
    caller: ExternalCaller, tmp_path: Path
) -> None:
    manager = SkillManager(owned_setup(tmp_path))
    async with manager:
        pass
    gateway = AGSkillManagerGateway(caller, manager=manager)
    await gateway.start()
    with pytest.raises(SkillIntegrationError) as raised:
        await gateway.find("skp_any")
    assert raised.value.retryable
    assert str(raised.value).startswith("agskillmanager: ")
    assert SECRET not in str(raised.value)
    await gateway.close()


async def test_a_failed_close_keeps_the_manager_so_close_can_retry(
    caller: ExternalCaller, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = AGSkillManagerGateway(caller)
    await gateway.start()
    manager, temporary = gateway._manager, gateway._temporary
    assert manager is not None
    assert temporary is not None
    aclose = manager.aclose
    failures = [RuntimeError(SECRET)]

    async def flaky() -> None:
        if failures:
            raise failures.pop()
        await aclose()

    monkeypatch.setattr(manager, "aclose", flaky)
    with pytest.raises(SkillIntegrationError):
        await gateway.close()
    assert (gateway._manager, gateway._temporary) == (manager, temporary)

    await gateway.close()
    assert gateway._manager is None
    assert not temporary.exists()


async def test_a_failed_open_leaves_no_temporary_store(monkeypatch: pytest.MonkeyPatch) -> None:
    created: list[Path] = []
    mkdtemp = tempfile.mkdtemp

    def recording(*args: Any, **kwargs: Any) -> str:
        path = mkdtemp(*args, **kwargs)
        created.append(Path(path))
        return path

    async def broken(self: SkillManager) -> SkillManager:
        raise RuntimeError(SECRET)

    monkeypatch.setattr(tempfile, "mkdtemp", recording)
    monkeypatch.setattr(SkillManager, "__aenter__", broken)
    async with LearnWeave(components=Components()) as lw:
        with pytest.raises(SkillIntegrationError):
            await lw._skills._gateway()
    assert len(created) == 1
    assert not created[0].exists()


async def test_owned_manager_without_directory_uses_a_private_temporary_store(
    caller: ExternalCaller, proposal: SkillPromotionProposal
) -> None:
    gateway = AGSkillManagerGateway(caller)
    await gateway.close()
    await gateway.start()
    state = await gateway.register(proposal)
    temporary = gateway._temporary
    assert temporary is not None
    assert temporary.exists()
    assert await gateway.find(proposal.id) == state
    await gateway.close()
    assert not temporary.exists()


async def test_skill_content_preserves_provenance_and_limits(
    proposal: SkillPromotionProposal,
) -> None:
    skill = skill_content(proposal)
    assert skill.instructions[0].startswith("Applies only when: ")
    assert skill.provenance.generation_context == {
        PROPOSAL_KEY: proposal.id,
        "learnweave_artifact": f"{proposal.artifact_id}@v{proposal.artifact_version}",
    }

    bare = proposal.evolve(
        conditions=(),
        preconditions=(),
        postconditions=(),
        safety_constraints=(),
        steps=tuple(f"step {index}" for index in range(90)),
        required_capabilities=("http",),
    )
    skill = skill_content(bare)
    assert skill.instructions == bare.steps
    assert [capability.name for capability in skill.capabilities] == ["http"]

    full = bare.evolve(safety_constraints=tuple(f"rule {index}" for index in range(10)))
    instructions = skill_content(full).instructions
    assert len(instructions) == 100
    assert instructions[-10:] == tuple(f"Constraint: rule {index}" for index in range(10))

    with pytest.raises(ValidationError, match="needs 101 instructions"):
        full.evolve(postconditions=("done",))
    # Content that bypassed validation is refused, never truncated.
    oversized = full.model_copy(update={"postconditions": ("done",)})
    with pytest.raises(SkillIntegrationError, match="101 instructions") as raised:
        skill_content(oversized)
    assert not raised.value.retryable


async def test_skill_text_is_passed_whole(
    caller: ExternalCaller, proposal: SkillPromotionProposal, tmp_path: Path
) -> None:
    long = "x" * 3_999
    gateway = AGSkillManagerGateway(caller, directory=tmp_path)
    await gateway.start()
    try:
        state = await gateway.register(proposal.evolve(description=long))
        approved = await gateway.approve(
            state.skill_id, reviewer="sre-lead", reason=long, idempotency_key="k"
        )
        assert approved.lifecycle == "ACTIVE"
    finally:
        await gateway.close()
    with pytest.raises(ValidationError):
        proposal.evolve(description="x" * 4_001)


@pytest.mark.parametrize("operation", ["approve", "reject", "remove"])
async def test_invalid_skill_ids_fail_permanently_without_calling_the_manager(
    operation: str, caller: ExternalCaller, tmp_path: Path
) -> None:
    gateway = AGSkillManagerGateway(caller, directory=tmp_path)
    await gateway.start()
    try:
        kwargs = (
            {}
            if operation == "remove"
            else {
                "reviewer": "sre",
                "reason": SECRET,
                "idempotency_key": "k",
            }
        )
        with pytest.raises(SkillIntegrationError) as raised:
            await getattr(gateway, operation)("not a skill id", **kwargs)
        assert str(raised.value) == f"agskillmanager: {operation} failed (ValidationError)"
        assert not raised.value.retryable
        assert raised.value.__cause__ is None
    finally:
        await gateway.close()


@pytest.mark.parametrize("installed", ["4.0.0", "2.9.1", "dev"])
async def test_unsupported_versions_are_rejected_before_use(
    make: Factory, clock: Clock, monkeypatch: pytest.MonkeyPatch, installed: str
) -> None:
    monkeypatch.setattr(adapter.metadata, "version", lambda name: installed)
    lw = await make(skill_gateway=None)
    active = await active_procedure(lw, clock)
    proposal = await lw.skills.propose(ProposeSkillRequest(scope=SCOPE, artifact_id=active.id))
    await lw.skills.decide(
        DecideProposalRequest(
            scope=SCOPE, proposal_id=proposal.id, approve=True, principal="sre", reason="ok"
        )
    )
    with pytest.raises(OptionalDependencyError, match=f"AGSkillManager {installed} is not"):
        await lw.skills.promote(PromoteSkillRequest(scope=SCOPE, proposal_id=proposal.id))


def test_missing_distribution_metadata_is_unsupported(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(name: str) -> str:
        raise adapter.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(adapter.metadata, "version", missing)
    with pytest.raises(OptionalDependencyError, match="AGSkillManager unknown"):
        adapter.require_supported_version()
    monkeypatch.undo()
    adapter.require_supported_version()


async def test_registration_retries_never_duplicate_skills(
    proposal: SkillPromotionProposal, tmp_path: Path
) -> None:
    caller = ExternalCaller(OperationLimits(retry=RetryPolicy(max_attempts=3, initial_delay=0.0)))
    async with SkillManager(owned_setup(tmp_path)) as manager:
        generate = manager.generate_skill
        calls: list[int] = []

        async def lost_reply(request: object) -> object:
            calls.append(1)
            await generate(request)  # type: ignore[arg-type]
            raise ConnectionResetError("reply lost")

        manager.generate_skill = lost_reply  # type: ignore[method-assign]
        gateway = AGSkillManagerGateway(caller, manager=manager)
        await gateway.start()
        state = await gateway.register(proposal)

        assert calls == [1]
        (skill,) = await manager.list_skills(SkillQuery())
        assert skill.skill_id == state.skill_id
        await gateway.close()
