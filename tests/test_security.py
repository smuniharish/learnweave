"""Access control: policies, fail-closed checks, isolation and production defaults."""

from __future__ import annotations

from typing import TYPE_CHECKING, override

import pytest

from learnweave import (
    AccessDeniedError,
    Components,
    ConfigurationError,
    Deployment,
    LearnWeave,
    LearnWeaveConfig,
    Scope,
)
from learnweave.config import SkillsConfig, StorageConfig
from learnweave.core import (
    AccessCheck,
    AccessGrant,
    AccessPolicy,
    Action,
    AllowAllPolicy,
    DenyAllPolicy,
    Identity,
    ScopedAccessPolicy,
    SourceKind,
)
from learnweave.experiences import (
    CorrectExperienceRequest,
    DeleteExperiencesRequest,
    GetExperienceRequest,
    IngestExperiencesRequest,
    ListExperiencesRequest,
)
from learnweave.knowledge import GetKnowledgeRequest
from learnweave.orchestration import RunKind, RunLearningRequest, StageStatus
from learnweave.repositories import Durability, InMemoryRepository, SQLiteRepository
from tests.support import OTHER_SCOPE, SCOPE, active_procedure, recovery

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from tests.conftest import Factory
    from tests.support import Clock

EVERYTHING = frozenset(Action)
OPS_ONLY = Scope(tenant_id="acme", namespace="billing")


class Switchable(AccessPolicy):
    """Allows everything while a test arranges data, then delegates."""

    def __init__(self) -> None:
        self.inner: AccessPolicy = AllowAllPolicy()

    @override
    async def allows(self, check: AccessCheck) -> bool:
        return await self.inner.allows(check)

    @override
    async def identify(self, principal: str | None) -> Identity | None:
        return await self.inner.identify(principal)


class Broken(AccessPolicy):
    def __init__(self, result: object = None, error: Exception | None = None) -> None:
        self.result, self.error = result, error

    @override
    async def allows(self, check: AccessCheck) -> bool:
        if self.error is not None:
            raise self.error
        return self.result  # type: ignore[return-value]


def check(principal: str | None, scope: Scope = SCOPE, action: Action = Action.READ) -> AccessCheck:
    return AccessCheck(principal=principal, scope=scope, action=action, operation="test.op")


async def test_scoped_policy_grants_only_what_is_listed() -> None:
    policy = ScopedAccessPolicy(
        [
            AccessGrant(principal="alice", tenant_id="acme", actions=frozenset({Action.READ})),
            AccessGrant(
                principal="alice",
                tenant_id="acme",
                namespaces=frozenset({"ops"}),
                actions=frozenset({Action.WRITE}),
            ),
            AccessGrant(principal="bob", tenant_id="globex", actions=EVERYTHING),
        ]
    )

    assert await policy.allows(check("alice"))
    assert await policy.allows(check("alice", OPS_ONLY))
    assert await policy.allows(check("alice", action=Action.WRITE))
    assert not await policy.allows(check("alice", OPS_ONLY, Action.WRITE))
    assert not await policy.allows(check("alice", action=Action.DELETE))
    assert not await policy.allows(check("alice", OTHER_SCOPE))
    assert await policy.allows(check("bob", OTHER_SCOPE, Action.DELETE))
    assert not await policy.allows(check("bob"))
    assert not await policy.allows(check(None))
    assert not await policy.allows(check("carol"))
    assert not await DenyAllPolicy().allows(check("alice"))


async def test_policies_identify_only_principals_they_know() -> None:
    assert await Broken().identify("alice") is None
    policy = ScopedAccessPolicy(
        [
            AccessGrant(
                principal="alice",
                tenant_id="acme",
                actions=EVERYTHING,
                principal_kind=SourceKind.HUMAN,
            ),
            AccessGrant(
                principal="alice",
                tenant_id="globex",
                actions=frozenset({Action.READ}),
                principal_kind=SourceKind.HUMAN,
            ),
            AccessGrant(principal="bob", tenant_id="acme", actions=EVERYTHING),
            AccessGrant(
                principal="eve",
                tenant_id="acme",
                actions=EVERYTHING,
                principal_kind=SourceKind.HUMAN,
            ),
            AccessGrant(
                principal="eve",
                tenant_id="globex",
                actions=EVERYTHING,
                principal_kind=SourceKind.AGENT,
            ),
        ]
    )
    assert await policy.identify("alice") == Identity(principal="alice", kind=SourceKind.HUMAN)
    # Unknown kinds, unknown principals and conflicting declarations identify nobody.
    assert await policy.identify("bob") is None
    assert await policy.identify("carol") is None
    assert await policy.identify("eve") is None
    assert await policy.identify(None) is None


@pytest.mark.parametrize(
    ("policy", "reason"),
    [
        (Broken(error=RuntimeError("identity provider down")), "access check failed"),
        (Broken(result=None), "not permitted in this scope"),
        (Broken(result="yes"), "not permitted in this scope"),
        (DenyAllPolicy(), "not permitted in this scope"),
    ],
)
async def test_access_checks_fail_closed(make: Factory, policy: AccessPolicy, reason: str) -> None:
    lw = await make(access_policy=policy)
    with pytest.raises(AccessDeniedError, match=reason) as raised:
        await lw.experiences.list(ListExperiencesRequest(scope=SCOPE, principal="alice"))
    if isinstance(policy, Broken) and policy.error is not None:
        assert raised.value.__cause__ is policy.error


