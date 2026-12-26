"""Function Tools — Python functions the model can call.

Demonstrates:
    - Defining tools with the Strands @tool decorator
    - Several tools with typed parameters and docstrings
    - Each tool running as its own Conductor worker task

Runs as: translated.
"""

from strands import Agent, tool

from conductor.ai.agents import AgentRuntime

from example_model import make_model


@tool
def get_weather(city: str) -> dict:
    """Get the current weather for a city.

    Args:
        city: Name of the city to get weather for.

    Returns:
        Dictionary with weather information.
    """
    weather_data = {
        "tokyo": {"temp_c": 22, "condition": "Clear", "humidity": 65},
        "paris": {"temp_c": 18, "condition": "Partly Cloudy", "humidity": 72},
        "sydney": {"temp_c": 25, "condition": "Sunny", "humidity": 58},
        "mumbai": {"temp_c": 32, "condition": "Humid", "humidity": 85},
    }
    data = weather_data.get(city.lower(), {"temp_c": 20, "condition": "Unknown", "humidity": 50})
    return {"city": city, **data}


@tool
def convert_temperature(temp_celsius: float, to_unit: str = "fahrenheit") -> dict:
    """Convert temperature between Celsius and Fahrenheit.

    Args:
        temp_celsius: Temperature in Celsius.
        to_unit: Target unit — "fahrenheit" or "kelvin".

    Returns:
        Dictionary with converted temperature.
    """
    if to_unit.lower() == "fahrenheit":
        converted = temp_celsius * 9 / 5 + 32
        return {"celsius": temp_celsius, "fahrenheit": round(converted, 1)}
    elif to_unit.lower() == "kelvin":
        converted = temp_celsius + 273.15
        return {"celsius": temp_celsius, "kelvin": round(converted, 1)}
    return {"error": f"Unknown unit: {to_unit}"}


@tool
def get_time_zone(city: str) -> dict:
    """Get the timezone for a city.

    Args:
        city: Name of the city.

    Returns:
        Dictionary with timezone information.
    """
    timezones = {
        "tokyo": {"timezone": "JST", "utc_offset": "+9:00"},
        "paris": {"timezone": "CET", "utc_offset": "+1:00"},
        "sydney": {"timezone": "AEST", "utc_offset": "+10:00"},
        "mumbai": {"timezone": "IST", "utc_offset": "+5:30"},
    }
    return timezones.get(city.lower(), {"timezone": "Unknown", "utc_offset": "Unknown"})


agent = Agent(
    name="strands_travel_assistant",
    model=make_model(),
    system_prompt=(
        "You are a travel assistant. Help users with weather information, "
        "temperature conversions, and timezone lookups. Be concise and accurate."
    ),
    tools=[get_weather, convert_temperature, get_time_zone],
)


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "What's the weather in Tokyo right now? Convert the temperature to "
            "Fahrenheit and tell me what timezone they're in.",
        ).print_result()
