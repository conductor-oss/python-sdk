"""Global Instruction — company-wide context shared by every agent.

Demonstrates:
    - Prefixing each agent's system prompt with shared context

ADK has a global_instruction field. Strands has one system prompt per agent, so join the two.

Runs as: translated.
"""

from strands import Agent, tool

from conductor.ai.agents import AgentRuntime

from example_model import make_model


@tool
def get_product_info(product_name: str) -> dict:
    """Look up product information."""
    products = {
        "widget pro": {
            "name": "Widget Pro",
            "price": 49.99,
            "category": "electronics",
            "in_stock": True,
            "rating": 4.7,
        },
        "gadget max": {
            "name": "Gadget Max",
            "price": 89.99,
            "category": "electronics",
            "in_stock": False,
            "rating": 4.2,
        },
        "smart lamp": {
            "name": "Smart Lamp",
            "price": 34.99,
            "category": "home",
            "in_stock": True,
            "rating": 4.5,
        },
    }
    return products.get(product_name.lower(), {"error": f"Product '{product_name}' not found"})


@tool
def get_store_hours(location: str) -> dict:
    """Get store hours for a location."""
    stores = {
        "downtown": {"hours": "9 AM - 9 PM", "open_today": True},
        "mall": {"hours": "10 AM - 8 PM", "open_today": True},
    }
    return stores.get(location.lower(), {"error": f"Location '{location}' not found"})


GLOBAL_INSTRUCTION = (
    "You work for TechStore, a premium electronics retailer. "
    "Always be professional and mention our satisfaction guarantee. "
    "Current promotion: 15% off all electronics this week."
)

agent = Agent(
    name="strands_store_assistant",
    model=make_model(),
    system_prompt=GLOBAL_INSTRUCTION + "\n\n" + (
        "You are a store assistant. Help customers find products, "
        "check availability, and provide store hours. "
        "Always mention the current promotion when discussing electronics."
    ),
    tools=[get_product_info, get_store_hours],
)


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "I'm looking for the Widget Pro. Is it in stock? Also, what are the downtown store hours?",
        ).print_result()
