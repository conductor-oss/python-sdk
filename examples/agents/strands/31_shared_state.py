"""Shared State — tools that share data within a run.

Demonstrates:
    - ToolContext and agent.state, the Strands equivalent of ADK's ToolContext.state

State belongs to the agent, and each run builds a new agent, so the list starts empty.

Runs as: passthrough (tools that take a ToolContext need the live agent).
"""

from strands import Agent, ToolContext, tool
from strands.tools.executors import SequentialToolExecutor

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

from example_model import make_model


@tool(context=True)
def add_item(item: str, tool_context: ToolContext) -> dict:
    """Add an item to the shared shopping list.

    Args:
        item: The item to add.
    """
    items = tool_context.agent.state.get("shopping_list") or []
    items.append(item)
    tool_context.agent.state.set("shopping_list", items)
    return {"added": item, "total_items": len(items)}


@tool(context=True)
def get_list(tool_context: ToolContext) -> dict:
    """Get the current shopping list from shared state."""
    items = tool_context.agent.state.get("shopping_list") or []
    return {"items": items, "total_items": len(items)}


@tool(context=True)
def clear_list(tool_context: ToolContext) -> dict:
    """Clear the shopping list."""
    tool_context.agent.state.set("shopping_list", [])
    return {"status": "cleared"}


def build_agent():
    return Agent(
        name="strands_shopping_list",
        model=make_model(),
        system_prompt=(
            "You help manage a shopping list. Use add_item to add items, "
            "get_list to view the list, and clear_list to reset it."
        ),
        tools=[add_item, get_list, clear_list],
        # Tool calls from one turn run in parallel by default, which could lose an item.
        tool_executor=SequentialToolExecutor(),
    )


agent = strands_agent(build_agent, name="strands_shopping_list")


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "Add milk, eggs, and bread to my shopping list, then show me the list.",
        ).print_result()
