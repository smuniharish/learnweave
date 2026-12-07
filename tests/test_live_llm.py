"""Opt-in structured call against a real chat-completions endpoint."""

from __future__ import annotations

import json

import pytest

from learnweave.config import ModelConfig
from learnweave.integrations.llm import ChatCompletionsProvider, ModelRequest

LIVE = ModelConfig.from_env()


@pytest.mark.live_llm
@pytest.mark.skipif(
    LIVE is None, reason="set LEARNWEAVE_LLM_BASE_URL and LEARNWEAVE_LLM_MODEL to run"
)
async def test_real_endpoint_returns_schema_valid_object() -> None:
    assert LIVE is not None
    schema = {
        "type": "object",
        "properties": {"answer": {"type": "string"}, "count": {"type": "integer"}},
        "required": ["answer", "count"],
        "additionalProperties": False,
    }
    request = ModelRequest(
        task="live_check",
        system="Answer with exactly one JSON object matching this JSON Schema: "
        + json.dumps(schema),
        user='Return {"answer": "ok", "count": 3}.',
        schema_name="LiveCheck",
        json_schema=schema,
    )
    provider = ChatCompletionsProvider(LIVE)
    try:
        response = await provider.complete(request)
    finally:
        await provider.close()

    assert response.model
    assert set(response.data) == {"answer", "count"}
    assert isinstance(response.data["answer"], str)
    assert isinstance(response.data["count"], int)
