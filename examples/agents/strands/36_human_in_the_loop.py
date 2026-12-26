"""Human in the Loop — a refund that waits for a person to approve it.

Demonstrates:
    - Strands' own HumanInTheLoop: lookup_order runs freely, issue_refund needs approval
    - The Strands interrupt becoming a Conductor HUMAN task that pauses the execution
    - Answering from code (handle.approve() / handle.reject()) or from the Conductor UI

While it waits, the paused agent is stored in the execution, not in the worker. The worker can
stop: whichever one runs next resumes the agent, without running lookup_order again.

Runs as: passthrough. There is no ADK example with this number.
"""

from strands import Agent, tool
from strands.vended_interventions.hitl import HumanInTheLoop

from conductor.ai.agents import AgentRuntime, EventType
from conductor.ai.agents.frameworks.strands import strands_agent

from example_model import make_model


@tool
def lookup_order(order_id: str) -> dict:
    """Look up an order.

    Args:
        order_id: The order ID, such as "ORD-1001".

    Returns:
        Dictionary with the order details.
    """
    orders = {"ORD-1001": {"item": "Wireless headphones", "total": 79.99, "status": "delivered, reported broken"}}
    return orders.get(order_id.upper(), {"error": f"Order {order_id} not found"})


@tool
def issue_refund(order_id: str, amount: float) -> dict:
    """Refund an order. A person must approve every refund.

    Args:
        order_id: The order ID.
        amount: The amount to refund, in dollars.

    Returns:
        Dictionary with the refund confirmation.
    """
    # Real refunds should be safe to repeat, for example with an idempotency key: if the worker
    # fails after this point, Conductor retries the task from the approval.
    return {"order_id": order_id, "refunded": amount, "confirmation": f"RF-{order_id}"}


def build_agent():
    return Agent(
        name="strands_refund_assistant",
        model=make_model(),
        system_prompt=(
            "You are a refund assistant. Look up the order first, then call issue_refund for its "
            "full total. Approval is handled for you, so don't ask for it. If the refund is "
            "denied, say that it wasn't approved and don't try again."
        ),
        tools=[lookup_order, issue_refund],
        interventions=[HumanInTheLoop(allowed_tools=["lookup_order"])],
    )


agent = strands_agent(build_agent, name="strands_refund_assistant")


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        handle = runtime.start(agent, "My headphones from order ORD-1001 arrived broken. Please refund me.")
        print(f"Started: {handle.execution_id}\n")

        for event in handle.stream():
            if event.type == EventType.TOOL_CALL:
                print(f"[tool requested] {event.tool_name} {event.args}")

            elif event.type == EventType.WAITING:
                pending = handle.get_status().pending_tool or {}
                print(f"\n--- Waiting for a person ---\n{(pending.get('parameters') or {}).get('reason')}")
                answer = input("Approve? (y/n, or press Enter to answer in the Conductor UI): ").strip().lower()
                if answer in ("y", "yes"):
                    handle.approve()
                elif answer:
                    handle.reject()

            elif event.type == EventType.ERROR:
                print(f"ERROR: {event.content}")

            elif event.type == EventType.DONE:
                print(f"\nDone: {event.output}")
