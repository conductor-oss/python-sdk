"""Planner — an agent that plans before another one executes.

ADK's BuiltInPlanner adds a planning phase to one agent. Strands has no planner setting, so
this uses a Graph with a planning node in front of the writer. For the model's own
reasoning, see 30_thinking_config.py.

Runs as: passthrough.
"""

from strands import Agent, tool
from strands.multiagent import GraphBuilder

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

from example_model import make_model


@tool
def search_web(query: str) -> dict:
    """Search the web for information.

    Args:
        query: Search query string.

    Returns:
        Dictionary with search results.
    """
    results = {
        "climate change solutions": {
            "results": [
                "Solar energy costs dropped 89% since 2010",
                "Wind power is now cheapest energy source in many regions",
                "Carbon capture technology advancing rapidly",
            ]
        },
        "renewable energy statistics": {
            "results": [
                "Renewables account for 30% of global electricity (2023)",
                "Solar capacity grew 50% year-over-year",
                "China leads in renewable energy investment",
            ]
        },
    }
    for key, val in results.items():
        if any(word in query.lower() for word in key.split()):
            return {"query": query, **val}
    return {"query": query, "results": ["No specific results found."]}


@tool
def write_section(title: str, content: str) -> dict:
    """Write a section of a report.

    Args:
        title: Section title.
        content: Section body text.

    Returns:
        Dictionary with the formatted section.
    """
    return {"section": f"## {title}\n\n{content}"}


def build_graph():
    planner = Agent(
        name="planner",
        model=make_model(),
        system_prompt=(
            "You plan research reports. For the given topic, list the questions to "
            "research and the sections to write, in order. Do not write the report."
        ),
    )
    research_writer = Agent(
        name="research_writer",
        model=make_model(),
        system_prompt=(
            "You are a research writer. Follow the plan you are given: research each "
            "question with search_web, write each section with write_section, then "
            "output the complete structured report."
        ),
        tools=[search_web, write_section],
    )

    builder = GraphBuilder()
    builder.add_node(planner, "plan")
    builder.add_node(research_writer, "report")
    builder.add_edge("plan", "report")
    builder.set_execution_timeout(600)
    return builder.build()


agent = strands_agent(build_graph, name="strands_research_writer")


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "Write a brief report on the current state of renewable energy "
            "and climate change solutions.",
        ).print_result()
