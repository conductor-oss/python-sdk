"""Strands agent run unchanged inside a Conductor worker (passthrough).

Demonstrates:
    - An agent with hooks, which the server can't reproduce, so it isn't translated
    - strands_agent(): a module-level function the worker calls to build the agent per task
    - session_id flowing into a Strands session manager

Requirements:
    - pip install 'conductor-python[strands]'
    - AWS credentials for Bedrock where the worker runs (or pass credentials=[...] to run())
    - CONDUCTOR_SERVER_URL=http://localhost:8080/api as environment variable
"""

from strands import Agent, tool
from strands.hooks import BeforeToolCallEvent, HookProvider, HookRegistry
from strands.session.file_session_manager import FileSessionManager

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent


@tool
def lookup_order(order_id: str) -> dict:
    """Look up an order.

    Args:
        order_id: The order to look up.
    """
    return {"order_id": order_id, "status": "shipped"}


class AuditLog(HookProvider):
    def register_hooks(self, registry: HookRegistry, **kwargs):
        registry.add_callback(BeforeToolCallEvent, self.before_tool)

    def before_tool(self, event: BeforeToolCallEvent):
        print(f"audit: calling {event.tool_use['name']}")


def build_agent(session_id=None):
    session_manager = FileSessionManager(session_id=session_id) if session_id else None
    return Agent(
        name="strands_support",
        system_prompt="You help customers with their orders.",
        tools=[lookup_order],
        hooks=[AuditLog()],
        session_manager=session_manager,
    )


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        support = strands_agent(build_agent, name="strands_support")
        runtime.run(support, "Where is order 1234?", session_id="customer-7").print_result()
        runtime.run(support, "Which order did I ask about?", session_id="customer-7").print_result()
