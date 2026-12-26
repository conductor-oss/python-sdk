"""Hello World — the smallest Strands agent on Conductor.

One turn, no tools. Use it to check the server and its model provider before trying the
larger examples.

Runs as: translated (the server calls the model).
"""

from strands import Agent

from conductor.ai.agents import AgentRuntime

from example_model import make_model


agent = Agent(
    name="strands_hello_world",
    model=make_model(),
    system_prompt="You are a friendly greeter. Reply with a warm hello and one fun fact.",
)


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "Say hello!",
        ).print_result()
