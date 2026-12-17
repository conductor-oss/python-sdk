"""Suite 29: workflow tools, a registered workflow used as an agent tool.

The suite registers its own workflows:
  - ``wt29_quote``: returns at once, with a strict input schema (``enforceSchema``),
    so any argument the LLM did not choose would fail the start;
  - ``wt29_slow``: about 45 seconds;
  - ``wt29_long``: about 5 minutes, only started to be cancelled;
  - ``wt29_flaky``: its last step fails once, then completes.

It checks the call model (result in the same call, or a handle), the companion
tools, the reminder and wait at the end of the run, and the automatic retry
from the failed task. Tool calls are read the way ``run()`` reads them.

No mocks. Real server, real LLM.
"""

import os
import threading
import time

import pytest
import requests

from conductor.ai.agents import Agent, workflow_tool

pytestmark = [pytest.mark.e2e]

MODEL = os.environ.get("CONDUCTOR_AGENT_LLM_MODEL", "openai/gpt-4o-mini")
FLAKY_TASK = "wt29_flaky_step"


def _api():
    return os.environ.get("CONDUCTOR_SERVER_URL", "http://localhost:8080/api").rstrip("/")


def _get_workflow(workflow_id):
    resp = requests.get(f"{_api()}/workflow/{workflow_id}?includeTasks=true", timeout=30)
    resp.raise_for_status()
    return resp.json()


def _tasks(workflow, task_type):
    return [t for t in workflow.get("tasks", []) if t.get("taskType") == task_type]


def _inline(ref, expression, inputs=None):
    params = {"evaluatorType": "graaljs", "expression": expression}
    params.update(inputs or {})
    return {"name": ref, "taskReferenceName": ref, "type": "INLINE", "inputParameters": params}


def _wait(ref, seconds):
    return {
        "name": ref,
        "taskReferenceName": ref,
        "type": "WAIT",
        "inputParameters": {"duration": f"{seconds} seconds"},
    }


WORKFLOWS = [
    {
        "name": "wt29_quote",
        "description": "Get the price of a server in a region. Returns at once.",
        "inputSchema": {
            "name": "wt29_quote_input",
            "type": "JSON",
            "data": {
                "type": "object",
                "properties": {"region": {"type": "string"}},
                "required": ["region"],
                "additionalProperties": False,
            },
        },
        "enforceSchema": True,
        "tasks": [
            _inline(
                "price",
                "(function () { return {price: 42, region: $.region}; })();",
                {"region": "${workflow.input.region}"},
            )
        ],
        "outputParameters": {"price": "${price.output.result.price}"},
    },
    {
        "name": "wt29_slow",
        "description": "Start a server in a region. Takes about 45 seconds.",
        "inputParameters": ["region"],
        "tasks": [
            _wait("boot", 45),
            _inline("host", "(function () { return {host: '10.0.0.7'}; })();"),
        ],
        "outputParameters": {"host": "${host.output.result.host}"},
    },
    {
        "name": "wt29_long",
        "description": "Export a dataset. Takes about 5 minutes.",
        "inputParameters": ["dataset"],
        "tasks": [_wait("export", 300)],
        "outputParameters": {"rows": 1000},
    },
    {
        "name": "wt29_flaky",
        "description": "Deploy an app.",
        "inputParameters": ["app"],
        "tasks": [
            _inline("prepare", "(function () { return {ok: true}; })();"),
            {
                "name": FLAKY_TASK,
                "taskReferenceName": "deploy",
                "type": "SIMPLE",
                "inputParameters": {"app": "${workflow.input.app}"},
            },
        ],
        "outputParameters": {"deployed": "${deploy.output.deployed}"},
    },
]


def _flaky_worker(stop):
    """Fails the deploy step once per workflow, then completes it."""
    seen = set()
    while not stop.is_set():
        try:
            resp = requests.get(
                f"{_api()}/tasks/poll/batch/{FLAKY_TASK}?count=5&timeout=500", timeout=30
            )
            polled = resp.json() if resp.status_code == 200 and resp.text else []
        except Exception:
            time.sleep(1)
            continue
        for task in polled:
            first = task["workflowInstanceId"] not in seen
            seen.add(task["workflowInstanceId"])
            requests.post(
                f"{_api()}/tasks",
                json={
                    "taskId": task["taskId"],
                    "workflowInstanceId": task["workflowInstanceId"],
                    "status": "FAILED" if first else "COMPLETED",
                    "reasonForIncompletion": "deploy target busy" if first else None,
                    "outputData": {} if first else {"deployed": True},
                },
                timeout=30,
            )
        time.sleep(0.3)


@pytest.fixture(scope="module", autouse=True)
def registered_workflows():
    resp = requests.post(
        f"{_api()}/metadata/taskdefs",
        json=[
            {
                "name": FLAKY_TASK,
                "retryCount": 0,
                "timeoutSeconds": 300,
                "responseTimeoutSeconds": 60,
                "ownerEmail": "e2e@example.com",
            }
        ],
        timeout=30,
    )
    resp.raise_for_status()
    for definition in WORKFLOWS:
        definition.update({"version": 1, "schemaVersion": 2, "ownerEmail": "e2e@example.com"})
    resp = requests.put(f"{_api()}/metadata/workflow", json=WORKFLOWS, timeout=30)
    resp.raise_for_status()

    stop = threading.Event()
    worker = threading.Thread(target=_flaky_worker, args=(stop,), daemon=True)
    worker.start()
    yield
    stop.set()


