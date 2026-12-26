"""Transfer Control — limiting which agents can hand off to which.

Demonstrates:
    - The Strands equivalent of ADK's disallow_transfer_to_parent and
      disallow_transfer_to_peers
    - A hook that blocks a handoff; the model sees the reason and picks another agent

Every agent in a Strands Swarm can hand off to every other. The hook is attached only to the
agents that need a limit. OneHandoff ends each agent's turn once it has handed off.

Runs as: passthrough.
"""

from strands import Agent
from strands.hooks import AfterToolCallEvent, BeforeToolCallEvent, HookProvider, HookRegistry
from strands.multiagent import Swarm

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

from example_model import make_model
from example_swarm import OneHandoff


class BlockHandoffs(HookProvider):
    """Stops an agent from handing off to the named agents, or, with once=True, more than once."""

    def __init__(self, *blocked, once=False):
        self.blocked = blocked
        self.once = once
        self.handed_off = False

    def register_hooks(self, registry: HookRegistry, **kwargs):
        registry.add_callback(BeforeToolCallEvent, self.before_tool)
        registry.add_callback(AfterToolCallEvent, self.after_tool)

    def before_tool(self, event: BeforeToolCallEvent):
        if event.tool_use["name"] != "handoff_to_agent":
            return
        target = event.tool_use["input"].get("agent_name")
        if target in self.blocked:
            event.cancel_tool = f"You can't hand off to {target}."
        elif self.once and self.handed_off:
            event.cancel_tool = "The specialists have finished. Write the final answer now."

    def after_tool(self, event: AfterToolCallEvent):
        if event.tool_use["name"] == "handoff_to_agent" and event.result["status"] == "success":
            self.handed_off = True


def build_swarm():
    coordinator = Agent(
        name="research_coordinator",
        model=make_model(),
        system_prompt=(
            "You are a research coordinator managing a team of specialists:\n"
            "- data_collector: gathers raw data (cannot return to you directly)\n"
            "- analyst: analyzes data (can transfer freely)\n"
            "- summarizer: creates executive summaries (cannot transfer to peers)\n\n"
            "Hand off to data_collector to start; the specialists pass the work along "
            "themselves. When the summary comes back, present it as the final answer "
            "without handing off again."
        ),
        hooks=[BlockHandoffs("analyst", "summarizer", once=True), OneHandoff()],
    )
    data_collector = Agent(
        name="data_collector",
        model=make_model(),
        system_prompt=(
            "You are a data collection specialist. Gather relevant data points "
            "about the topic from your general knowledge, with approximate figures and "
            "years, and include them in your handoff to the analyst. "
            "You should NOT return to the coordinator directly."
        ),
        hooks=[BlockHandoffs("research_coordinator"), OneHandoff()],
    )
    analyst = Agent(
        name="analyst",
        model=make_model(),
        system_prompt=(
            "You are a data analyst. Take the data collected and provide "
            "a concise analysis with insights, then include it in your handoff to the summarizer."
        ),
        hooks=[OneHandoff()],
    )
    summarizer = Agent(
        name="summarizer",
        model=make_model(),
        system_prompt=(
            "You are a summarizer. Take the analysis and create a brief "
            "executive summary, then include it in your handoff to research_coordinator. "
            "Do NOT hand off to other specialists."
        ),
        hooks=[BlockHandoffs("data_collector", "analyst"), OneHandoff()],
    )
    return Swarm([coordinator, data_collector, analyst, summarizer], entry_point=coordinator, max_handoffs=8)


agent = strands_agent(build_swarm, name="strands_research_coordinator")


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "Research the current state of renewable energy adoption worldwide.",
        ).print_result()
