"""124 — Agent harness: hand parts of a task to copies of the agent.

The agent has no sub-agents of its own. It hands each region to a copy of
itself with harness_delegate, and each region's copy hands each city to a copy
of its own: three levels, all built from one agent definition. The instructions
ask for this split so that the example always shows it; without them the agent
decides for itself whether a task is worth splitting.

Demonstrates:
    - delegate=True gives the agent harness_delegate: a copy has the agent's tools and a plan of its own
    - Copies make copies of their own, down to max_depth (default 3)
    - Each copy keeps its own plan and context, and writes in its own directory
    - The agent's instructions reach every copy as background

Requirements:
    - Conductor server with LLM support
    - CONDUCTOR_SERVER_URL=http://localhost:8080/api as environment variable
    - CONDUCTOR_AGENT_LLM_MODEL=openai/gpt-6-luna as environment variable
    - conductor.file-storage.enabled=true on the server, and its GET /api/files/{workflowId}/search listing
"""

from conductor.ai.agents import AgentRuntime, EventType, tool
from conductor.ai.agents.harness import TODOS_KEY, agent_harness, list_run_files, read_run_file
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


# The instructions spell out the split on purpose. Each city takes one quick
# lookup with a short result, and the harness prompt tells the agent not to
# delegate work that small: left to itself, it looks up all four cities in one
# turn and never makes a copy. A task heavy enough to split on its own (several
# long pages to read per item) needs network access and gives different output
# on every run, so this example forces the split to show the mechanism.
agent = agent_harness(
    name="density_report",
    model=settings.llm_model,
    instructions=(
        "Compare the population density of cities, region by region. Split the work "
        "with harness_delegate: hand each region to its own copy, and a region's copy "
        "hands each of its cities to its own copy. A city's copy looks the city up and "
        "writes the density (people per km2, computed from the table) to notes.md. A "
        "region's copy reads its cities' notes and writes the region's ranking to "
        "summary.md. The top-level agent reads the region summaries and writes "
        "report.md, which names the densest city overall."
    ),
    tools=[lookup_city],
    delegate=True,
)


def print_tree(workflows, execution_id: str, indent: int = 0) -> int:
    """Print each execution with its plan and its largest prompt; return its levels."""
    wf = workflows.get_workflow(execution_id, include_tasks=True)
    state = (wf.variables or {}).get("_agent_state") or {}
    todos = (state.get(TODOS_KEY) or {}).get("items") or []
    prompts = [
        (t.output_data or {}).get("promptTokens") or 0
        for t in wf.tasks or []
        if t.task_type == "LLM_CHAT_COMPLETE"
    ]
    pad = "    " * indent
    print(f"  {pad}{wf.workflow_name}  {execution_id[:8]}  {wf.status}  "
          f"largest prompt {max(prompts, default=0)} tokens")
    for item in todos:
        print(f"  {pad}  - [{item.get('status')}] {item.get('content', '')[:70]}")
    depth = 1
    for task in wf.tasks or []:
        if task.task_type == "SUB_WORKFLOW" and task.sub_workflow_id:
            depth = max(depth, 1 + print_tree(workflows, task.sub_workflow_id, indent + 1))
    return depth


if __name__ == "__main__":
    config = Configuration()
    with AgentRuntime(configuration=config) as runtime:
        handle = runtime.start(agent, "Compare Tokyo, Seoul, Paris and Berlin.")
        print(f"Started: {handle.execution_id}\n")

        for event in handle.stream():
            if event.type == EventType.TOOL_CALL:
                print(f"  [tool_call] {event.tool_name}({str(event.args)[:100]})")
            elif event.type == EventType.DONE:
                print(f"\nDone: {str(event.output)[:300]}")

        print("\nExecutions, with each one's plan and largest prompt:")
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
