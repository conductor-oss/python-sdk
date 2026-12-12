"""Strands model classes and the Conductor provider each one maps to.

A translated agent's model calls are made by the Conductor server, with its own provider
configuration (credentials, Bedrock region, Ollama host). Only the model id, temperature
and max tokens are taken from the Strands model.

    python model_providers.py anthropic
"""

import json
import sys

from strands import Agent

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.serializer import serialize_agent


def bedrock():  # -> bedrock/<model_id>
    from strands.models.bedrock import BedrockModel

    return BedrockModel(model_id="global.anthropic.claude-sonnet-4-6", temperature=0.2)


def anthropic():  # -> anthropic/<model_id>
    from strands.models.anthropic import AnthropicModel

    return AnthropicModel(model_id="claude-sonnet-4-6", max_tokens=1024, params={"temperature": 0.2})


def openai():  # -> openai/<model_id>
    from strands.models.openai import OpenAIModel

    return OpenAIModel(model_id="gpt-5.4", params={"temperature": 0.2})


def litellm():  # -> litellm/<model_id>
    from strands.models.litellm import LiteLLMModel

    return LiteLLMModel(model_id="openai/gpt-4o-mini", params={"temperature": 0.2})


def ollama():  # -> ollama/<model_id>
    from strands.models.ollama import OllamaModel

    return OllamaModel("http://localhost:11434", model_id="llama3.1", temperature=0.2)


MODELS = {"bedrock": bedrock, "anthropic": anthropic, "openai": openai, "litellm": litellm, "ollama": ollama}


def build(provider: str) -> Agent:
    return Agent(name=f"strands_{provider}_agent", model=MODELS[provider](), system_prompt="Be concise.")


agent = build("bedrock")

if __name__ == "__main__":
    chosen = build(sys.argv[1] if len(sys.argv) > 1 else "bedrock")
    payload, _ = serialize_agent(chosen)
    print("Conductor receives:", json.dumps(payload["agent"]["model"]))
    with AgentRuntime() as runtime:
        runtime.run(chosen, "Name one benefit of durable execution.").print_result()