async def test_tenants_and_permissions_are_isolated(make: Factory) -> None:
    lw = await make(
        access_policy=ScopedAccessPolicy(
            [
                AccessGrant(principal="writer", tenant_id="acme", actions=EVERYTHING),
                AccessGrant(principal="reader", tenant_id="acme", actions=frozenset({Action.READ})),
                AccessGrant(principal="rival", tenant_id="globex", actions=EVERYTHING),
            ]
        )
    )
    ingested = await lw.experiences.ingest(
        IngestExperiencesRequest(scope=SCOPE, experiences=(recovery(1),), principal="writer")
    )
    experience_id = ingested.items[0].experience_id
    get = GetExperienceRequest(scope=SCOPE, experience_id=experience_id, principal="reader")
    assert (await lw.experiences.get(get)).experience.id == experience_id

    denied: list[Callable[[], Awaitable[object]]] = [
        lambda: lw.experiences.get(get.model_copy(update={"principal": "rival"})),
        lambda: lw.experiences.get(get.model_copy(update={"principal": None})),
        lambda: lw.experiences.ingest(
            IngestExperiencesRequest(scope=SCOPE, experiences=(recovery(2),), principal="reader")
        ),
        lambda: lw.experiences.ingest(
            IngestExperiencesRequest(scope=SCOPE, experiences=(recovery(2),), principal="rival")
        ),
        lambda: lw.experiences.delete(
            DeleteExperiencesRequest(
                scope=SCOPE,
                experience_ids=frozenset({experience_id}),
                reason="retention_expired",
                principal="reader",
            )
        ),
        lambda: lw.experiences.correct(
            CorrectExperienceRequest(
                scope=SCOPE,
                experience_id=experience_id,
                replacement=recovery(1, ok=False),
                reason="wrong outcome",
                principal="rival",
            )
        ),
    ]
    for operation in denied:
        with pytest.raises(AccessDeniedError):
            await operation()

    corrected = await lw.experiences.correct(
        CorrectExperienceRequest(
            scope=SCOPE,
            experience_id=experience_id,
            replacement=recovery(1, ok=False),
            reason="wrong outcome",
            principal="writer",
        )
    )
    assert corrected.experience.corrects == experience_id
    rival_view = await lw.experiences.list(
        ListExperiencesRequest(scope=OTHER_SCOPE, principal="rival")
    )
    assert rival_view == ()


async def test_learning_runs_cannot_exceed_their_callers_permissions(
    make: Factory, clock: Clock
) -> None:
    policy = Switchable()
    lw = await make(
        LearnWeaveConfig(skills=SkillsConfig(auto_promote=True, require_proposal_approval=False)),
        access_policy=policy,
    )
    active = await active_procedure(lw, clock)
    policy.inner = ScopedAccessPolicy(
        [
            AccessGrant(principal="learner", tenant_id="acme", actions=frozenset({Action.LEARN})),
            AccessGrant(principal="ops", tenant_id="acme", actions=EVERYTHING),
        ]
    )

    limited = await lw.learning.run(
        RunLearningRequest(scope=SCOPE, kind=RunKind.RECONCILE, principal="learner")
    )
    stages = {stage.name: stage for stage in limited.stages}
    assert stages["index"].status is StageStatus.FAILED
    assert stages["index"].detail == "AccessDeniedError"

    promoted = await lw.learning.run(
        RunLearningRequest(scope=SCOPE, kind=RunKind.SKILLS, principal="ops")
    )
    counts = {stage.name: stage.counts for stage in promoted.stages}
    assert counts["skills"]["promoted"] == 1

    with pytest.raises(AccessDeniedError):
        await lw.learning.run(RunLearningRequest(scope=SCOPE, kind=RunKind.SKILLS))
    with pytest.raises(AccessDeniedError):
        await lw.knowledge.get(
            GetKnowledgeRequest(scope=SCOPE, artifact_id=active.id, principal="learner")
        )


class UndeclaredRepository(InMemoryRepository):
    """A custom repository that never declared its durability."""

    @property
    @override
    def durability(self) -> Durability:
        return Durability.UNKNOWN


class DurableStore(InMemoryRepository):
    """Stands in for a custom repository backed by durable storage."""

    @property
    @override
    def durability(self) -> Durability:
        return Durability.DURABLE


def test_production_rejects_development_defaults(tmp_path: Path) -> None:
    production = LearnWeaveConfig(deployment=Deployment.PRODUCTION)
    durable = production.model_copy(update={"storage": StorageConfig(path=tmp_path / "lw.db")})
    policy = ScopedAccessPolicy([])

    with pytest.raises(ConfigurationError, match="AllowAllPolicy and durable storage"):
        LearnWeave(production)
    with pytest.raises(ConfigurationError, match=r"AllowAllPolicy$"):
        LearnWeave(durable)
    with pytest.raises(ConfigurationError, match="durable storage"):
        LearnWeave(production, components=Components(access_policy=policy))
    with pytest.raises(ConfigurationError, match="durable storage"):
        LearnWeave(
            durable,
            components=Components(access_policy=policy, repository=InMemoryRepository()),
        )

    LearnWeave(durable, components=Components(access_policy=policy))
    for undeclared in (UndeclaredRepository(), InMemoryRepository()):
        with pytest.raises(ConfigurationError, match=r"Durability\.DURABLE"):
            LearnWeave(durable, components=Components(access_policy=policy, repository=undeclared))
    LearnWeave(production, components=Components(access_policy=policy, repository=DurableStore()))
    LearnWeave(
        production,
        components=Components(
            access_policy=DenyAllPolicy(), repository=SQLiteRepository(tmp_path / "custom.db")
        ),
    )
    LearnWeave(LearnWeaveConfig())
