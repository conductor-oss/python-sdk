"""Pattern 4: Zero-Trust Persistence — Deterministic Approval Gates (Approve != Resume).

Demonstrates two complementary ways to govern side-effect tools (``isolate_host``)
without ever feeding free-text approval strings through an LLM normalizer:

  1. **Stateless Event-Driven SDK Flow**: Start an async run via ``AgentRuntime.start()``,
     observe ``EventType.WAITING`` with zero compute threads pinned while paused, and
     unlock or reject hours later from any Slack/PagerDuty webhook via
     ``runtime.approve(execution_id)`` / ``runtime.reject(execution_id, reason=...)``.
  2. **Parent Governance Workflow-as-Code**: Wrap the ``AGENT`` task inside a
     ``ConductorWorkflow`` with ``SwitchTask`` -> ``HumanTask`` -> ``HttpTask`` ->
     ``HttpPollTask`` and server-side ``${workflow.secrets.*}`` credential injection.

Usage::

    python -m examples.agents.persistent_agent.governance print-def
    python -m examples.agents.persistent_agent.governance register
    python -m examples.agents.persistent_agent.governance approve <execution_id>
    python -m examples.agents.persistent_agent.governance reject <execution_id> "False positive"
"""

from __future__ import annotations

import json
import sys
from typing import Any, Callable, Dict, Optional

from conductor.ai.agents import Agent, AgentRuntime, EventType
from conductor.client.configuration.configuration import Configuration
from conductor.client.http.models.workflow_task import WorkflowTask
from conductor.client.orkes_clients import OrkesClients
from conductor.client.workflow.conductor_workflow import ConductorWorkflow
from conductor.client.workflow.executor.workflow_executor import WorkflowExecutor
from conductor.client.workflow.task.http_poll_task import HttpPollInput, HttpPollTask
from conductor.client.workflow.task.http_task import HttpInput, HttpMethod, HttpTask
from conductor.client.workflow.task.human_task import HumanTask
from conductor.client.workflow.task.switch_task import SwitchTask
from conductor.client.workflow.task.task import TaskInterface
from conductor.client.workflow.task.task_type import TaskType
from conductor.client.workflow.task.timeout_policy import TimeoutPolicy

from .agent import secops_steward


# ── Option A: Direct Event-Driven SDK Governance ────────────────────────────────────


def start_governed_investigation(
    alert_summary: str,
    *,
    incident_id: str,
    agent: Agent = secops_steward,
    on_approval_needed: Optional[Callable[[str, Optional[str], Optional[Dict[str, Any]]], None]] = None,
) -> str:
    """Start an investigation and notify SOC if the agent pauses on a gated tool."""
    with AgentRuntime() as runtime:
        handle = runtime.start(agent, alert_summary, session_id=incident_id)
        for event in handle.stream():
            if event.type == EventType.WAITING:
                # Zero compute threads stay pinned while waiting (minutes or days)
                if on_approval_needed is not None:
                    on_approval_needed(handle.execution_id, event.tool_name, event.args)
                break
        return handle.execution_id


def handle_soc_verdict(execution_id: str, *, approved: bool, analyst_reason: str = "") -> None:
    """Stateless callback invoked when an analyst clicks Approve/Deny in Slack or PagerDuty."""
    with AgentRuntime() as runtime:
        if approved:
            runtime.approve(execution_id)
        else:
            runtime.reject(execution_id, reason=analyst_reason)


# ── Option B: Parent Enterprise Governance Workflow-as-Code ─────────────────────────


class AgentTask(TaskInterface):
    """Typed Workflows-as-Code wrapper for Conductor's built-in ``AGENT`` system task."""

    def __init__(
        self,
        task_ref_name: str,
        agent_name: str,
        prompt: str,
        *,
        version: int = 1,
        poll_interval_seconds: int = 5,
        max_duration_seconds: int = 1800,
    ) -> None:
        super().__init__(
            task_reference_name=task_ref_name,
            task_type=TaskType.USER_DEFINED,
            task_name=agent_name,
            input_parameters={
                "agentType": "conductor",
                "name": agent_name,
                "version": version,
                "prompt": prompt,
                "pollIntervalSeconds": poll_interval_seconds,
                "maxDurationSeconds": max_duration_seconds,
            },
        )

    def to_workflow_task(self) -> WorkflowTask:
        wt = super().to_workflow_task()
        wt.type = "AGENT"
        return wt


