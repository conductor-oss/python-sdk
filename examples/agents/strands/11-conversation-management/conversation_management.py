"""A Strands conversation manager that summarizes old turns, run as passthrough.

Conductor replaces only the default sliding window with its own context handling. Any
other conversation manager changes what the model sees, so the agent runs in a worker.
"""

import sys
from pathlib import Path

from strands import Agent
from strands.agent.conversation_manager import SummarizingConversationManager

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from example_model import make_model


def build_agent():
    return Agent(
        name="strands_summarizing",
        model=make_model(),
        conversation_manager=SummarizingConversationManager(summary_ratio=0.5, preserve_recent_messages=4),
    )


agent = strands_agent(build_agent, name="strands_summarizing")

if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(agent, "Summarize the trade-offs of event sourcing.").print_result()
