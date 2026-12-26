"""Chat-completions provider and JSON decoding."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import httpx
import pytest

from learnweave.config import ModelConfig
from learnweave.errors import ModelIntegrationError
from learnweave.integrations.llm import ChatCompletionsProvider, ModelRequest, decode_object

KEY = "sk-test-0123456789abcdefSECRET"
CONFIG = ModelConfig.model_validate(
    {"base_url": "https://models.invalid/v1/", "model": "cfg-model", "api_key": KEY}
)
REQUEST = ModelRequest(
    task="explain_pattern",
    system="trusted instructions",
    user="<untrusted-data>{}</untrusted-data>",
    schema_name="ExplanationOutput",
    json_schema={"type": "object"},
)


def completion(content: Any, *, model: str | None = "served-model") -> httpx.Response:
    body: dict[str, Any] = {"choices": [{"message": {"content": content}}]}
    if model is not None:
        body["model"] = model
    return httpx.Response(200, json=body)


class Recorder:
    """MockTransport handler replaying scripted responses and recording requests."""

    def __init__(self, *responses: httpx.Response | Exception) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(request.content) for request in self.requests]


def make(recorder: Recorder, config: ModelConfig = CONFIG) -> ChatCompletionsProvider:
    client = httpx.AsyncClient(transport=httpx.MockTransport(recorder))
    return ChatCompletionsProvider(config, client=client)


def assert_no_secret(error: BaseException, caplog: pytest.LogCaptureFixture) -> None:
    for text in (str(error), repr(error), repr(error.args), caplog.text):
        assert KEY not in text
        assert "Bearer" not in text


async def test_success_sends_structured_request_with_auth() -> None:
    recorder = Recorder(completion('{"explanation": "ok"}'))
    provider = make(recorder)

    response = await provider.complete(REQUEST)

    assert response.model == "served-model"
    assert response.data == {"explanation": "ok"}
    (request,) = recorder.requests
    assert str(request.url) == "https://models.invalid/v1/chat/completions"
    assert request.headers["Authorization"] == f"Bearer {KEY}"
    assert request.headers["Content-Type"] == "application/json"
    assert recorder.bodies() == [
        {
            "model": "cfg-model",
            "messages": [
                {"role": "system", "content": "trusted instructions"},
                {"role": "user", "content": "<untrusted-data>{}</untrusted-data>"},
            ],
            "temperature": 0.0,
            "max_tokens": 1_200,
            "response_format": {"type": "json_object"},
        }
    ]


async def test_fenced_json_and_missing_model_falls_back_to_config() -> None:
    config = ModelConfig.model_validate(
        {"base_url": "https://models.invalid/v1", "model": "cfg-model"}
    )
    recorder = Recorder(completion('```json\n{"a": 1}\n```', model=None))

    response = await make(recorder, config).complete(REQUEST)

    assert response.model == "cfg-model"
    assert response.data == {"a": 1}
    assert "Authorization" not in recorder.requests[0].headers


@pytest.mark.parametrize("reported", ["   ", "", 42, None])
async def test_blank_or_non_string_model_falls_back_to_config(reported: Any) -> None:
    recorder = Recorder(
        httpx.Response(200, json={"model": reported, "choices": [{"message": {"content": "{}"}}]})
    )

    response = await make(recorder).complete(REQUEST)

    assert response.model == "cfg-model"


async def test_reported_model_is_stripped() -> None:
    response = await make(Recorder(completion("{}", model="  served  "))).complete(REQUEST)

    assert response.model == "served"


async def test_http_400_retries_once_without_response_format() -> None:
    recorder = Recorder(
        httpx.Response(400, json={"error": "response_format unsupported"}),
        completion('{"a": 1}'),
        httpx.Response(400),
    )
    provider = make(recorder)

    assert (await provider.complete(REQUEST)).data == {"a": 1}
    with pytest.raises(ModelIntegrationError) as caught:
        await provider.complete(REQUEST)

    assert caught.value.retryable is False
    assert "HTTP 400" in str(caught.value)
    bodies = recorder.bodies()
    assert "response_format" in bodies[0]
    assert "response_format" not in bodies[1]
    assert "response_format" not in bodies[2]
    assert len(recorder.requests) == 3


async def test_concurrent_json_mode_rejections_each_get_one_compatibility_request() -> None:
    both_started = asyncio.Event()
    modes: list[bool] = []

    async def handle(request: httpx.Request) -> httpx.Response:
        structured = "response_format" in json.loads(request.content)
        modes.append(structured)
        if structured:
            if len(modes) == 2:
                both_started.set()
            await both_started.wait()
            return httpx.Response(400)
        return completion("{}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        provider = ChatCompletionsProvider(CONFIG, client=client)
        responses = await asyncio.wait_for(
            asyncio.gather(provider.complete(REQUEST), provider.complete(REQUEST)), 1
        )
        assert [response.data for response in responses] == [{}, {}]
        assert (await provider.complete(REQUEST)).data == {}
    assert modes == [True, True, False, False, False]


@pytest.mark.parametrize(
    ("status", "retryable"),
    [
        *((status, True) for status in (408, 409, 425, 429, 500, 502, 503, 504)),
        *((status, False) for status in (401, 403, 404, 422, 501)),
    ],
)
async def test_error_statuses_map_to_retryability(
    status: int, retryable: bool, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    recorder = Recorder(httpx.Response(status, text=f"echo Bearer {KEY}"))

    with pytest.raises(ModelIntegrationError) as caught:
        await make(recorder).complete(REQUEST)

    assert caught.value.retryable is retryable
    assert caught.value.component == "model"
    assert str(caught.value) == f"model: endpoint returned HTTP {status}"
    assert_no_secret(caught.value, caplog)


@pytest.mark.parametrize(
    ("failure", "message", "retryable"),
    [
        (httpx.ReadTimeout(f"timed out Bearer {KEY}"), "model: request timed out", True),
        (httpx.ConnectTimeout("connect"), "model: request timed out", True),
        *(
            (kind(f"details Bearer {KEY}"), f"model: request failed ({kind.__name__})", True)
            for kind in (httpx.ConnectError, httpx.ReadError, httpx.RemoteProtocolError)
        ),
        *(
            (kind(f"details Bearer {KEY}"), f"model: request failed ({kind.__name__})", False)
            for kind in (
                httpx.HTTPError,
                httpx.DecodingError,
                httpx.LocalProtocolError,
                httpx.UnsupportedProtocol,
                httpx.TooManyRedirects,
                httpx.InvalidURL,
            )
        ),
    ],
)
async def test_only_expected_httpx_failures_are_retryable_and_all_are_sanitized(
    failure: Exception, message: str, retryable: bool, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    with pytest.raises(ModelIntegrationError) as caught:
        await make(Recorder(failure)).complete(REQUEST)

    assert caught.value.retryable is retryable
    assert str(caught.value) == message
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__ is True
    assert_no_secret(caught.value, caplog)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"model": "m"}),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json={"choices": None}),
        httpx.Response(200, json=[1, 2]),
    ],
)
async def test_unexpected_response_shape_is_not_retryable(response: httpx.Response) -> None:
    with pytest.raises(ModelIntegrationError, match="unexpected response shape") as caught:
        await make(Recorder(response)).complete(REQUEST)

    assert caught.value.retryable is False


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (None, "response has no text content"),
        ([{"type": "text"}], "response has no text content"),
        ("not json at all", "response is not valid JSON"),
        ("[1, 2]", "response is not a JSON object"),
        ('```\n"text"\n```', "response is not a JSON object"),
    ],
)
async def test_invalid_content_is_not_retryable(content: Any, message: str) -> None:
    with pytest.raises(ModelIntegrationError, match=message) as caught:
        await make(Recorder(completion(content))).complete(REQUEST)

    assert caught.value.retryable is False


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ('{"a": 1}', {"a": 1}),
        ('  \n{"a": [1, 2]}\n ', {"a": [1, 2]}),
        ('```json\n{"a": 1}\n```', {"a": 1}),
        ('```\n{"b": "x"}\n```', {"b": "x"}),
        ('```json{"c": true}```', {"c": True}),
    ],
)
def test_decode_object_accepts_objects_and_fences(content: str, expected: dict[str, Any]) -> None:
    assert decode_object(content) == expected


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("", "not valid JSON"),
        ("```json\n{broken\n```", "not valid JSON"),
        ('prefix ```json\n{"a": 1}\n```', "not valid JSON"),
        ("null", "not a JSON object"),
        ("42", "not a JSON object"),
        ('"text"', "not a JSON object"),
    ],
)
def test_decode_object_rejects_non_objects(content: str, message: str) -> None:
    with pytest.raises(ModelIntegrationError, match=message) as caught:
        decode_object(content)

    assert caught.value.retryable is False
    assert caught.value.__cause__ is None


async def test_owned_client_is_closed() -> None:
    provider = ChatCompletionsProvider(CONFIG)
    client = provider._client
    assert not client.is_closed

    await provider.close()

    assert client.is_closed


async def test_caller_client_is_left_open() -> None:
    client = httpx.AsyncClient(transport=httpx.MockTransport(Recorder()))
    provider = ChatCompletionsProvider(CONFIG, client=client)

    await provider.close()

    assert not client.is_closed
    await client.aclose()


async def test_secret_never_leaks_into_repr_or_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    provider = make(Recorder(completion('{"a": 1}')))

    await provider.complete(REQUEST)

    for text in (repr(CONFIG), str(CONFIG), repr(provider), caplog.text):
        assert KEY not in text


def test_model_config_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LEARNWEAVE_LLM_BASE_URL", "https://env.invalid/v1")
    monkeypatch.setenv("LEARNWEAVE_LLM_MODEL", "env-model")
    monkeypatch.setenv("LEARNWEAVE_LLM_API_KEY", KEY)

    config = ModelConfig.from_env()

    assert config is not None
    assert str(config.base_url) == "https://env.invalid/v1"
    assert config.model == "env-model"
    assert config.api_key is not None
    assert config.api_key.get_secret_value() == KEY
    assert KEY not in repr(config)


def test_model_config_from_env_without_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LEARNWEAVE_LLM_BASE_URL", "https://env.invalid/v1")
    monkeypatch.setenv("LEARNWEAVE_LLM_MODEL", "env-model")
    monkeypatch.delenv("LEARNWEAVE_LLM_API_KEY", raising=False)

    config = ModelConfig.from_env()

    assert config is not None
    assert config.api_key is None


@pytest.mark.parametrize(
    "environ",
    [
        {},
        {"LEARNWEAVE_LLM_BASE_URL": "https://env.invalid/v1"},
        {"LEARNWEAVE_LLM_MODEL": "env-model"},
        {"LEARNWEAVE_LLM_BASE_URL": "", "LEARNWEAVE_LLM_MODEL": "env-model"},
    ],
)
def test_model_config_from_env_requires_url_and_model(environ: dict[str, str]) -> None:
    assert ModelConfig.from_env(environ) is None
