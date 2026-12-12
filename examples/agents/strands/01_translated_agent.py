"""Strands agent translated to a server-side Conductor agent.

Demonstrates:
    - A plain strands.Agent (Bedrock model, string system prompt, @tool functions)
    - The server runs the model loop; each tool runs as a Conductor worker

Requirements:
    - pip install 'conductor-python[strands]'
    - Conductor server with AWS Bedrock configured (conductor.ai.bedrock.*)
    - CONDUCTOR_SERVER_URL=http://localhost:8080/api as environment variable
"""

from strands import Agent, tool
from strands.models.bedrock import BedrockModel

from conductor.ai.agents import AgentRuntime


@tool
def get_weather(city: str) -> dict:
    """Get the current weather for a city.

    Args:
        city: Name of the city.
    """
    weather = {"tokyo": ("Clear", 22), "paris": ("Partly Cloudy", 18)}
    condition, temp_c = weather.get(city.lower(), ("Unknown", 20))
    return {"city": city, "condition": condition, "temp_c": temp_c}


agent = Agent(
    name="strands_weather",
    model=BedrockModel(model_id="global.anthropic.claude-sonnet-4-6", temperature=0.2),
    system_prompt="You answer weather questions using the get_weather tool.",
    tools=[get_weather],
)


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        result = runtime.run(agent, "What's the weather in Tokyo and Paris?")
        result.print_result()
