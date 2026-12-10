"""Pattern 2b: Event-Driven Proactive Wakeups via ConductorWorkflow + Webhooks.

Because a deployed Conductor Agent compiles into a standard registered workflow
definition, event-driven Conductor pipelines compose with it directly using ``>>``
without any glue microservices.

Usage::

    python -m examples.agents.persistent_agent.event_router print-def
    python -m examples.agents.persistent_agent.event_router register
"""

from __future__ import annotations

import json
import sys

from conductor.client.configuration.configuration import Configuration
from conductor.client.orkes_clients import OrkesClients
from conductor.client.workflow.conductor_workflow import ConductorWorkflow
from conductor.client.workflow.executor.workflow_executor import WorkflowExecutor
from conductor.client.workflow.task.sub_workflow_task import SubWorkflowTask
from conductor.client.workflow.task.timeout_policy import TimeoutPolicy
from conductor.client.workflow.task.wait_for_webhook_task import wait_for_webhook


def build_edr_alert_router(
    executor: WorkflowExecutor,
    *,
    agent_name: str = "secops_steward",
    agent_version: int = 1,
) -> ConductorWorkflow:
    """Build a webhook-triggered workflow that wakes ``secops_steward`` on critical alerts."""
    edr_alert_router = (
        ConductorWorkflow(
            name="secops_edr_alert_router",
            version=1,
            description="Wake secops_steward immediately on verified critical EDR webhooks",
            executor=executor,
        )
        .timeout_seconds(3600)
        .timeout_policy(TimeoutPolicy.TIME_OUT_WORKFLOW)
    )

    edr_event = wait_for_webhook(
        task_ref_name="edr_webhook_ref",
        matches={"event": "edr.threat_detected", "severity": "CRITICAL"},
    )

    invoke_steward = SubWorkflowTask(
        task_ref_name="steward_ref",
        workflow_name=agent_name,
        version=agent_version,
    ).input_parameter("prompt", edr_event.output("payload.alert_summary"))

    edr_alert_router >> edr_event >> invoke_steward
    edr_alert_router.output_parameters(
        {
            "alert_event": edr_event.output("payload"),
            "steward_result": invoke_steward.output("result"),
        }
    )
    return edr_alert_router


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else "print-def"
    if mode == "print-def":
        wf = build_edr_alert_router(WorkflowExecutor(Configuration()))
        print(json.dumps(wf.to_workflow_def().to_dict(), indent=2, default=str))
    elif mode == "register":
        executor = OrkesClients().get_workflow_executor()
        wf = build_edr_alert_router(executor)
        wf.register(overwrite=True)
        print(f"Registered workflow '{wf.name}' v{wf.version}.")
    else:
        raise SystemExit(f"Unknown command {mode!r}; expected print-def | register")


if __name__ == "__main__":
    main()
