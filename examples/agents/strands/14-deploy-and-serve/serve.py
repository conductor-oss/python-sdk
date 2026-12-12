"""Deploy a Strands agent and serve its tool workers until stopped.

Run this in one terminal, then start runs by name from anywhere with run_by_name.py.
"""

import sys
from pathlib import Path

from strands import Agent, tool

from conductor.ai.agents import AgentRuntime

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from example_model import make_model


@tool
def check_order(order_id: str) -> dict:
    """Look up an order's status."""
    return {"order_id": order_id, "status": "shipped"}


agent = Agent(
    name="strands_order_support",
    model=make_model(),
    system_prompt="Answer order questions with check_order.",
    tools=[check_order],
)

if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.serve(agent)
