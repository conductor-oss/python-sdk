"""125 — Agent harness: human approval before a sub-agent or a copy starts.

``approval`` names the sub-agents and ``harness_delegate``, so every delegation
waits for a person to approve it first: a sub-agent the agent calls, a
sub-agent's own sub-agents, and copies of the agent. Each wait happens in the
execution that wants to delegate, and lists the calls it is about to make.
This example approves every wait and prints what it approved.

The instructions spell out the order, so that one run shows each kind of wait:
    - one sub-agent call on its own (region_analyst)
    - a sub-agent's own sub-agents, several in one turn (city_researcher)
    - copies of the agent, several in one turn (harness_delegate)

Requirements:
    - Conductor server with LLM support
    - CONDUCTOR_SERVER_URL=http://localhost:8080/api as environment variable
    - CONDUCTOR_AGENT_LLM_MODEL=openai/gpt-6-luna as environment variable
    - conductor.file-storage.enabled=true on the server, and its GET /api/files/{workflowId}/search listing
"""

from conductor.ai.agents import Agent, AgentRuntime, EventType, tool
from conductor.ai.agents.harness import DELEGATE, agent_harness, read_run_file
from conductor.ai.agents.tool import agent_tool
from conductor.client.configuration.configuration import Configuration
from conductor.client.orkes_clients import OrkesClients
from settings import settings

# A small fixed table, so the example needs no network access and every run
# sees the same data.
_CITIES = {
    "tokyo": {"region": "Asia", "population_millions": 14.0, "area_km2": 2194},
    "seoul": {"region": "Asia", "population_millions": 9.4, "area_km2": 605},
    "paris": {"region": "Europe", "population_millions": 2.1, "area_km2": 105},
    "berlin": {"region": "Europe", "population_millions": 3.9, "area_km2": 891},
}


@tool
def lookup_city(city: str) -> dict:
    """Look up a city's region, population and area in the example's city table.

    Args:
        city: City name, for example "Tokyo".
    """
    row = _CITIES.get(city.strip().lower())
    if row is None:
        return {"error": f"{city} is not in the table; known cities: {', '.join(sorted(_CITIES))}"}
    return {"city": city, **row, "source": "example city table"}


city_researcher = Agent(
    name="city_researcher",
    model=settings.llm_model,
    instructions="Look up one city with lookup_city and report its population density per km2.",
    tools=[lookup_city],
    metadata={"description": "Researches one city. Send the city name."},
)

region_analyst = Agent(
    name="region_analyst",
    model=settings.llm_model,
    instructions=(
        "You rank the cities of a region by population density. Send each city to "
        "city_researcher, one call per city, all in the same response, then report the ranking."
    ),
    tools=[agent_tool(city_researcher)],
    metadata={"description": "Ranks the cities of one region. Send the region and its cities."},
)

agent = agent_harness(
    name="approved_report",
    model=settings.llm_model,
    instructions=(
        "Rank Tokyo, Seoul, Paris and Berlin by population density. Work in this order. "
        "First, send the Asian cities (Tokyo, Seoul) to region_analyst in one call, on "
        "its own, and wait for the result. Then hand each European city (Paris, Berlin) "
        "to its own copy with harness_delegate, both calls in the same response; a copy "
        "looks its city up with lookup_city and reports the density. Last, write the "
        "overall ranking to report.md."
    ),
    tools=[lookup_city],
    subagents=[region_analyst],
    approval=[region_analyst.name, city_researcher.name, DELEGATE],
    delegate=True,
)


def pending_calls(workflows, execution_id: str):
    """The waiting execution's name and the tool calls its approval task holds."""
    wf = workflows.get_workflow(execution_id, include_tasks=True)
    for task in wf.tasks or []:
        if task.task_type == "HUMAN" and task.status == "IN_PROGRESS":
            calls = (task.input_data or {}).get("tool_calls") or []
            return wf.workflow_name, [c.get("name") for c in calls if isinstance(c, dict)]
    return wf.workflow_name, []


if __name__ == "__main__":
    config = Configuration()
    workflows = OrkesClients(configuration=config).get_workflow_client()
    approved = []
    with AgentRuntime(configuration=config) as runtime:
        handle = runtime.start(agent, "Rank the four cities by population density.")
        print(f"Started: {handle.execution_id}\n")

        for event in handle.stream():
            if event.type == EventType.WAITING:
                # Pass the event: a sub-agent's or a copy's approval waits in its own execution.
                name, calls = pending_calls(workflows, event.execution_id)
                print(f"  [approve] {name} ({event.execution_id[:8]}) wants to call {calls}")
                approved.append((name, calls))
                handle.approve(event=event)
            elif event.type == EventType.DONE:
                print(f"\nDone: {str(event.output)[:300]}")

        print("\nApprovals:")
        for name, calls in approved:
            print(f"  {name}: {calls}")
        try:
            print("--- report.md ---")
            print(read_run_file(handle.execution_id, "/report.md", configuration=config))
        except FileNotFoundError:
            print("(no report.md)")
