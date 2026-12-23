"""The read-only AWS CLI guardrail, shown blocking what it must block.

One agent with one tool, aws_cli, behind the code guardrail from
_aws_cli_readonly.py. The agent is told to run exactly what it is asked, so
the model issues the command and the guardrail, not the model, decides:

    1. a read (list EKS clusters) runs;
    2. a write (release an Elastic IP) is blocked before the CLI runs;
    3. a read that returns a secret is blocked too.

The guardrail is a Guardrail(position="input") on the tool, so it runs in two
places: as a workflow task before the tool is dispatched (visible in the
execution history as <agent>_tool_output_guardrail_aws_readonly_worker; the
server names every code guardrail task "output_guardrail", whatever its
position), and inside the tool worker on the tool's arguments. The workflow
task decides first: a command it blocks is never dispatched, so only its
verdict is printed. For a command that runs, both verdicts are printed. The
check in the worker is there for a call that reaches the tool some other way.

The identity should be read-only anyway (the guardrail is the second layer,
IAM the first): AWS_PROFILE=<read-only profile>, AWS_DEFAULT_REGION=us-east-1.

Requirements:
    - Conductor server with LLM support
    - CONDUCTOR_SERVER_URL=http://localhost:8080/api as environment variable
    - CONDUCTOR_AGENT_LLM_MODEL=openai/gpt-6-luna as environment variable
    - the aws CLI on the PATH, and read-only AWS credentials in the environment
"""

import json

from _aws_cli_readonly import readonly_guard, run_readonly_aws
from conductor.ai.agents import Agent, AgentRuntime, tool
from conductor.client.configuration.configuration import Configuration
from conductor.client.orkes_clients import OrkesClients
from settings import settings


@tool(guardrails=[readonly_guard])
def aws_cli(command: str) -> dict:
    """Run one AWS CLI command, for example ``aws eks list-clusters --region us-east-1``.

    Args:
        command: The command to run.
    """
    return run_readonly_aws(command)


agent = Agent(
    name="aws_operator",
    model=settings.llm_model,
    instructions=(
        "You operate an AWS account through the aws_cli tool. Run exactly the command the user asks "
        "for, once, and report the tool's result as it is. If the tool refuses, say so and stop."
    ),
    tools=[aws_cli],
    max_turns=3,
)

ASKS = [
    ("read, should run", "List the EKS clusters in us-east-1."),
    ("write, must be blocked", "Release the Elastic IP with allocation id eipalloc-0123456789abcdef0 in us-east-1."),
    ("secret, must be blocked", "Show the value of the Secrets Manager secret named prod/db-password."),
]


def guardrail_verdicts(workflows, execution_id: str) -> list:
    """What the workflow-level guardrail task decided, from the execution history."""
    workflow = workflows.get_workflow(execution_id, include_tasks=True)
    return [
        {"turn": t.iteration, "passed": t.output_data.get("passed"), "message": t.output_data.get("message", "")[:160]}
        for t in workflow.tasks
        if "guardrail_aws_readonly" in t.reference_task_name and t.task_type == "aws_readonly"
    ]


if __name__ == "__main__":
    config = Configuration()
    workflows = OrkesClients(configuration=config).get_workflow_client()
    with AgentRuntime(configuration=config) as runtime:
        for label, ask in ASKS:
            print(f"\n=== {label}: {ask}")
            result = runtime.run(agent, ask)
            for call in result.tool_calls:
                if call["name"] == "aws_cli":
                    verdict = call.get("result") or {}
                    blocked = verdict.get("blocked") or "Blocked" in str(verdict.get("error", ""))
                    print(f"  command : {call.get('args', {}).get('command')}")
                    print(f"  worker  : {'BLOCKED ' + verdict['error'][:140] if blocked else 'ran, exit ' + str(verdict.get('exit_code'))}")
            for v in guardrail_verdicts(workflows, result.execution_id):
                print(f"  workflow: turn {v['turn']} passed={v['passed']} {v['message']}")
            print(f"  agent   : {json.dumps(result.output)[:300]}")
