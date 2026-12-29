"""Sub-Agents — a coordinator that hands off to specialists.

Demonstrates:
    - Swarm, the Strands equivalent of ADK's sub_agents transfers
    - Specialists with their own tools, handing control back when they finish

Strands gives every agent in a swarm a handoff_to_agent tool, and each agent sees what the
others found. OneHandoff ends an agent's turn once it has handed off.

Runs as: passthrough (the whole swarm runs in one worker task).
"""

from datetime import date, timedelta

from strands import Agent, tool
from strands.multiagent import Swarm

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

from example_model import make_model
from example_swarm import OneHandoff


@tool
def search_flights(origin: str, destination: str, date: str) -> dict:
    """Search for available flights.

    Args:
        origin: Departure city.
        destination: Arrival city.
        date: Travel date (YYYY-MM-DD).

    Returns:
        Dictionary with flight options.
    """
    return {
        "flights": [
            {"airline": "SkyLine", "departure": "08:00", "arrival": "11:30", "price": "$320"},
            {"airline": "AirGlobe", "departure": "14:00", "arrival": "17:45", "price": "$285"},
        ],
        "route": f"{origin} → {destination}",
        "date": date,
    }


@tool
def search_hotels(city: str, checkin: str, checkout: str) -> dict:
    """Search for available hotels.

    Args:
        city: City to search hotels in.
        checkin: Check-in date (YYYY-MM-DD).
        checkout: Check-out date (YYYY-MM-DD).

    Returns:
        Dictionary with hotel options.
    """
    return {
        "hotels": [
            {"name": "Grand Plaza", "rating": 4.5, "price": "$180/night"},
            {"name": "City Comfort Inn", "rating": 4.0, "price": "$95/night"},
            {"name": "Boutique Lux", "rating": 4.8, "price": "$250/night"},
        ],
        "city": city,
        "dates": f"{checkin} to {checkout}",
    }


@tool
def get_travel_advisory(country: str) -> dict:
    """Get travel advisory information for a country.

    Args:
        country: Country name.

    Returns:
        Dictionary with travel advisory details.
    """
    advisories = {
        "japan": {"level": "Level 1 - Exercise Normal Precautions", "visa": "Visa-free for 90 days"},
        "france": {"level": "Level 2 - Exercise Increased Caution", "visa": "Schengen visa required"},
        "australia": {"level": "Level 1 - Exercise Normal Precautions", "visa": "eVisitor visa required"},
    }
    return advisories.get(country.lower(), {"level": "Unknown", "visa": "Check embassy website"})


HAND_BACK = " Use your tool first. When you have its result, hand off to strands_travel_coordinator with what you found."


def build_swarm():
    coordinator = Agent(
        name="strands_travel_coordinator",
        model=make_model(),
        system_prompt=(
            "You are a travel planning coordinator. When a user wants to plan a trip:\n"
            "1. Hand off to travel_advisory_specialist to check safety and visa info\n"
            "2. Hand off to flight_specialist to find flights\n"
            "3. Hand off to hotel_specialist to find accommodation\n"
            "Skip any step that is already done. Once you have everything, write the "
            "travel plan yourself instead of handing off."
        ),
        hooks=[OneHandoff()],
    )
    flight_agent = Agent(
        name="flight_specialist",
        description="Handles flight searches and booking inquiries.",
        model=make_model(),
        system_prompt=(
            "You are a flight specialist. Search for flights and present "
            "options clearly with prices and schedules." + HAND_BACK
        ),
        tools=[search_flights],
        hooks=[OneHandoff()],
    )
    hotel_agent = Agent(
        name="hotel_specialist",
        description="Handles hotel searches and accommodation inquiries.",
        model=make_model(),
        system_prompt=(
            "You are a hotel specialist. Search for hotels and present "
            "options with ratings and prices." + HAND_BACK
        ),
        tools=[search_hotels],
        hooks=[OneHandoff()],
    )
    advisory_agent = Agent(
        name="travel_advisory_specialist",
        description="Provides travel advisories, visa requirements, and safety information.",
        model=make_model(),
        system_prompt=(
            "You are a travel advisory specialist. Provide safety levels "
            "and visa requirements for destinations." + HAND_BACK
        ),
        tools=[get_travel_advisory],
        hooks=[OneHandoff()],
    )
    return Swarm([coordinator, flight_agent, hotel_agent, advisory_agent], entry_point=coordinator, max_handoffs=10)


agent = strands_agent(build_swarm, name="strands_travel_coordinator")


if __name__ == "__main__":
    departure = date.today() + timedelta(days=60)
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "I want to plan a trip to Japan. I need a flight from San Francisco "
            f"on {departure} and a hotel for 5 nights. Also, what's the travel advisory?",
        ).print_result()
