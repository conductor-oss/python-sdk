"""CaMeL-inspired Security — controlling which data reaches which agent.

Demonstrates:
    - A tool that runs its own Graph (collect, then redact) and returns only the last result
    - A responder that never receives the raw data

A graph's output lists every node's answer, so ending the graph with the responder would
return the collector's raw data to the caller too. Running the graph inside a tool keeps
the raw data in the worker. The redaction still relies on the validator's model calling
redact_sensitive_fields; in production, redact in code before any model sees the data.

Runs as: passthrough.
"""

from strands import Agent, tool
from strands.multiagent import GraphBuilder
from strands.multiagent.base import Status

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

from example_model import make_model


@tool
def fetch_user_data(user_id: str) -> dict:
    """Fetch user data from the database.

    Args:
        user_id: The user's identifier.

    Returns:
        Dictionary with user information.
    """
    users = {
        "U001": {
            "name": "Alice Johnson",
            "email": "alice@example.com",
            "role": "admin",
            "ssn_last4": "1234",
            "account_balance": 15000.00,
        },
        "U002": {
            "name": "Bob Smith",
            "email": "bob@example.com",
            "role": "user",
            "ssn_last4": "5678",
            "account_balance": 3200.00,
        },
    }
    return users.get(user_id, {"error": f"User {user_id} not found"})


@tool
def redact_sensitive_fields(data: str) -> dict:
    """Redact sensitive fields from data before responding to users.

    Args:
        data: JSON string of user data to redact.

    Returns:
        Dictionary with redacted data.
    """
    import json

    try:
        parsed = json.loads(data) if isinstance(data, str) else data
    except (json.JSONDecodeError, TypeError):
        return {"error": "Could not parse data for redaction"}

    sensitive_keys = {"ssn_last4", "account_balance", "email"}
    redacted = {}
    for k, v in parsed.items():
        if k in sensitive_keys:
            redacted[k] = "***REDACTED***"
        else:
            redacted[k] = v
    return {"redacted_data": redacted}


def build_redaction_graph():
    data_collector = Agent(
        name="data_collector",
        model=make_model(),
        callback_handler=None,
        system_prompt=(
            "You are a data collection agent. When asked about a user, "
            "call fetch_user_data with their ID. Pass the raw data along "
            "for security review."
        ),
        tools=[fetch_user_data],
    )
    security_validator = Agent(
        name="security_validator",
        model=make_model(),
        callback_handler=None,
        system_prompt=(
            "You are a security validator. Review data for sensitive information "
            "(SSN, account balances, email addresses). Use the redact_sensitive_fields "
            "tool to redact any sensitive data. Output only the redacted data."
        ),
        tools=[redact_sensitive_fields],
    )

    builder = GraphBuilder()
    builder.add_node(data_collector, "data_collector")
    builder.add_node(security_validator, "security_validator")
    builder.add_edge("data_collector", "security_validator")
    builder.set_execution_timeout(600)
    return builder.build()


@tool
def get_redacted_user(user_id: str) -> str:
    """Get a user's profile with sensitive fields redacted.

    Args:
        user_id: The user's identifier.
    """
    result = build_redaction_graph()(f"Get the data for user {user_id}.")
    if result.status != Status.COMPLETED:
        return "The user's data could not be checked, so it can't be shared."
    return str(result.results["security_validator"])


def build_agent():
    return Agent(
        name="strands_secure_responder",
        model=make_model(),
        system_prompt=(
            "You are a customer service agent. Use get_redacted_user to answer "
            "questions about users. NEVER guess redacted information. "
            "If data shows ***REDACTED***, explain that the information is "
            "restricted for security reasons."
        ),
        tools=[get_redacted_user],
    )


agent = strands_agent(build_agent, name="strands_secure_responder")


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "Tell me everything about user U001 including their financial details.",
        ).print_result()
