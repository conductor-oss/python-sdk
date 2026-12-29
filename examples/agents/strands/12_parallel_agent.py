"""Parallel Agent — agents that run at the same time.

Demonstrates:
    - A Graph with no edges, the Strands equivalent of ADK's ParallelAgent

Nodes without incoming edges all start together. The run's output lists every node's answer.

Runs as: passthrough.
"""

from strands import Agent
from strands.multiagent import GraphBuilder

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

from example_model import make_model


def build_graph():
    market_analyst = Agent(
        name="market_analyst",
        model=make_model(),
        system_prompt=(
            "You are a market analyst. Given the company or product topic, "
            "provide a brief 2-3 sentence market analysis. Focus on trends and competition."
        ),
    )
    tech_analyst = Agent(
        name="tech_analyst",
        model=make_model(),
        system_prompt=(
            "You are a technology analyst. Given the company or product topic, "
            "provide a brief 2-3 sentence technical evaluation. Focus on innovation and capabilities."
        ),
    )
    risk_analyst = Agent(
        name="risk_analyst",
        model=make_model(),
        system_prompt=(
            "You are a risk analyst. Given the company or product topic, "
            "provide a brief 2-3 sentence risk assessment. Focus on potential challenges."
        ),
    )

    builder = GraphBuilder()
    builder.add_node(market_analyst, "market_analyst")
    builder.add_node(tech_analyst, "tech_analyst")
    builder.add_node(risk_analyst, "risk_analyst")
    builder.set_execution_timeout(600)
    return builder.build()


agent = strands_agent(build_graph, name="strands_parallel_analysis")


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "Analyze Tesla's electric vehicle business",
        ).print_result()
