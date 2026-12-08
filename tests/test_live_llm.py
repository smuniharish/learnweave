"""Opt-in structured call against a real chat-completions endpoint."""

from __future__ import annotations

import json

import pytest

from learnweave import LearnWeave, LearnWeaveConfig
from learnweave.config import ModelConfig
from learnweave.core import ModelValidation, SourceKind
from learnweave.experiences import InterpretExperienceRequest
from learnweave.integrations.llm import ChatCompletionsProvider, ModelRequest
from tests.support import SCOPE, START, provenance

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


@pytest.mark.live_llm
@pytest.mark.skipif(
    LIVE is None, reason="set LEARNWEAVE_LLM_BASE_URL and LEARNWEAVE_LLM_MODEL to run"
)
async def test_real_interpretation_records_truthful_provenance() -> None:
    assert LIVE is not None
    text = (
        "Checkout returned HTTP 503 twice. The on-call engineer waited 30 seconds, "
        "ran the health check and retried; the third attempt succeeded."
    )
    async with LearnWeave(LearnWeaveConfig(model=LIVE)) as lw:
        result = await lw.experiences.interpret(
            InterpretExperienceRequest(
                scope=SCOPE, text=text, provenance=provenance("ticket-bot"), occurred_at=START
            )
        )

    serialized = result.model_dump_json()
    assert LIVE.api_key is None or LIVE.api_key.get_secret_value() not in serialized
    if result.model_assisted:
        # The model is credited only when its output passed local validation.
        assert result.model is not None
        assert result.model.validation is ModelValidation.ACCEPTED
        assert result.model.requested_model == LIVE.model
        assert result.model.integration
        assert result.draft.provenance.model == result.model
        assert all(
            o.provenance is None or o.provenance.source_kind is SourceKind.MODEL
            for o in result.draft.observations
        )
    else:
        # A fallback is reported and never attributed to the model.
        assert result.fallback_reason
        assert result.model is None
        assert result.draft.provenance.model is None
