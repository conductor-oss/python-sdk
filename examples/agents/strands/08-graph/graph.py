"""A Strands Graph run as passthrough: a fixed research -> review pipeline."""

import sys
from pathlib import Path

from strands import Agent
from strands.multiagent import GraphBuilder

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from example_model import make_model


def build_graph():
    builder = GraphBuilder()
    builder.add_node(Agent(name="research", model=make_model(), system_prompt="List the key points."), "research")
    builder.add_node(Agent(name="review", model=make_model(), system_prompt="Check the points and summarize."), "review")
    builder.add_edge("research", "review")
    builder.set_max_node_executions(4)
    return builder.build()


agent = strands_agent(build_graph, name="strands_graph")

if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(agent, "What makes a good incident postmortem?").print_result()
