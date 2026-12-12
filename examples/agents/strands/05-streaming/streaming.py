"""Stream a Strands agent's progress from Conductor.

runtime.stream() yields events as the execution runs: thinking, tool calls and results, and
done. A passthrough agent reports the same event types from inside its worker.
"""

import sys
from pathlib import Path

from strands import Agent, tool

from conductor.ai.agents import AgentRuntime

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from example_model import make_model


@tool
def lookup(term: str) -> str:
    """Look up a term in the glossary."""
    return f"{term}: a run that survives process crashes and resumes where it stopped."


agent = Agent(
    name="strands_streaming",
    model=make_model(),
    system_prompt="Use the lookup tool before answering.",
    tools=[lookup],
)

if __name__ == "__main__":
    with AgentRuntime() as runtime:
        for event in runtime.stream(agent, "What is durable execution?"):
            print(event.type, event.tool_name or event.content or "")
