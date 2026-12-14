# Model providers

LearnWeave reaches a model through the `ModelProvider` extension contract.
Configuring `ModelConfig` connects any endpoint that implements the
chat-completions protocol without code. Implement `ModelProvider` and pass it
as `Components(model_provider=...)` only for an endpoint that speaks another
protocol. Import from `learnweave.integrations`.

Model output is untrusted: whatever a provider returns is validated before
use, and it can never create verified evidence, approve governance decisions
or activate knowledge. See [Model assistance](../concepts/model-assistance.md).

::: learnweave.integrations.ModelProvider

::: learnweave.integrations.ModelRequest

::: learnweave.integrations.ModelResponse
