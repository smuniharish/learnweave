# Writing a model provider

The built-in provider calls any chat-completions endpoint
(`POST {base_url}/chat/completions`). Write a provider only for an SDK or a
different protocol.

## Contents

- [The contract](#the-contract)
- [What LearnWeave does with the answer](#what-learnweave-does-with-the-answer)
- [Errors](#errors)
- [Configuration still applies](#configuration-still-applies)
- [Testing](#testing)

## The contract

```python
from learnweave import ModelIntegrationError
from learnweave.integrations import ModelProvider, ModelRequest, ModelResponse


class SdkProvider(ModelProvider):
    integration = "my-sdk"  # recorded in model provenance

    def __init__(self, client: Client) -> None:
        self._client = client

    async def complete(self, request: ModelRequest) -> ModelResponse:
        try:
            reply = await self._client.generate(
                system=request.system,
                prompt=request.user,
                response_schema=request.json_schema,
            )
        except TimeoutError as error:
            raise ModelIntegrationError("my-sdk", "the request timed out") from error
        if not isinstance(reply.json, dict):
            raise ModelIntegrationError("my-sdk", "the reply is not a JSON object", retryable=False)
        return ModelResponse(model=reply.model, data=reply.json)

    async def close(self) -> None:
        await self._client.aclose()
```

| `ModelRequest` field | Meaning |
| --- | --- |
| `task` | Which assisted operation is asking, such as interpreting an experience |
| `system` | Trusted instructions; send them as the system message |
| `user` | The prompt; untrusted content is inside delimited blocks, keep it there |
| `schema_name`, `json_schema` | The JSON object expected back |

Return one decoded JSON object as `ModelResponse(model=..., data=...)`.
`close` is optional; LearnWeave calls it on shutdown.

## What LearnWeave does with the answer

- It validates `data` against the task's schema, whatever the provider says.
- Model output is drafted text and suggestions only. It never activates
  knowledge, changes evidence or counts as verification; reworded claims must
  be entailed by the original (`ModelConfig.min_claim_entailment`).
- Operations fall back to their deterministic behaviour where they can, and
  record when a result was model-assisted.

So a provider never needs to post-process for safety, and must not add
content of its own to `data`.

## Errors

Raise `ModelIntegrationError(component, message, retryable=...)` for every
failure. `retryable=True` (the default) suits timeouts, rate limits and
server errors; use `retryable=False` for invalid credentials, an unknown
model or malformed output. Messages must not contain prompts, outputs or
keys. Never return a fake empty object to hide a failure.

## Configuration still applies

Pass the provider with `Components(model_provider=SdkProvider(client))`.
`LearnWeaveConfig.model` must still be set, because its limits apply:
`timeout`, `max_output_tokens`, `max_input_chars`, `temperature` and
`min_claim_entailment`. LearnWeave closes the provider on shutdown.

## Testing

Use a scripted client returning fixed JSON, then check through the public
API, for example `lw.experiences.interpret(...)`:

- a valid reply produces a model-assisted result;
- a reply that fails the schema is rejected, and the operation falls back
  or raises `ModelIntegrationError` as documented;
- a retryable failure is retried and a non-retryable one is not;
- no prompt text or key appears in logs or error messages.

Keep a live test behind an opt-in marker so the default suite stays offline.
