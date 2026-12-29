"""Agent Tool — a manager that calls other agents like functions.

Demonstrates:
    - Agent.as_tool(), the Strands equivalent of ADK's AgentTool
    - Specialists with their own tools

The manager stays in control: a specialist's answer comes back as a tool result.

Runs as: passthrough.
"""

from typing import Literal

from strands import Agent, tool

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

from example_model import make_model


@tool
def search_knowledge_base(query: str) -> dict:
    """Search an internal knowledge base for information.

    Args:
        query: The search query.

    Returns:
        Dictionary with search results.
    """
    data = {
        "python": {
            "summary": "Python is a high-level programming language created by Guido van Rossum in 1991.",
            "popularity": "Most popular language on TIOBE index (2024)",
            "key_use_cases": ["web development", "data science", "AI/ML", "automation"],
        },
        "rust": {
            "summary": "Rust is a systems programming language focused on safety and performance.",
            "popularity": "Most admired language on Stack Overflow survey (2024)",
            "key_use_cases": ["systems programming", "WebAssembly", "CLI tools", "embedded"],
        },
    }
    for key, val in data.items():
        if key in query.lower():
            return {"query": query, "found": True, **val}
    return {"query": query, "found": False, "summary": "No results found."}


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


def build_agent():
    researcher = Agent(
        name="researcher",
        description="Looks up information in the knowledge base.",
        model=make_model(),
        system_prompt=(
            "You are a research assistant. Use the knowledge base tool to find "
            "information and provide concise, factual answers."
        ),
        tools=[search_knowledge_base],
        callback_handler=None,
    )
    calculator = Agent(
        name="calculator",
        description="Does math computations.",
        model=make_model(),
        system_prompt="You are a math assistant. Use the calculate tool for calculations.",
        tools=[calculate],
        callback_handler=None,
    )
    return Agent(
        name="strands_manager",
        model=make_model(),
        system_prompt=(
            "You are a manager agent. You have two specialist agents available as tools:\n"
            "- researcher: for looking up information\n"
            "- calculator: for math computations\n\n"
            "Use the appropriate agent tool to answer the user's question. "
            "You can call multiple agent tools if needed."
        ),
        tools=[researcher.as_tool(), calculator.as_tool()],
    )


agent = strands_agent(build_agent, name="strands_manager")


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "Look up information about Python and Rust, then calculate "
            "what percentage of Python's 4 key use cases overlap with Rust's 4 use cases.",
        ).print_result()
