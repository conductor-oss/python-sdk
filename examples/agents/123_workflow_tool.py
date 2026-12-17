"""Workflow tool — use a workflow you already registered as an agent tool.

An SRE agent starts a replacement server. The provision workflow takes about
30 seconds, so the call returns a handle with the workflowId. The agent checks
the alerts while the server starts, then waits for the workflow and reports.

    sre
      tools:
        - workflow_tool("provision_server_123")   <- registered workflow
        - check_alerts                             <- regular tool
      companion tools the server adds:
        get_workflow_status, wait_for_workflow, cancel_workflow, retry_workflow

The server takes the tool's description and input schema from the workflow
definition. The started workflow is not a sub-workflow of the agent, and no
worker runs for it.

Requirements:
    - Conductor server with workflow tools
    - CONDUCTOR_SERVER_URL=http://localhost:8080/api as environment variable
    - CONDUCTOR_AGENT_LLM_MODEL=openai/gpt-4o-mini as environment variable
"""

from conductor.ai.agents import Agent, AgentRuntime, tool, workflow_tool
from conductor.client.configuration.configuration import Configuration
from conductor.client.orkes_clients import OrkesClients
from conductor.client.workflow.conductor_workflow import ConductorWorkflow
from conductor.client.workflow.task.inline import InlineTask
from conductor.client.workflow.task.wait_task import WaitForDurationTask
from settings import settings

PROVISION_WORKFLOW = "provision_server_123"


# ── The workflow the agent uses as a tool ──────────────────────────
def register_provision_workflow() -> None:
    """Register a stand-in provision workflow: wait 30 seconds, return a host.

    In a real deployment this workflow already exists; the agent only names it.
    """
    clients = OrkesClients(configuration=Configuration())
    workflow = ConductorWorkflow(
        executor=clients.get_workflow_executor(),
        name=PROVISION_WORKFLOW,
        version=1,
        description="Provision a server in a region. Takes about 30 seconds.",
    )
    workflow.input_parameters(["region"])
    boot = WaitForDurationTask("boot", duration_time_seconds=30)
    ready = InlineTask(
        "ready",
        script="(function () { return {host: '10.0.0.7', region: $.region}; })();",
        bindings={"region": workflow.input("region")},
    )
    workflow >> boot >> ready
    workflow.output_parameters(
        {"host": "${ready.output.result.host}", "region": "${ready.output.result.region}"}
    )
    # A long workflow should have its own timeout: an agent waits for every
    # workflow it started before it ends, without a cap of its own.
    workflow.timeout_seconds(600)
    workflow.register(overwrite=True)


# ── Regular tool ───────────────────────────────────────────────────
@tool
def check_alerts(service: str) -> dict:
    """List the open alerts of a service.

    Args:
        service: The service name.

    Returns:
        Dictionary with the open alerts.
    """
    return {"service": service, "open_alerts": 2, "top_alert": "disk usage 91% on db-3"}


# ── Agent ──────────────────────────────────────────────────────────
sre = Agent(
    name="sre_123",
    model=settings.llm_model,
    instructions=(
        "You are an SRE on call. Start a replacement server with "
        f"{PROVISION_WORKFLOW}. It takes a while, so you get a workflowId. "
        "While it starts, check the alerts of the payments service with "
        "check_alerts. Then call wait_for_workflow with the workflowId, and "
        "report the new host and the alerts."
    ),
    # sync_wait_seconds=2: return a handle after 2 seconds instead of the
    # server default of 10, so the agent can do other work sooner.
    tools=[workflow_tool(PROVISION_WORKFLOW, sync_wait_seconds=2), check_alerts],
)


if __name__ == "__main__":
    register_provision_workflow()
    with AgentRuntime() as runtime:
        result = runtime.run(sre, "Replace the payments server in us-east-1.")
        result.print_result()
        for call in result.tool_calls:
            print(call["name"], call["args"])
