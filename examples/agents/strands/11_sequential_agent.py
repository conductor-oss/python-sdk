"""Sequential Agent — agents that run in a fixed order.

Demonstrates:
    - A Graph with one path, the Strands equivalent of ADK's SequentialAgent

Each step sees the original task and the output of the step before it.

Runs as: passthrough.
"""

from strands import Agent
from strands.multiagent import GraphBuilder

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

from example_model import make_model


def build_graph():
    researcher = Agent(
        name="researcher",
        model=make_model(),
        system_prompt=(
            "You are a research assistant. Given the user's topic, "
            "provide 3 key facts about it in a numbered list. Be concise."
        ),
    )
    writer = Agent(
        name="writer",
        model=make_model(),
        system_prompt=(
            "You are a skilled writer. Take the research provided "
            "and write a single engaging paragraph summarizing the key points. "
            "Keep it under 100 words."
        ),
    )
    editor = Agent(
        name="editor",
        model=make_model(),
        system_prompt=(
            "You are an editor. Review the paragraph from the writer and improve it. "
            "Fix any issues with clarity, grammar, or flow. Output only the final polished paragraph."
        ),
    )

    builder = GraphBuilder()
    builder.add_node(researcher, "researcher")
    builder.add_node(writer, "writer")
    builder.add_node(editor, "editor")
    builder.add_edge("researcher", "writer")
    builder.add_edge("writer", "editor")
    builder.set_execution_timeout(600)
    return builder.build()


agent = strands_agent(build_graph, name="strands_content_pipeline")


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "The history of the Internet",
        ).print_result()