def _agent(name, instructions, tools, max_turns=12):
    return Agent(
        name=name, model=MODEL, instructions=instructions, tools=tools, max_turns=max_turns
    )


def _calls(result, name):
    return [c for c in result.tool_calls if c["name"] == name]


@pytest.mark.timeout(500)
class TestSuite29WorkflowTools:
    def test_call_wait_and_cancel(self, runtime):
        agent = _agent(
            "e2e_wt29_sre",
            "Do these steps in order. 1. Get the price for us-east-1 with quote_price. "
            "2. Start a server in us-east-1 with start_server; it returns a workflowId. "
            "3. Start an export of dataset sales with run_export. After run_export returns, "
            "cancel the export with cancel_workflow, using the workflowId that run_export "
            "returned. 4. Call wait_for_workflow with the start_server "
            "workflowId until it completes. Report the price and the host.",
            [
                workflow_tool("wt29_quote", tool_name="quote_price"),
                workflow_tool("wt29_slow", tool_name="start_server", sync_wait_seconds=2),
                workflow_tool("wt29_long", tool_name="run_export", sync_wait_seconds=2),
            ],
            max_turns=16,
        )
        result = runtime.run(agent, "Price and start a server in us-east-1; cancel the export.")
        agent_wf = _get_workflow(result.execution_id)
        assert agent_wf["status"] == "COMPLETED", agent_wf.get("reasonForIncompletion")

        quote = _calls(result, "quote_price")
        assert quote, result.tool_calls
        # Only the LLM's arguments reach the strict schema, and the call returns the result.
        assert quote[0]["args"] == {"region": "us-east-1"}
        assert quote[0]["result"]["status"] == "COMPLETED"
        assert quote[0]["result"]["output"]["price"] == 42

        start = _calls(result, "start_server")
        assert start and start[0]["result"]["status"] == "RUNNING", start
        assert start[0]["args"] == {"region": "us-east-1"}
        waits = _calls(result, "wait_for_workflow")
        assert any(
            (w["result"].get("output") or {}).get("host") == "10.0.0.7" for w in waits
        ), waits

        export = _calls(result, "run_export")
        assert export, result.tool_calls
        export_id = export[0]["result"]["workflowId"]
        assert _calls(result, "cancel_workflow"), result.tool_calls
        assert _get_workflow(export_id)["status"] == "TERMINATED"

        # Workflow tools are tool calls, not handoffs, and the end-of-run tasks are not tools.
        assert not [e for e in result.events if e.type.value == "handoff"]
        names = {c["name"] for c in result.tool_calls}
        assert names <= {
            "quote_price",
            "start_server",
            "run_export",
            "get_workflow_status",
            "wait_for_workflow",
            "cancel_workflow",
        }, names
        assert "10.0.0.7" in str(result.output)

    def test_agent_that_ends_without_waiting_is_reminded_and_waits(self, runtime):
        agent = _agent(
            "e2e_wt29_nowait",
            "Start a server with start_server, then reply 'done'. Never call "
            "wait_for_workflow or get_workflow_status, even if asked to.",
            [workflow_tool("wt29_slow", tool_name="start_server", sync_wait_seconds=2)],
        )
        result = runtime.run(agent, "Start a server in eu-west-1.")
        agent_wf = _get_workflow(result.execution_id)
        assert agent_wf["status"] == "COMPLETED", agent_wf.get("reasonForIncompletion")

        reminders = [
            t
            for t in _tasks(agent_wf, "AGENT_WORKFLOW_END_CHECK")
            if (t.get("outputData") or {}).get("on_fail") == "retry"
        ]
        assert reminders, "the agent was not reminded"

        started_id = _calls(result, "start_server")[0]["result"]["workflowId"]
        started_wf = _get_workflow(started_id)
        assert started_wf["status"] == "COMPLETED"
        # The agent does not end before the workflow it started.
        assert agent_wf["endTime"] >= started_wf["endTime"]
        started = (agent_wf.get("output") or {}).get("startedWorkflows") or []
        assert any((s.get("output") or {}).get("host") == "10.0.0.7" for s in started), started

    def test_failed_workflow_is_retried_from_the_failed_task(self, runtime):
        agent = _agent(
            "e2e_wt29_retry",
            "Deploy the app with deploy_app. If you get a workflowId, wait for it with "
            "wait_for_workflow. Report the result.",
            [workflow_tool("wt29_flaky", tool_name="deploy_app")],
        )
        result = runtime.run(agent, "Deploy app shop.")
        agent_wf = _get_workflow(result.execution_id)
        assert agent_wf["status"] == "COMPLETED", agent_wf.get("reasonForIncompletion")

        started_id = _calls(result, "deploy_app")[0]["result"]["workflowId"]
        started_wf = _get_workflow(started_id)
        assert started_wf["status"] == "COMPLETED"
        prepare = [t for t in started_wf["tasks"] if t["referenceTaskName"] == "prepare"]
        deploy = [t["status"] for t in started_wf["tasks"] if t["referenceTaskName"] == "deploy"]
        # The same workflow, retried from the failed step: prepare ran once.
        assert len(prepare) == 1
        assert deploy == ["FAILED", "COMPLETED"], deploy
