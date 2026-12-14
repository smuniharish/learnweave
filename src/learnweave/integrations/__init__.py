"""The model provider extension point.

Implement `ModelProvider` to connect a model endpoint that does not speak the
chat-completions protocol. The RetrievalLoom and AGSkillManager adapters in
this package are internal: LearnWeave creates them from `Components`, and they
are imported only when used, so the optional AGSkillManager dependency loads
only when skills are enabled.
"""

from learnweave.integrations.llm import ModelProvider, ModelRequest, ModelResponse

__all__ = ["ModelProvider", "ModelRequest", "ModelResponse"]
