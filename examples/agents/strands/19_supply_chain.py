"""Supply Chain — inventory, logistics and demand specialists.

Mirrors the supply-chain ADK sample. The coordinator calls each specialist with
Agent.as_tool().

Runs as: passthrough.
"""

from strands import Agent, tool

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

from example_model import make_model


@tool
def get_inventory_levels(warehouse: str) -> dict:
    """Get current inventory levels at a warehouse.

    Args:
        warehouse: Warehouse to check, either "west" or "east".
    """
    warehouses = {
        "west": {
            "warehouse": "West Coast",
            "items": [
                {"sku": "WIDGET-A", "quantity": 5000, "reorder_point": 2000},
                {"sku": "WIDGET-B", "quantity": 1200, "reorder_point": 1500},
                {"sku": "GADGET-X", "quantity": 800, "reorder_point": 500},
            ],
        },
        "east": {
            "warehouse": "East Coast",
            "items": [
                {"sku": "WIDGET-A", "quantity": 3200, "reorder_point": 2000},
                {"sku": "WIDGET-B", "quantity": 4500, "reorder_point": 1500},
                {"sku": "GADGET-X", "quantity": 200, "reorder_point": 500},
            ],
        },
    }
    return warehouses.get(warehouse.lower(), {"error": f"Warehouse '{warehouse}' not found"})


@tool
def check_supplier_status(sku: str) -> dict:
    """Check supplier availability and lead times."""
    suppliers = {
        "WIDGET-A": {"supplier": "WidgetCorp", "lead_time_days": 14, "min_order": 1000, "unit_cost": 2.50},
        "WIDGET-B": {"supplier": "WidgetCorp", "lead_time_days": 21, "min_order": 500, "unit_cost": 4.75},
        "GADGET-X": {"supplier": "GadgetWorks", "lead_time_days": 30, "min_order": 200, "unit_cost": 12.00},
    }
    return suppliers.get(sku.upper(), {"error": f"No supplier for SKU {sku}"})


@tool
def get_shipping_routes(origin: str, destination: str) -> dict:
    """Get available shipping routes between warehouses."""
    return {
        "origin": origin,
        "destination": destination,
        "routes": [
            {"method": "Ground", "transit_days": 5, "cost_per_unit": 0.50},
            {"method": "Rail", "transit_days": 3, "cost_per_unit": 0.75},
            {"method": "Air", "transit_days": 1, "cost_per_unit": 2.00},
        ],
    }


@tool
def get_pending_shipments() -> dict:
    """Get all pending shipments in the system."""
    return {
        "shipments": [
            {"id": "SHP-001", "sku": "WIDGET-A", "qty": 2000, "status": "in_transit", "eta": "2025-04-18"},
            {"id": "SHP-002", "sku": "GADGET-X", "qty": 500, "status": "processing", "eta": "2025-05-01"},
        ],
    }


@tool
def get_demand_forecast(sku: str, weeks_ahead: int = 4) -> dict:
    """Get demand forecast for a SKU.

    Args:
        sku: Exact SKU, such as "WIDGET-A".
        weeks_ahead: Number of weeks to forecast.
    """
    forecasts = {
        "WIDGET-A": {"weekly_demand": 800, "trend": "increasing", "confidence": 0.85},
        "WIDGET-B": {"weekly_demand": 300, "trend": "stable", "confidence": 0.90},
        "GADGET-X": {"weekly_demand": 150, "trend": "decreasing", "confidence": 0.75},
    }
    data = forecasts.get(sku.upper(), {"weekly_demand": 0, "trend": "unknown"})
    data["total_forecast"] = data.get("weekly_demand", 0) * weeks_ahead
    return {"sku": sku, "weeks_ahead": weeks_ahead, **data}


def build_agent():
    inventory_agent = Agent(
        name="inventory_manager",
        description="Manages inventory levels and supplier relationships.",
        model=make_model(),
        system_prompt="Check inventory levels and supplier status. Flag items below reorder points.",
        tools=[get_inventory_levels, check_supplier_status],
        callback_handler=None,
    )
    logistics_agent = Agent(
        name="logistics_coordinator",
        description="Handles shipping routes and shipment tracking.",
        model=make_model(),
        system_prompt="Find optimal shipping routes and track pending shipments.",
        tools=[get_shipping_routes, get_pending_shipments],
        callback_handler=None,
    )
    demand_agent = Agent(
        name="demand_planner",
        description="Forecasts product demand.",
        model=make_model(),
        system_prompt=(
            "Analyze demand forecasts and identify trends. "
            "The SKUs are WIDGET-A, WIDGET-B and GADGET-X."
        ),
        tools=[get_demand_forecast],
        callback_handler=None,
    )
    return Agent(
        name="strands_supply_chain_coordinator",
        model=make_model(),
        system_prompt=(
            "You are a supply chain coordinator. Analyze inventory, logistics, and demand. "
            "Identify items that need restocking, recommend optimal shipping, and provide "
            "an action plan. Delegate to the appropriate specialist."
        ),
        tools=[inventory_agent.as_tool(), logistics_agent.as_tool(), demand_agent.as_tool()],
    )


agent = strands_agent(build_agent, name="strands_supply_chain_coordinator")


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "Give me a full supply chain status report. Check both warehouses, "
            "identify any items below reorder points, and recommend restocking actions.",
        ).print_result()
