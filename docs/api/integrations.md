# Integrations

The model provider boundary and the adapters for RetrievalLoom and
AGSkillManager. Implement `ModelProvider` to connect a model endpoint that does
not speak the chat-completions protocol. LearnWeave constructs the two adapters
itself from `Components`; they are documented here so their behaviour is
visible, not because applications need to create them.

## Model providers

::: learnweave.integrations.llm.ChatCompletionsProvider

::: learnweave.integrations.llm.ModelProvider

::: learnweave.integrations.llm.ModelRequest

::: learnweave.integrations.llm.ModelResponse

## RetrievalLoom

::: learnweave.integrations.retrievalloom.RetrievalLoomIndex

## AGSkillManager

::: learnweave.integrations.agskillmanager.AGSkillManagerGateway
