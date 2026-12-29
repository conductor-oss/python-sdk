"""Nested Strategies — a parallel phase inside a sequential pipeline.

Demonstrates:
    - A Graph used as a node of another Graph, like a ParallelAgent inside a SequentialAgent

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
            "You are a market analyst. Analyze the market size, growth rate, "
            "and key players for the given topic. Be concise (3-4 bullet points)."
        ),
    )
    risk_analyst = Agent(
        name="risk_analyst",
        model=make_model(),
        system_prompt=(
            "You are a risk analyst. Identify the top 3 risks: regulatory, "
            "technical, and competitive. Be concise."
        ),
    )
    summarizer = Agent(
        name="summarizer",
        model=make_model(),
        system_prompt=(
            "You are an executive briefing writer. Synthesize the market analysis "
            "and risk assessment into a concise executive summary (1 paragraph)."
        ),
    )

    research = GraphBuilder()
    research.add_node(market_analyst, "market_analyst")
    research.add_node(risk_analyst, "risk_analyst")
    research.set_execution_timeout(600)

    pipeline = GraphBuilder()
    pipeline.add_node(research.build(), "research_phase")
    pipeline.add_node(summarizer, "summary")
    pipeline.add_edge("research_phase", "summary")
    pipeline.set_execution_timeout(600)
    return pipeline.build()


agent = strands_agent(build_graph, name="strands_analysis_pipeline")


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "Launching an AI-powered healthcare diagnostics tool in the US",
        ).print_result()
