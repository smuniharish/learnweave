from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from learnweave import Components, LearnWeave, LearnWeaveConfig
from learnweave.config import ModelConfig
from tests.support import Clock, ScriptedProvider

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

MODEL = ModelConfig(base_url="https://models.invalid/v1", model="test-model")

type Factory = Callable[..., Awaitable[LearnWeave]]


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def provider() -> ScriptedProvider:
    return ScriptedProvider()


@pytest.fixture
async def make(clock: Clock) -> AsyncIterator[Factory]:
    """Create started LearnWeave instances that are closed after the test."""
    created: list[LearnWeave] = []

    async def factory(config: LearnWeaveConfig | None = None, **components: Any) -> LearnWeave:
        components.setdefault("clock", clock)
        lw = LearnWeave(config or LearnWeaveConfig(), components=Components(**components))
        await lw.start()
        created.append(lw)
        return lw

    yield factory
    for lw in created:
        await lw.close()


@pytest.fixture
async def lw(make: Factory) -> LearnWeave:
    return await make()


@pytest.fixture
async def assisted(make: Factory, provider: ScriptedProvider) -> LearnWeave:
    return await make(LearnWeaveConfig(model=MODEL), model_provider=provider)
