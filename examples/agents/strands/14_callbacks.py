"""Tool Callbacks — checking tool calls before and after they run.

Demonstrates:
    - BeforeToolCallEvent, the Strands equivalent of ADK's before_tool_callback
    - AfterToolCallEvent, the equivalent of after_tool_callback
    - Blocking a call with event.cancel_tool; the model sees the reason

Runs as: passthrough (hooks run your code inside the agent loop).
"""

from strands import Agent, tool
from strands.hooks import AfterToolCallEvent, BeforeToolCallEvent, HookProvider, HookRegistry

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

from example_model import make_model


@tool
def lookup_customer(customer_id: str) -> dict:
    """Look up customer information by ID."""
    customers = {
        "C001": {"name": "Alice Smith", "tier": "gold", "balance": 1500.00},
        "C002": {"name": "Bob Jones", "tier": "silver", "balance": 320.50},
        "C003": {"name": "Carol White", "tier": "bronze", "balance": 50.00},
    }
    customer = customers.get(customer_id.upper())
    if customer:
        return {"found": True, "customer_id": customer_id, **customer}
    return {"found": False, "error": f"Customer {customer_id} not found"}


@tool
def apply_discount(customer_id: str, discount_percent: float) -> dict:
    """Apply a discount to a customer's account."""
    if discount_percent > 50:
        return {"error": "Discount cannot exceed 50%"}
    return {
        "status": "success",
        "customer_id": customer_id,
        "discount_applied": f"{discount_percent}%",
        "message": f"Applied {discount_percent}% discount to {customer_id}",
    }


@tool
def check_order_status(order_id: str) -> dict:
    """Check the status of an order."""
    orders = {
        "ORD-1001": {"status": "shipped", "tracking": "TRK-98765", "eta": "2025-04-20"},
        "ORD-1002": {"status": "processing", "tracking": None, "eta": "2025-04-25"},
    }
    return orders.get(order_id.upper(), {"error": f"Order {order_id} not found"})


MAX_DISCOUNT_PERCENT = 15


class DiscountPolicy(HookProvider):
    """Blocks discounts above the limit and logs every tool result."""

    def register_hooks(self, registry: HookRegistry, **kwargs):
        registry.add_callback(BeforeToolCallEvent, self.before_tool)
        registry.add_callback(AfterToolCallEvent, self.after_tool)

    def before_tool(self, event: BeforeToolCallEvent):
        if event.tool_use["name"] != "apply_discount":
            return
        if event.tool_use["input"].get("discount_percent", 0) > MAX_DISCOUNT_PERCENT:
            event.cancel_tool = f"Discounts above {MAX_DISCOUNT_PERCENT}% need a manager's approval."

    def after_tool(self, event: AfterToolCallEvent):
        print(f"[audit] {event.tool_use['name']} -> {event.result['status']}")


def build_agent():
    return Agent(
        name="strands_customer_service_agent",
        model=make_model(),
        system_prompt=(
            "You are a helpful customer service agent. "
            "Use the available tools to look up customer information, "
            "check order status, and apply discounts when requested. "
            "Always verify the customer exists before applying discounts."
        ),
        tools=[lookup_customer, apply_discount, check_order_status],
        hooks=[DiscountPolicy()],
    )


agent = strands_agent(build_agent, name="strands_customer_service_agent")


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "Look up customer C001 and check if order ORD-1001 has shipped. "
            "If the customer is gold tier, apply a 30% discount.",
        ).print_result()
