"""The model provider extension point.

Implement `ModelProvider` to connect a model endpoint that does not speak the
chat-completions protocol. The RetrievalLoom adapter in this package is
internal: LearnWeave creates it from `Components`.
"""

from learnweave.integrations.llm import ModelProvider, ModelRequest, ModelResponse

__all__ = ["ModelProvider", "ModelRequest", "ModelResponse"]
