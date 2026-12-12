"""A Strands plugin that adds a tool and a hook, run as passthrough."""

import sys
from pathlib import Path

from strands import Agent, tool
from strands.hooks import AfterToolCallEvent
from strands.plugins import Plugin, hook

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from example_model import make_model


class CounterPlugin(Plugin):
    """Counts tool calls and offers a tool that reports the count."""

    name = "counter"

    def __init__(self):
        super().__init__()
        self.calls = 0

    @hook
    def count(self, event: AfterToolCallEvent) -> None:
        self.calls += 1

    @tool
    def tool_call_count(self) -> int:
        """Return how many tools this agent has called."""
        return self.calls


def build_agent():
    return Agent(name="strands_counter", model=make_model(), plugins=[CounterPlugin()])


agent = strands_agent(build_agent, name="strands_counter")

if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(agent, "How many tools have you called so far?").print_result()
