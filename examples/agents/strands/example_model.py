"""The model the Strands examples use, picked with STRANDS_MODEL="provider/model_id".

Defaults to Bedrock, the Strands default. A translated agent's model calls go through the
Conductor server, so configure the same provider there; a passthrough agent calls the model
from the worker.

    export STRANDS_MODEL=anthropic/claude-sonnet-4-6
    export STRANDS_MODEL=litellm/openai/gpt-4o-mini
"""

import os

DEFAULT_MODEL = "bedrock/global.anthropic.claude-sonnet-4-6"


def make_model(temperature=None, max_tokens=None):
    provider, _, model_id = os.environ.get("STRANDS_MODEL", DEFAULT_MODEL).partition("/")
    params = {key: value for key, value in (("temperature", temperature), ("max_tokens", max_tokens)) if value is not None}

    if provider == "bedrock":
        from strands.models.bedrock import BedrockModel

        return BedrockModel(model_id=model_id, **params)
    if provider == "anthropic":
        from strands.models.anthropic import AnthropicModel

        return AnthropicModel(model_id=model_id, max_tokens=params.pop("max_tokens", 1024), params=params or None)
    if provider == "openai":
        from strands.models.openai import OpenAIModel

        return OpenAIModel(model_id=model_id, params=params or None)
    if provider == "litellm":
        from strands.models.litellm import LiteLLMModel

        return LiteLLMModel(model_id=model_id, params=params or None)
    if provider == "ollama":
        from strands.models.ollama import OllamaModel

        return OllamaModel(os.environ.get("OLLAMA_HOST", "http://localhost:11434"), model_id=model_id, **params)
    raise ValueError(f"STRANDS_MODEL provider must be bedrock, anthropic, openai, litellm or ollama, not {provider!r}")