def build_governed_investigation_workflow(
    executor: WorkflowExecutor,
    *,
    agent_name: str = "secops_steward",
    agent_version: int = 1,
) -> ConductorWorkflow:
    """Build a parent governance workflow around ``secops_steward``."""
    gov_wf = (
        ConductorWorkflow(
            name="governed_secops_investigation",
            version=1,
            description="Invoke secops_steward with deterministic workflow-level human approval gating",
            executor=executor,
        )
        .timeout_seconds(7200)
        .timeout_policy(TimeoutPolicy.TIME_OUT_WORKFLOW)
    )

    steward_run = AgentTask(
        task_ref_name="steward_ref",
        agent_name=agent_name,
        version=agent_version,
        prompt=gov_wf.input("alert_summary"),
    )

    auth_headers = {"X-Authorization": ["${workflow.secrets.CONDUCTOR_OPERATOR_TOKEN}"]}

    soc_review = (
        HumanTask(task_ref_name="soc_review_ref", display_name="Approve Host Isolation")
        .input_parameter("proposed_tool_calls", steward_run.output("pendingTool.toolCalls"))
        .input_parameter("agent_execution_id", steward_run.output("executionId"))
    )

    submit_verdict = HttpTask(
        task_ref_name="verdict_http_ref",
        http_input=HttpInput(
            method=HttpMethod.POST,
            uri=f"{gov_wf.input('conductor_api_url')}/agent/{steward_run.output('executionId')}/respond",
            headers=auth_headers,
            body={
                "approved": soc_review.output("approved"),
                "reason": soc_review.output("reason"),
            },
        ),
    )

    await_completion = HttpPollTask(
        task_ref_name="await_agent_ref",
        http_input=HttpPollInput(
            method=HttpMethod.GET,
            uri=f"{gov_wf.input('conductor_api_url')}/agent/{steward_run.output('executionId')}/status",
            headers=auth_headers,
            polling_interval=5,
            max_poll_count=120,
            termination_condition="(function(){ return $.output.response.body.isComplete; })();",
        ),
    )

    approval_gate = SwitchTask(
        task_ref_name="gate_switch_ref",
        case_expression=steward_run.output("waiting"),
    ).switch_case("true", [soc_review, submit_verdict, await_completion])

    gov_wf >> steward_run >> approval_gate
    gov_wf.output_parameters(
        {
            "agent_execution_id": steward_run.output("executionId"),
            "required_human_gate": steward_run.output("waiting"),
            "approved": soc_review.output("approved"),
            "direct_findings": steward_run.output("text"),
            "post_approval_result": await_completion.output("response.body.output.result"),
        }
    )
    return gov_wf


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else "print-def"
    if mode == "print-def":
        wf = build_governed_investigation_workflow(WorkflowExecutor(Configuration()))
        print(json.dumps(wf.to_workflow_def().to_dict(), indent=2, default=str))
    elif mode == "register":
        executor = OrkesClients().get_workflow_executor()
        wf = build_governed_investigation_workflow(executor)
        wf.register(overwrite=True)
        print(f"Registered workflow '{wf.name}' v{wf.version}.")
    elif mode == "approve" and len(sys.argv) > 2:
        handle_soc_verdict(sys.argv[2], approved=True)
        print(f"Approved execution {sys.argv[2]}.")
    elif mode == "reject" and len(sys.argv) > 2:
        reason = sys.argv[3] if len(sys.argv) > 3 else "Rejected by SOC operator"
        handle_soc_verdict(sys.argv[2], approved=False, analyst_reason=reason)
        print(f"Rejected execution {sys.argv[2]} ({reason}).")
    else:
        raise SystemExit(
            "Usage: python -m examples.agents.persistent_agent.governance "
            "[print-def | register | approve <id> | reject <id> [reason]]"
        )


if __name__ == "__main__":
    main()
