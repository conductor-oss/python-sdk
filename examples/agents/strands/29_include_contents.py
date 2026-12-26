"""Include Contents — what a sub-agent remembers between calls.

Demonstrates:
    - as_tool(), which starts the sub-agent fresh on every call, like ADK's
      include_contents="none"
    - as_tool(preserve_context=True), which keeps the sub-agent's own conversation

Unlike an ADK sub-agent, a Strands agent used as a tool never sees the coordinator's
conversation. It gets only the input the coordinator writes for it.

Runs as: passthrough.
"""

from strands import Agent

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

from example_model import make_model


def build_agent():
    independent_summarizer = Agent(
        name="independent_summarizer",
        description="Summarizes text. Remembers nothing between calls.",
        model=make_model(),
        system_prompt="You are a summarizer. Summarize any text given to you concisely.",
        callback_handler=None,
    )
    context_aware_helper = Agent(
        name="context_aware_helper",
        description="Answers general questions. Remembers its earlier answers.",
        model=make_model(),
        system_prompt="You are a helpful assistant that builds on prior conversation context.",
        callback_handler=None,
    )
    return Agent(
        name="strands_context_coordinator",
        model=make_model(),
        system_prompt=(
            "You coordinate tasks. Route summarization to independent_summarizer "
            "and general questions to context_aware_helper."
        ),
        tools=[
            independent_summarizer.as_tool(),
            context_aware_helper.as_tool(preserve_context=True),
        ],
    )


agent = strands_agent(build_agent, name="strands_context_coordinator")


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "Please summarize this: 'The quick brown fox jumps over the lazy dog. "
            "This sentence contains every letter of the alphabet and is commonly "
            "used for typography testing.'",
        ).print_result()
