"""A Strands Swarm run as passthrough: agents hand work to each other."""

import sys
from pathlib import Path

from strands import Agent
from strands.multiagent import Swarm

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from example_model import make_model


def build_swarm():
    planner = Agent(name="planner", model=make_model(), system_prompt="Outline the answer, then hand off to the writer.")
    writer = Agent(name="writer", model=make_model(), system_prompt="Write the final answer from the outline.")
    return Swarm([planner, writer], entry_point=planner, max_handoffs=4)


agent = strands_agent(build_swarm, name="strands_swarm")

if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(agent, "How should a team roll out feature flags?").print_result()
