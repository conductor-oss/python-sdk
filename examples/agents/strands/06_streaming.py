"""Streaming — events from a run as they happen.

Demonstrates:
    - runtime.stream() with a Strands agent
    - Thinking, tool call, tool result and done events

Runs as: translated.
"""

from strands import Agent, tool

from conductor.ai.agents import AgentRuntime

from example_model import make_model


@tool
def search_documentation(query: str) -> dict:
    """Search the product documentation.

    Args:
        query: Search query string.

    Returns:
        Dictionary with matching documentation sections.
    """
    docs = {
        "installation": {
            "title": "Installation Guide",
            "content": "Run `pip install mypackage`. Requires Python 3.9+.",
        },
        "authentication": {
            "title": "Authentication",
            "content": "Use API keys via the X-API-Key header. Keys are managed in the dashboard.",
        },
        "rate limits": {
            "title": "Rate Limiting",
            "content": "Free tier: 100 req/min. Pro: 1000 req/min. Enterprise: unlimited.",
        },
    }
    for key, value in docs.items():
        if key in query.lower():
            return {"found": True, **value}
    return {"found": False, "message": "No matching documentation found."}


agent = Agent(
    name="strands_docs_assistant",
    model=make_model(),
    system_prompt=(
        "You are a documentation assistant. Use the search tool to find "
        "relevant docs and provide clear, well-formatted answers."
    ),
    tools=[search_documentation],
)


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        for event in runtime.stream(agent, "How do I authenticate with the API?"):
            print(event.type, event.tool_name or event.content or event.output or "")
