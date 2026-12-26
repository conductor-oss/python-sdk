"""Structured Output — a response that matches a Pydantic model.

Demonstrates:
    - structured_output_model, the Strands equivalent of ADK's output_schema
    - A nested schema (a recipe with ingredients and steps)

The run's output is the validated object as JSON.

Runs as: passthrough (Conductor doesn't translate Strands structured output yet).
"""

from typing import List

from pydantic import BaseModel
from strands import Agent

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

from example_model import make_model


class Ingredient(BaseModel):
    name: str
    quantity: str
    unit: str


class RecipeStep(BaseModel):
    step_number: int
    instruction: str
    duration_minutes: int


class Recipe(BaseModel):
    name: str
    servings: int
    prep_time_minutes: int
    cook_time_minutes: int
    ingredients: List[Ingredient]
    steps: List[RecipeStep]
    difficulty: str


def build_agent():
    return Agent(
        name="strands_recipe_generator",
        model=make_model(temperature=0.3),
        system_prompt=(
            "You are a professional chef assistant. When asked for a recipe, "
            "provide a complete, well-structured recipe with precise measurements, "
            "clear step-by-step instructions, and accurate timing."
        ),
        structured_output_model=Recipe,
    )


agent = strands_agent(build_agent, name="strands_recipe_generator")


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "Give me a recipe for classic Italian carbonara pasta.",
        ).print_result()
