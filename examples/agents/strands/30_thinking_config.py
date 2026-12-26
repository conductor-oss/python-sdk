"""Thinking Config — letting a model reason before it answers.

Demonstrates:
    - Reasoning settings, passed through the Strands model's request parameters

The settings differ by provider. Claude, on Bedrock (the default) or the Anthropic API, uses
adaptive thinking. OpenAI uses a reasoning effort, through the Responses API because its Chat
Completions API can turn reasoning off when an agent has tools. The model must support reasoning.

Runs as: passthrough (Conductor translates only temperature and max tokens).
"""

import os
from typing import Literal

from strands import Agent, tool

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

from example_model import DEFAULT_MODEL


@tool
def calculate(operation: Literal["add", "subtract", "multiply", "divide"], a: float, b: float) -> dict:
    """Apply one arithmetic operation to two numbers.

    Args:
        operation: The operation to apply.
        a: The first number.
        b: The second number.

    Returns:
        Dictionary with the result.
    """
    if operation == "divide" and b == 0:
        return {"error": "Can't divide by zero"}
    results = {"add": a + b, "subtract": a - b, "multiply": a * b, "divide": a / b if b else None}
    return {"operation": operation, "a": a, "b": b, "result": results[operation]}


def make_thinking_model():
    provider, _, model_id = os.environ.get("STRANDS_MODEL", DEFAULT_MODEL).partition("/")
    thinking = {"thinking": {"type": "adaptive"}}

    if provider == "bedrock":
        from strands.models.bedrock import BedrockModel

        return BedrockModel(model_id=model_id, max_tokens=8192, additional_request_fields=thinking)
    if provider == "anthropic":
        from strands.models.anthropic import AnthropicModel

        return AnthropicModel(model_id=model_id, max_tokens=8192, params=thinking)
    if provider == "openai":
        from strands.models.openai_responses import OpenAIResponsesModel

        return OpenAIResponsesModel(model_id=model_id, params={"reasoning": {"effort": "medium"}})
    raise ValueError(f"This example needs a bedrock, anthropic or openai model, not {provider!r}")


def build_agent():
    return Agent(
        name="strands_deep_thinker",
        model=make_thinking_model(),
        system_prompt=(
            "You are an analytical assistant. Think carefully through complex "
            "problems step by step. Use the calculate tool for math."
        ),
        tools=[calculate],
    )


agent = strands_agent(build_agent, name="strands_deep_thinker")


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "If a train travels 120 km in 2 hours, then speeds up by 50% for "
            "the next 3 hours, what is the total distance traveled?",
        ).print_result()
