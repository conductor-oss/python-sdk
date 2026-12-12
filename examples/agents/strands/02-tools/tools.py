"""Strands @tool functions as Conductor workers.

Each module-level, sync @tool function with JSON arguments becomes a Conductor worker task;
the server's model loop calls them.
"""

import sys
from pathlib import Path
from typing import Annotated, Literal

from strands import Agent, tool

from conductor.ai.agents import AgentRuntime

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from example_model import make_model

WEATHER = {"tokyo": ("clear", 22), "paris": ("partly cloudy", 18)}


@tool
def get_weather(city: Annotated[str, "City name"]) -> dict:
    """Get the current weather for a city."""
    condition, temp_c = WEATHER.get(city.lower(), ("unknown", 20))
    return {"city": city, "condition": condition, "temp_c": temp_c}


@tool
def convert_temperature(temp_c: float, unit: Literal["fahrenheit", "kelvin"] = "fahrenheit") -> float:
    """Convert a Celsius temperature to Fahrenheit or Kelvin."""
    return round(temp_c * 9 / 5 + 32, 1) if unit == "fahrenheit" else round(temp_c + 273.15, 1)


agent = Agent(
    name="strands_weather",
    model=make_model(),
    system_prompt="Answer weather questions with the tools.",
    tools=[get_weather, convert_temperature],
)

if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(agent, "What's the weather in Tokyo, in Fahrenheit?").print_result()
