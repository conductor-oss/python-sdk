"""Start a run of the agent that serve.py deployed, by its name."""

from conductor.ai.agents import AgentRuntime

if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run("strands_order_support", "Where is order 1234?").print_result()
