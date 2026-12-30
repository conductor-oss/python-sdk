"""123 — Agent harness: a sub-agent with sub-agents of its own.

A report writer delegates a city comparison to a city_comparer sub-agent. The
comparer has its own sub-agent, city_researcher, and sends it one city at a
time. Each level runs as a sub-workflow of the level above it, gets the file
tools from agent_harness, and writes in its own directory of the run's
workspace.

Demonstrates:
    - A sub-agent gets sub-agents by listing agent_tool(other_agent) in its tools
    - agent_harness wires every level: file tools, sub-agent rules, approval
    - max_depth limits how many levels may nest below the agent (default 3)
    - The execution tree: the agent, its sub-agent and its sub-agent's sub-agents

Requirements:
    - Conductor server with LLM support
    - CONDUCTOR_SERVER_URL=http://localhost:8080/api as environment variable
    - CONDUCTOR_AGENT_LLM_MODEL=openai/gpt-6-luna as environment variable
    - conductor.file-storage.enabled=true on the server, and its GET /api/files/{workflowId}/search listing
"""

from conductor.ai.agents import Agent, AgentRuntime, EventType, tool
from conductor.ai.agents.harness import agent_harness, list_run_files, read_run_file
from conductor.ai.agents.tool import agent_tool
from conductor.client.configuration.configuration import Configuration
from conductor.client.orkes_clients import OrkesClients
from settings import settings

# A small fixed table, so the example needs no network access and every run
# sees the same data.
_CITIES = {
    "tokyo": {"country": "Japan", "population_millions": 14.0, "area_km2": 2194},
    "paris": {"country": "France", "population_millions": 2.1, "area_km2": 105},
    "nairobi": {"country": "Kenya", "population_millions": 4.4, "area_km2": 696},
}


@tool
def lookup_city(city: str) -> dict:
    """Look up a city's country, population and area in the example's city table.

    Args:
        city: City name, for example "Tokyo".
    """
    row = _CITIES.get(city.strip().lower())
    if row is None:
        return {"error": f"{city} is not in the table; known cities: {', '.join(sorted(_CITIES))}"}
    return {"city": city, **row, "source": "example city table"}


# Level 2: looks up one city.
city_researcher = Agent(
    name="city_researcher",
    model=settings.llm_model,
    instructions=(
        "You research one city. Look it up with lookup_city, then write its facts "
        "and the population density (people per km2, computed from the table) to notes.md."
    ),
    tools=[lookup_city],
    metadata={"description": "Researches one city. Send the city name."},
)

# Level 1: compares cities by sending each one to a city_researcher.
city_comparer = Agent(
    name="city_comparer",
    model=settings.llm_model,
    instructions=(
        "You compare cities. Send each city to city_researcher, one call per city, "
        "all in the same response. Then read their notes and write a comparison table "
        "to comparison.md."
    ),
    tools=[agent_tool(city_researcher)],
    metadata={"description": "Compares several cities. Send the list of cities."},
)

agent = agent_harness(
    name="report_writer",
    model=settings.llm_model,
    instructions=(
        "Delegate the city comparison to city_comparer, then write a short report to "
        "report.md that names the most densely populated city."
    ),
    subagents=[city_comparer],
)


def print_tree(workflows, execution_id: str, indent: int = 0) -> int:
    """Print an execution and its sub-workflows; return how many levels it has."""
    wf = workflows.get_workflow(execution_id, include_tasks=True)
    print(f"  {'    ' * indent}{wf.workflow_name}  {execution_id[:8]}  {wf.status}")
    depth = 1
    for task in wf.tasks or []:
        if task.task_type == "SUB_WORKFLOW" and task.sub_workflow_id:
            depth = max(depth, 1 + print_tree(workflows, task.sub_workflow_id, indent + 1))
    return depth


if __name__ == "__main__":
    config = Configuration()
    with AgentRuntime(configuration=config) as runtime:
        handle = runtime.start(agent, "Compare Tokyo, Paris and Nairobi.")
        print(f"Started: {handle.execution_id}\n")

        for event in handle.stream():
            if event.type == EventType.TOOL_CALL:
                print(f"  [tool_call] {event.tool_name}({str(event.args)[:100]})")
            elif event.type == EventType.DONE:
                print(f"\nDone: {str(event.output)[:300]}")

        print("\nExecution tree:")
        levels = print_tree(OrkesClients(configuration=config).get_workflow_client(), handle.execution_id)
        print(f"  {levels} levels")

        print("\nWorkspace files:")
        for path, entry in list_run_files(handle.execution_id, configuration=config).items():
            print(f"  /{path}  {entry.size} bytes  written by {entry.owner[:8]}")
        try:
            print("--- report.md ---")
            print(read_run_file(handle.execution_id, "/report.md", configuration=config))
        except FileNotFoundError:
            print("(no report.md)")
