# Connect a model endpoint

Model assistance is optional. Without a model, every operation uses its
deterministic implementation. See [Model assistance](../concepts/model-assistance.md)
for what a model may and may not do.

## Configure the endpoint

The built-in provider calls an endpoint that implements the chat-completions
protocol, `POST {base_url}/chat/completions`, with a bearer token.

```python
from learnweave import LearnWeave, LearnWeaveConfig
from learnweave.config import ModelConfig

config = LearnWeaveConfig(
    model=ModelConfig(
        base_url="https://models.example.com/v1",
        model="your-model-id",
        api_key="...",  # stored as a SecretStr and never logged
        timeout=60,
        max_output_tokens=1200,
        max_input_chars=12000,
    )
)
```

Or read it from the environment:

| Variable | Field |
| --- | --- |
| `LEARNWEAVE_LLM_BASE_URL` | `base_url` |
| `LEARNWEAVE_LLM_MODEL` | `model` |
| `LEARNWEAVE_LLM_API_KEY` | `api_key` (optional) |

```python
config = LearnWeaveConfig(model=ModelConfig.from_env())
```

`ModelConfig.from_env()` returns `None` when the base URL or model is missing,
which leaves model assistance off. Keep keys in your secret store or
environment. Never commit them or put them in a `.env` file that is tracked.

The API key goes out as a bearer token with every request, so use an `https`
base URL for any endpoint that is not on the same machine. Plain `http` is fine
for a local gateway such as `http://localhost:4000/v1`.

## Use it

```python
from learnweave.core import Provenance, SourceKind
from learnweave.experiences import InterpretExperienceRequest

interpretation = await lw.experiences.interpret(
    InterpretExperienceRequest(
        scope=scope,
        text="Checkout failed with 503 for ten minutes; we raised the pool size and it recovered.",
        occurred_at=now,
        provenance=Provenance(source_id="ticket-4411", source_kind=SourceKind.HUMAN),
    )
)
if interpretation.model_assisted:
    ...  # review interpretation.draft, then ingest it
```

Other model-assisted operations are `patterns.explain`,
`governance.review_summary`, and the `model_wording` flags of
`learning.synthesize` and `learning.run`.

## Other providers

To use a provider with a different protocol, or an SDK, implement
`learnweave.integrations.ModelProvider`:

```python
from learnweave.integrations import ModelProvider, ModelRequest, ModelResponse


class MyProvider(ModelProvider):
    async def complete(self, request: ModelRequest) -> ModelResponse:
        data = await my_client.generate_json(
            system=request.system,
            user=request.user,
            schema=request.json_schema,
        )
        return ModelResponse(model="my-model", data=data)
```

Pass it with `Components(model_provider=MyProvider())`; `config.model` must still
be set, because its limits apply. Raise `ModelIntegrationError` with a safe
message and an explicit `retryable=True` only for known transient failures.
Use `retryable=False` for invalid input, bad configuration, or unusable
output. Unclassified exceptions produce a deterministic fallback without a
retry. LearnWeave validates `data` against the task's schema either way; it
does not retry a response that fails validation.

## Timeouts and retries

LearnWeave bounds each running attempt with `limits.operation_timeout`.
The built-in provider also applies `model.timeout` to the HTTP transport.
For model completion and claim entailment, `limits.retry.max_attempts`
includes the first attempt; a LearnWeave deadline or an explicitly
classified transient failure can trigger backoff. Cancellation is not
retried. Implement providers as inference-only operations: if a response is
lost, LearnWeave may repeat the request, which can incur another model charge.

The chat-completions provider classifies HTTP 408, 409, 425, 429, 500, 502,
503, and 504, plus HTTPX timeouts, connection/read/write/close errors, and
remote protocol errors as transient. It can make one compatibility request
without JSON mode after an HTTP 400 on a JSON-mode request. That is separate
from transient retries. Endpoint error bodies and raw transport messages
aren't included in LearnWeave diagnostics.

RetrievalLoom search, ingestion, deletion and purges can retry classified
transient failures. Each ingestion call sends one appearance id with its
documents and reuses it on retries, so RetrievalLoom reports documents an
earlier attempt already committed as replayed instead of writing them twice.
LearnWeave does not repeat engine lifecycle calls. Index reconciliation can
retry failed synchronization later.

## Live tests

The test suite has a separate `live_llm` marker. Those tests run only when the
environment variables above are set, and they are excluded from the default CI
run:

```bash
uv run pytest -m live_llm
```
