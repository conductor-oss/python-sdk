"""Structured output with a Pydantic model, run as passthrough.

The run's output is the validated object as JSON.
"""

import sys
from pathlib import Path

from pydantic import BaseModel
from strands import Agent

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from example_model import make_model


class Contact(BaseModel):
    name: str
    email: str
    company: str


def build_agent():
    return Agent(name="strands_contact_extractor", model=make_model(), structured_output_model=Contact)


agent = strands_agent(build_agent, name="strands_contact_extractor")

if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(agent, "Ana Silva from Initech, ana@initech.example").print_result()
