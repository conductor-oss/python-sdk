"""120 — Agent harness: plan, delegate to a sub-agent, pause for approval, write a report.

A travel assistant that plans with harness_write_todos, hands weather lookups to a
weather-analyst sub-agent, asks for approval before writing a file, and writes
its recommendation to report.md in the run's workspace. The workspace is stored
through Conductor's file API, so it works across machines.

Demonstrates:
    - agent_harness(): one call gives an Agent with planning, file tools and sub-agents
    - The plan lives in _agent_state, outside the conversation
    - A sub-agent with its own context and its own directory in the run's workspace
    - Human approval before harness_write_file, for the sub-agent too

Requirements:
    - Conductor server with LLM support
    - CONDUCTOR_SERVER_URL=http://localhost:8080/api as environment variable
    - CONDUCTOR_AGENT_LLM_MODEL=openai/gpt-6-luna as environment variable
    - conductor.file-storage.enabled=true on the server, and its GET /api/files/{workflowId}/search listing
    - Network access to open-meteo.com for the weather tool
"""

import json
import urllib.parse
import urllib.request

from conductor.ai.agents import Agent, AgentRuntime, EventType, tool
from conductor.ai.agents.harness import WRITE_FILE, agent_harness, list_run_files, read_run_file
from conductor.client.configuration.configuration import Configuration
from settings import settings

_WMO = {
    0: "clear",
    1: "mainly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "fog",
    51: "light drizzle",
    53: "drizzle",
    55: "heavy drizzle",
    61: "light rain",
    63: "rain",
    65: "heavy rain",
    71: "light snow",
    73: "snow",
    75: "heavy snow",
    80: "light showers",
    81: "showers",
    82: "violent showers",
    95: "thunderstorm",
}


def _get_json(url: str, params: dict) -> dict:
    with urllib.request.urlopen(f"{url}?{urllib.parse.urlencode(params)}", timeout=15) as resp:
        return json.load(resp)


@tool
def get_weather(city: str) -> str:
    """Get the current weather and a 7-day daily forecast for a city.

    Args:
        city: City name in any language, for example "Beijing" or "上海".
    """
    geo = _get_json(
        "https://geocoding-api.open-meteo.com/v1/search",
        {"name": city, "count": 1, "language": "en"},
    )
    if not geo.get("results"):
        return f"City not found: {city}"
    place = geo["results"][0]
    fc = _get_json(
        "https://api.open-meteo.com/v1/forecast",
        {
            "latitude": place["latitude"],
            "longitude": place["longitude"],
            "current": "temperature_2m,weather_code,wind_speed_10m",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            "timezone": "auto",
            "forecast_days": 7,
        },
    )
    cur, daily = fc["current"], fc["daily"]
    lines = [
        f"{place['name']} ({place.get('admin1', '')}, {place.get('country', '')})",
        f"Now ({cur['time']}): {_WMO.get(cur['weather_code'], cur['weather_code'])}, "
        f"{cur['temperature_2m']}°C, wind {cur['wind_speed_10m']} km/h",
        "Next 7 days:",
    ]
    for i, day in enumerate(daily["time"]):
        lines.append(
            f"  {day}: {_WMO.get(daily['weather_code'][i], daily['weather_code'][i])}, "
            f"{daily['temperature_2m_min'][i]}~{daily['temperature_2m_max'][i]}°C, "
            f"precipitation {daily['precipitation_probability_max'][i]}%"
        )
    return "\n".join(lines)


# The sub-agent has its own context. It gets the file tools from agent_harness so
# it can write its full comparison to the shared workspace.
weather_analyst = Agent(
    name="weather_analyst",
    model=settings.llm_model,
    instructions="You are a weather analyst. Write the forecasts you look up to files.",
    tools=[get_weather],
    metadata={"description": "Looks up and compares the weather in several cities."},
)

agent = agent_harness(
    name="travel_planner",
    model=settings.llm_model,
    instructions="You are a travel assistant. Write your recommendation to report.md.",
    subagents=[weather_analyst],
    approval=[WRITE_FILE],
)


if __name__ == "__main__":
    # One server config for the run and for reading its files afterwards.
    config = Configuration()
    with AgentRuntime(configuration=config) as runtime:
        handle = runtime.start(
            agent,
            "I want to visit Beijing or Shanghai this weekend. Compare the weather and recommend one.",
        )
        print(f"Started: {handle.execution_id}\n")

        for event in handle.stream():
            if event.type == EventType.TOOL_CALL:
                print(f"  [tool_call] {event.tool_name}({str(event.args)[:120]})")
            elif event.type == EventType.TOOL_RESULT:
                print(f"  [tool_result] {event.tool_name} -> {str(event.result)[:120]}")
            elif event.type == EventType.WAITING:
                # Pass the event: a sub-agent's approval waits in its own execution.
                print(f"  [waiting] approving {WRITE_FILE} in {event.execution_id[:8]}")
                handle.approve(event=event)
            elif event.type == EventType.DONE:
                print(f"\nDone: {event.output}")

        print("\nWorkspace files:")
        for path, entry in list_run_files(handle.execution_id, configuration=config).items():
            print(f"  /{path}  {entry.size} bytes  written by {entry.owner[:8]}")
        try:
            print("--- report.md ---")
            print(read_run_file(handle.execution_id, "/report.md", configuration=config))
        except FileNotFoundError:
            print("(no report.md)")
