"""Provider-neutral model capability boundary.

LearnWeave asks a model for one JSON object at a time and validates it
locally. `ModelProvider` is the extension point; `ChatCompletionsProvider`
talks to endpoints implementing the widely used chat-completions protocol.
"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any, ClassVar, override

import httpx

from learnweave.core.models import FrozenModel
from learnweave.errors import ModelIntegrationError

if TYPE_CHECKING:
    from learnweave.config import ModelConfig

COMPONENT = "model"
_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)
_RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})
_RETRYABLE_TRANSPORT_ERRORS = (
    httpx.ConnectError,
    httpx.ReadError,
    httpx.WriteError,
    httpx.CloseError,
    httpx.RemoteProtocolError,
)


class ModelRequest(FrozenModel):
    """One structured-output request.

    Attributes:
        task: Assisted task name, recorded in provenance.
        system: Trusted instructions.
        user: Prompt holding untrusted content inside delimited blocks.
        schema_name: Name of the expected output schema.
        json_schema: JSON Schema of the expected object.
    """

    task: str
    system: str
    user: str
    schema_name: str
    json_schema: dict[str, Any]


class ModelResponse(FrozenModel):
    """Parsed model output, not yet validated against the schema.

    Attributes:
        model: Model identifier reported by the provider.
        data: Decoded JSON object.
    """

    model: str
    data: dict[str, Any]


class ModelProvider(ABC):
    """Extension point for any model service that can return a JSON object."""

    integration: ClassVar[str] = "custom"
    """Provider-neutral integration name recorded in model provenance."""

    async def close(self) -> None:  # noqa: B027 - optional hook
        """Release resources."""

    @abstractmethod
    async def complete(self, request: ModelRequest) -> ModelResponse:
        """Return one JSON object answering ``request``.

        Completion must be safe to repeat, including after a timeout. It may
        incur another model charge, but must not perform durable application
        writes. Use a safe error message and mark only transient failures retryable.

        Raises:
            ModelIntegrationError: The call failed or the output is not a JSON object.
        """


def decode_object(content: str) -> dict[str, Any]:
    """Decode a JSON object, tolerating a surrounding Markdown code fence.

    Raises:
        ModelIntegrationError: The content is not a JSON object.
    """
    text = content.strip()
    fenced = _FENCE.match(text)
    if fenced:
        text = fenced.group(1)
    try:
        value = json.loads(text)
    except ValueError:
        raise ModelIntegrationError(
            COMPONENT, "response is not valid JSON", retryable=False
        ) from None
    if not isinstance(value, dict):
        raise ModelIntegrationError(COMPONENT, "response is not a JSON object", retryable=False)
    return value


class ChatCompletionsProvider(ModelProvider):
    """`ModelProvider` for endpoints implementing ``POST {base_url}/chat/completions``.

    JSON-object output is requested; if the endpoint rejects that option the
    request is repeated once without it. Credentials, headers and payloads
    are never logged or included in errors.

    Args:
        config: Endpoint configuration.
        client: Optional preconfigured HTTP client; LearnWeave owns and
            closes a client it creates.
    """

    integration = "chat-completions"

    def __init__(self, config: ModelConfig, client: httpx.AsyncClient | None = None) -> None:
        self._config = config
        self._owned = client is None
        self._client = httpx.AsyncClient(timeout=config.timeout) if client is None else client
        self._json_mode = True

    @override
    async def close(self) -> None:
        if self._owned:
            await self._client.aclose()

    @override
    async def complete(self, request: ModelRequest) -> ModelResponse:
        config = self._config
        body: dict[str, Any] = {
            "model": config.model,
            "messages": [
                {"role": "system", "content": request.system},
                {"role": "user", "content": request.user},
            ],
            "temperature": config.temperature,
            "max_tokens": config.max_output_tokens,
        }
        json_mode = self._json_mode
        response = await self._post(body, json_mode=json_mode)
        if response.status_code == 400 and json_mode:
            self._json_mode = False
            response = await self._post(body, json_mode=False)
        if response.status_code >= 400:
            raise ModelIntegrationError(
                COMPONENT,
                f"endpoint returned HTTP {response.status_code}",
                retryable=response.status_code in _RETRYABLE_STATUS,
            )
        try:
            payload = response.json()
            choice = payload["choices"][0]["message"]["content"]
            reported = payload.get("model")
            model = reported.strip() if isinstance(reported, str) else ""
        except (ValueError, KeyError, IndexError, TypeError):
            raise ModelIntegrationError(
                COMPONENT, "unexpected response shape", retryable=False
            ) from None
        if not isinstance(choice, str):
            raise ModelIntegrationError(COMPONENT, "response has no text content", retryable=False)
        return ModelResponse(model=model or config.model, data=decode_object(choice))

    async def _post(self, body: dict[str, Any], *, json_mode: bool) -> httpx.Response:
        headers = {"Content-Type": "application/json"}
        if self._config.api_key is not None:
            headers["Authorization"] = f"Bearer {self._config.api_key.get_secret_value()}"
        payload = {**body, "response_format": {"type": "json_object"}} if json_mode else body
        url = str(self._config.base_url).rstrip("/") + "/chat/completions"
        try:
            return await self._client.post(
                url, json=payload, headers=headers, timeout=self._config.timeout
            )
        except httpx.TimeoutException:
            raise ModelIntegrationError(COMPONENT, "request timed out", retryable=True) from None
        except (httpx.HTTPError, httpx.InvalidURL, httpx.StreamError) as error:
            raise ModelIntegrationError(
                COMPONENT,
                f"request failed ({type(error).__name__})",
                retryable=isinstance(error, _RETRYABLE_TRANSPORT_ERRORS),
            ) from None


__all__ = [
    "ChatCompletionsProvider",
    "ModelProvider",
    "ModelRequest",
    "ModelResponse",
]
