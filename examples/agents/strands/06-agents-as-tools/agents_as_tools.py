"""An orchestrator agent that calls specialist agents as tools, run as passthrough."""

import sys
from pathlib import Path

from strands import Agent

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from example_model import make_model


def build_agent():
    researcher = Agent(
        name="researcher",
        description="Finds facts about a topic.",
        model=make_model(),
        system_prompt="Answer with three short facts.",
        callback_handler=None,
    )
    writer = Agent(
        name="writer",
        description="Turns notes into one polished paragraph.",
        model=make_model(),
        system_prompt="Write one clear paragraph.",
        callback_handler=None,
    )
    return Agent(
        name="strands_orchestrator",
        model=make_model(),
        system_prompt="Use the researcher, then the writer, to answer.",
        tools=[researcher.as_tool(), writer.as_tool()],
    )


agent = strands_agent(build_agent, name="strands_orchestrator")

if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(agent, "Explain why workflows need retries.").print_result()
