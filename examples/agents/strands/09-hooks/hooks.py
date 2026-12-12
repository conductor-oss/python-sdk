"""Strands hooks, run as passthrough: an audit log and a guard that blocks a tool call.

Hooks run user code inside the agent loop, which the server can't reproduce, so an agent
with hooks runs unchanged in a worker.
"""

import sys
from pathlib import Path

from strands import Agent, tool
from strands.hooks import BeforeToolCallEvent, HookProvider, HookRegistry

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from example_model import make_model


@tool
def delete_file(path: str) -> str:
    """Delete a file."""
    return f"deleted {path}"


class SafetyHooks(HookProvider):
    def register_hooks(self, registry: HookRegistry, **kwargs):
        registry.add_callback(BeforeToolCallEvent, self.before_tool)

    def before_tool(self, event: BeforeToolCallEvent):
        print(f"audit: {event.tool_use['name']}({event.tool_use['input']})")
        if event.tool_use["name"] == "delete_file":
            event.cancel_tool = "Deleting files isn't allowed here."


def build_agent():
    return Agent(name="strands_guarded", model=make_model(), tools=[delete_file], hooks=[SafetyHooks()])


agent = strands_agent(build_agent, name="strands_guarded")

if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(agent, "Delete /tmp/report.txt.").print_result()
