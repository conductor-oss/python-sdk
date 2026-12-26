"""Loop Agent — repeating agents to refine an answer.

Demonstrates:
    - A Graph with a cycle, the Strands equivalent of ADK's LoopAgent
    - An edge condition that stops the loop after a number of rounds

The agents keep their conversation between rounds, so the writer can see its earlier drafts.

Runs as: passthrough.
"""

from strands import Agent
from strands.multiagent import GraphBuilder

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

from example_model import make_model


MAX_ITERATIONS = 3


def fewer_than(limit, node_id):
    """An edge condition that holds until ``node_id`` has run ``limit`` times."""

    def condition(state) -> bool:
        return sum(node.node_id == node_id for node in state.execution_order) < limit

    return condition


def build_graph():
    writer = Agent(
        name="draft_writer",
        model=make_model(),
        system_prompt=(
            "You are a writer. Write or revise a short haiku (3 lines: 5-7-5 syllables) "
            "about the given topic. If there is feedback from a previous critique, "
            "incorporate it. Output only the haiku, nothing else."
        ),
    )
    critic = Agent(
        name="critic",
        model=make_model(),
        system_prompt=(
            "You are a poetry critic. Review the haiku from the writer. "
            "Check: (1) Does it follow 5-7-5 syllable structure? "
            "(2) Is the imagery vivid? (3) Is there a seasonal or nature element? "
            "Provide 1-2 sentences of constructive feedback for improvement."
        ),
    )

    builder = GraphBuilder()
    builder.add_node(writer, "writer")
    builder.add_node(critic, "critic")
    builder.add_edge("writer", "critic")
    builder.add_edge("critic", "writer", condition=fewer_than(MAX_ITERATIONS, "critic"))
    builder.set_entry_point("writer")
    builder.set_max_node_executions(2 * MAX_ITERATIONS)
    builder.set_execution_timeout(600)
    return builder.build()


agent = strands_agent(build_graph, name="strands_refinement_loop")


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "Write a haiku about autumn leaves",
        ).print_result()
