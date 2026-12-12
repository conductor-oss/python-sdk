"""Your first Strands agent on Conductor.

A named agent with a system prompt and nothing else attached is translated: the Conductor
server runs its model loop as a durable execution.
"""

import sys
from pathlib import Path

from strands import Agent

from conductor.ai.agents import AgentRuntime

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from example_model import make_model

agent = Agent(
    name="strands_first_agent",
    model=make_model(),
    system_prompt="You are a concise assistant. Answer in two sentences or fewer.",
)

if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(agent, "What does durable execution mean?").print_result()
