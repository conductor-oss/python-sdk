"""Customer Service — one agent with account, billing and ticket tools.

Mirrors the customer-service ADK sample.

Runs as: translated.
"""

from strands import Agent, tool

from conductor.ai.agents import AgentRuntime

from example_model import make_model


@tool
def get_account_details(account_id: str) -> dict:
    """Retrieve account details for a customer."""
    accounts = {
        "ACC-001": {
            "name": "Alice Johnson",
            "email": "alice@example.com",
            "plan": "Premium",
            "balance": 142.50,
            "status": "active",
        },
        "ACC-002": {
            "name": "Bob Martinez",
            "email": "bob@example.com",
            "plan": "Basic",
            "balance": 0.00,
            "status": "active",
        },
    }
    return accounts.get(account_id.upper(), {"error": f"Account {account_id} not found"})


@tool
def get_billing_history(account_id: str, num_months: int = 3) -> dict:
    """Get billing history for an account."""
    history = {
        "ACC-001": [
            {"month": "March 2025", "amount": 49.99, "status": "paid"},
            {"month": "February 2025", "amount": 49.99, "status": "paid"},
            {"month": "January 2025", "amount": 42.50, "status": "paid"},
        ],
    }
    records = history.get(account_id.upper(), [])
    return {"account_id": account_id, "billing_history": records[:num_months]}


@tool
def submit_support_ticket(account_id: str, category: str, description: str) -> dict:
    """Submit a support ticket for a customer issue."""
    valid_categories = ["billing", "technical", "account", "general"]
    if category.lower() not in valid_categories:
        return {"error": f"Invalid category. Must be one of: {valid_categories}"}
    return {
        "ticket_id": "TKT-2025-0042",
        "account_id": account_id,
        "category": category,
        "status": "open",
        "message": f"Ticket created for {category} issue",
    }


@tool
def update_account_plan(account_id: str, new_plan: str) -> dict:
    """Update the subscription plan for an account."""
    plans = {"basic": 19.99, "premium": 49.99, "enterprise": 99.99}
    price = plans.get(new_plan.lower())
    if not price:
        return {"error": f"Invalid plan. Available: {list(plans.keys())}"}
    return {
        "status": "success",
        "account_id": account_id,
        "new_plan": new_plan,
        "new_price": f"${price}/month",
        "effective_date": "Next billing cycle",
    }


agent = Agent(
    name="strands_customer_service_rep",
    model=make_model(),
    system_prompt=(
        "You are a customer service representative for CloudServe Inc. "
        "Help customers with account inquiries, billing questions, plan changes, "
        "and support tickets. Always verify the account exists before making changes. "
        "Be professional and empathetic."
    ),
    tools=[get_account_details, get_billing_history, submit_support_ticket, update_account_plan],
)


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "I'm customer ACC-001. Can you check my billing history and tell me my current plan? "
            "I'm thinking about downgrading to the basic plan.",
        ).print_result()
