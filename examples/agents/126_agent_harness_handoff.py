"""126 — Agent harness: hand the conversation to another agent.

A shop's front desk looks up the customer's order and hands the conversation to
billing; billing checks the refund policy and hands it to closer, who issues
the refund and writes the case report. Only closer writes a file: what the front
desk and billing found reaches it through the conversation it takes over.

A handoff is not a sub-agent call. A sub-agent works for the agent that called
it and returns a summary; an agent that takes over continues in the other
agent's place and answers instead of it. Here closer takes over the front
desk's place, so it writes report.md at the root, and it reads everything said
and done before it in handoff.md.

Demonstrates:
    - agent_harness(agents=[...]): agents the harness agent can hand off to
    - An agent's own agents=[...]: a chain of handoffs, front_desk -> billing -> closer
    - The agent that takes over works in the same place and reads handoff.md:
      the conversations of every agent before it, oldest first
    - metadata["description"] or the agent's own instructions describe it in
      the transfer_to_<name> tool

Requirements:
    - Conductor server with LLM support
    - CONDUCTOR_SERVER_URL=http://localhost:8080/api as environment variable
    - CONDUCTOR_AGENT_LLM_MODEL=openai/gpt-6-luna as environment variable
    - conductor.file-storage.enabled=true on the server, and its GET /api/files/{workflowId}/search listing
"""

import datetime as dt

from conductor.ai.agents import Agent, AgentRuntime, EventType, tool
from conductor.ai.agents.harness import READ_FILE, agent_harness, list_run_files, read_run_file
from conductor.client.configuration.configuration import Configuration
from conductor.client.orkes_clients import OrkesClients
from settings import settings

# Fixed data, so the example needs no network access. The order was delivered
# a week ago, inside the 30-day refund window.
_DELIVERED = (dt.date.today() - dt.timedelta(days=7)).isoformat()
REFUND_WINDOW_DAYS = 30


@tool
def lookup_order(order_id: str) -> dict:
    """Look up an order by its id.

    Args:
        order_id: The order id, for example "A-1001".
    """
    return {"order_id": order_id, "item": "noise-cancelling headphones", "paid": "$249.00",
            "delivered": _DELIVERED, "status": "delivered"}


@tool
def refund_policy(days_since_delivery: int) -> dict:
    """Return whether an item delivered that many days ago can be refunded.

    Args:
        days_since_delivery: Days since the item was delivered.
    """
    return {"refundable": days_since_delivery <= REFUND_WINDOW_DAYS, "window_days": REFUND_WINDOW_DAYS}


@tool
def issue_refund(order_id: str, amount: str) -> dict:
    """Issue a refund for an order.

    Args:
        order_id: The order id.
        amount: The amount to refund, for example "$249.00".
    """
    return {"order_id": order_id, "amount": amount, "refund_id": "RF-7731"}


closer = Agent(
    name="closer",
    model=settings.llm_model,
    instructions=("You issue approved refunds with issue_refund, write a short case report to "
                  "report.md, and tell the customer the refund id."),
    tools=[issue_refund],
)

billing = Agent(
    name="billing",
    model=settings.llm_model,
    instructions=("You decide refunds. Work out the days since delivery and check refund_policy. "
                  "If the order is refundable, transfer to closer."),
    tools=[refund_policy],
    agents=[closer],
    metadata={"description": "Decides whether an order can be refunded."},
)

front_desk = agent_harness(
    name="front_desk",
    model=settings.llm_model,
    instructions=("You are the front desk of a shop. Look up the customer's order with lookup_order. "
                  "For a refund, transfer to billing. Do not write files."),
    tools=[lookup_order],
    agents=[billing],
)


def print_chain(workflows, execution_id: str, indent: int = 0) -> None:
    """Print each agent in the chain, the tools it called, and what started it."""
    wf = workflows.get_workflow(execution_id, include_tasks=True)
    pad = "    " * indent
    print(f"  {pad}{wf.workflow_name}  {execution_id[:8]}  {wf.status}")
    for task in wf.tasks or []:
        if task.task_type in ("lookup_order", "refund_policy", "issue_refund") or task.task_type.startswith("harness_"):
            args = {k: v for k, v in (task.input_data or {}).items() if k in ("path", "order_id", "days_since_delivery", "amount")}
            print(f"  {pad}  - {task.task_type} {args}")
        if task.task_type == "SUB_WORKFLOW" and task.sub_workflow_id:
            print(f"  {pad}  handed off by {task.reference_task_name}")
            print_chain(workflows, task.sub_workflow_id, indent + 1)


def last_handoff_read(workflows, execution_id: str) -> str:
    """What the last agent in the chain read in handoff.md."""
    wf = workflows.get_workflow(execution_id, include_tasks=True)
    read = ""
    for task in wf.tasks or []:
        if task.task_type == READ_FILE and (task.input_data or {}).get("path") == "handoff.md":
            read = (task.output_data or {}).get("content", "")
        if task.task_type == "SUB_WORKFLOW" and task.sub_workflow_id:
            read = last_handoff_read(workflows, task.sub_workflow_id) or read
    return read


if __name__ == "__main__":
    config = Configuration()
    workflows = OrkesClients(configuration=config).get_workflow_client()
    with AgentRuntime(configuration=config) as runtime:
        handle = runtime.start(front_desk, "Hi, my order A-1001 arrived broken. I want my money back.")
        print(f"Started: {handle.execution_id}\n")

        for event in handle.stream():
            if event.type == EventType.DONE:
                print(f"Done: {str(event.output)[:300]}")

        print("\nThe chain:")
        print_chain(workflows, handle.execution_id)

        print("\nWhat closer read in handoff.md (first lines):")
        for line in last_handoff_read(workflows, handle.execution_id).splitlines()[:16]:
            print(f"  {line[:150]}")

        print("\nWorkspace files:")
        for path, entry in list_run_files(handle.execution_id, configuration=config).items():
            print(f"  /{path}  {entry.size} bytes  written by {entry.owner[:8]}")
        try:
            print("--- report.md ---")
            print(read_run_file(handle.execution_id, "/report.md", configuration=config))
        except FileNotFoundError:
            print("(no report.md)")
