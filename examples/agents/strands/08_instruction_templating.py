"""Instruction Templating — filling values into the system prompt.

Demonstrates:
    - A prompt template filled from application state
    - Tools that adapt to the user's level

ADK fills {variable} placeholders from session state. Strands has no prompt templating, so
fill the template in Python before creating the agent.

Runs as: translated.
"""

from strands import Agent, tool

from conductor.ai.agents import AgentRuntime

from example_model import make_model


@tool
def get_user_preferences(user_id: str) -> dict:
    """Look up user preferences.

    Args:
        user_id: The user's ID.

    Returns:
        Dictionary with user preferences.
    """
    users = {
        "user_001": {
            "name": "Alice",
            "language": "English",
            "expertise": "beginner",
            "preferred_format": "bullet points",
        },
        "user_002": {
            "name": "Bob",
            "language": "English",
            "expertise": "advanced",
            "preferred_format": "detailed paragraphs",
        },
    }
    return users.get(user_id, {"name": "Guest", "expertise": "intermediate", "preferred_format": "concise"})


@tool
def search_tutorials(topic: str, level: str = "intermediate") -> dict:
    """Search for tutorials matching a topic and skill level.

    Args:
        topic: Tutorial topic to search for.
        level: Skill level — beginner, intermediate, or advanced.

    Returns:
        Dictionary with matching tutorials.
    """
    tutorials = {
        ("python", "beginner"): [
            "Python Basics: Variables and Types",
            "Your First Python Function",
            "Lists and Loops for Beginners",
        ],
        ("python", "advanced"): [
            "Metaclasses and Descriptors",
            "Async IO Deep Dive",
            "CPython Internals",
        ],
    }
    results = tutorials.get((topic.lower(), level.lower()), [f"General {topic} tutorial"])
    return {"topic": topic, "level": level, "tutorials": results}


INSTRUCTIONS = (
    "You are a personalized programming tutor. "
    "The current user is {user_name} with {expertise_level} expertise. "
    "Adapt your explanations to their level. "
    "Use the search_tutorials tool to find appropriate learning resources."
)

session_state = {"user_name": "Alice", "expertise_level": "beginner"}

agent = Agent(
    name="strands_adaptive_tutor",
    model=make_model(),
    system_prompt=INSTRUCTIONS.format(**session_state),
    tools=[get_user_preferences, search_tutorials],
)


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "I want to learn Python. What tutorials do you recommend?",
        ).print_result()
