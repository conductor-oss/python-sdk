"""Generation Config — a different temperature per agent.

Demonstrates:
    - Setting temperature on the Strands model
    - A low temperature for facts, a high one for fiction

Conductor sends temperature and max tokens to the server along with the model id. Some
reasoning models accept only their default temperature.

Runs as: translated.
"""

from strands import Agent

from conductor.ai.agents import AgentRuntime

from example_model import make_model


factual_agent = Agent(
    name="strands_fact_checker",
    model=make_model(temperature=0.1),
    system_prompt=(
        "You are a precise fact-checker. Provide accurate, well-sourced "
        "answers. Be concise and avoid speculation."
    ),
)

creative_agent = Agent(
    name="strands_storyteller",
    model=make_model(temperature=0.9),
    system_prompt=(
        "You are an imaginative storyteller. Create vivid, engaging "
        "narratives with rich descriptions and unexpected twists."
    ),
)


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        print("=== Factual Agent (temp=0.1) ===")
        runtime.run(factual_agent, "What is the speed of light in a vacuum?").print_result()

        print("\n=== Creative Agent (temp=0.9) ===")
        runtime.run(
            creative_agent,
            "Write a two-sentence story about a cat who discovered a hidden library.",
        ).print_result()
