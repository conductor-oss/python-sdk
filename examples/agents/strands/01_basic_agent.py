"""Basic Agent — a Strands agent, and the status of its run.

Demonstrates:
    - Defining an agent with the Strands SDK
    - Running it as a durable Conductor execution

Runs as: translated.
"""

from strands import Agent

from conductor.ai.agents import AgentRuntime

from example_model import make_model


agent = Agent(
    name="strands_greeter",
    model=make_model(),
    system_prompt="You are a friendly assistant. Keep your responses concise and helpful.",
)


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        result = runtime.run(agent, "Say hello and tell me a fun fact about machine learning.")
        print(f"agent completed with status: {result.status}")
        result.print_result()
