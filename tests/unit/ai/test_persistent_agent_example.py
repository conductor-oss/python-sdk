"""Offline unit tests for the persistent agent reference architecture example."""

from __future__ import annotations

from conductor.ai.agents.testing import MockEvent, expect, mock_run
from conductor.client.configuration.configuration import Configuration
from conductor.client.workflow.executor.workflow_executor import WorkflowExecutor
from examples.agents.persistent_agent import (
    build_dream_consolidation_workflow,
    build_edr_alert_router,
    build_governed_investigation_workflow,
    build_secops_steward,
    heartbeat_schedule,
    secops_steward,
)


def _executor() -> WorkflowExecutor:
    return WorkflowExecutor(Configuration())


def test_secops_steward_read_only_investigation_trace() -> None:
    result = mock_run(
        secops_steward,
        "Check anomalous IAM activity on host i-0a9f82bc31e",
        events=[
            MockEvent.tool_call("query_cloudtrail", {"host_id": "i-0a9f82bc31e"}),
            MockEvent.tool_call("enrich_asset_owner", {"host_id": "i-0a9f82bc31e"}),
            MockEvent.done("Host belongs to payments-core (tier-0); monitoring outbound flow."),
        ],
    )
    (
        expect(result)
        .completed()
        .used_tool("query_cloudtrail")
        .used_tool("enrich_asset_owner")
        .did_not_use_tool("isolate_host")
        .output_contains("payments-core")
        .no_errors()
    )


def test_enterprise_secops_steward_wires_mcp_and_vector_search_tools() -> None:
    agent = build_secops_steward(
        model="anthropic-prod/claude-sonnet-4-6",
        mcp_server_url="https://siem-mcp.internal.example.com/mcp",
        vector_db="pgvector-prod",
    )
    assert agent.name == "secops_steward"
    assert agent.max_turns == 15
    assert agent.timeout_seconds == 1800
    assert len(agent.guardrails) == 1
    assert len(agent.tools) == 4


def test_heartbeat_schedule_configuration() -> None:
    assert heartbeat_schedule.name == "heartbeat"
    assert heartbeat_schedule.cron == "0 */30 * * * ?"
    assert "prompt" in heartbeat_schedule.input


def test_edr_alert_router_workflow_compiles() -> None:
    wf_def = build_edr_alert_router(_executor()).to_workflow_def()
    assert wf_def.name == "secops_edr_alert_router"
    assert [t.type for t in wf_def.tasks] == ["WAIT_FOR_WEBHOOK", "SUB_WORKFLOW"]
    assert wf_def.tasks[1].sub_workflow_param.name == "secops_steward"


def test_dream_consolidation_workflow_compiles_parallel_fork_join() -> None:
    wf_def = build_dream_consolidation_workflow(_executor()).to_workflow_def()
    assert wf_def.name == "secops_nightly_dream_consolidation"
    assert [t.type for t in wf_def.tasks] == [
        "SIMPLE",
        "FORK_JOIN",
        "JOIN",
        "LLM_CHAT_COMPLETE",
        "LLM_INDEX_TEXT",
    ]
    # Verify query-time and index-time embedding models match identically
    fork_branches = wf_def.tasks[1].fork_tasks
    search_task = fork_branches[1][0]
    index_task = wf_def.tasks[4]
    assert search_task.type == "LLM_SEARCH_INDEX"
    assert search_task.input_parameters["embeddingModelProvider"] == index_task.input_parameters["embeddingModelProvider"]
    assert search_task.input_parameters["embeddingModel"] == index_task.input_parameters["embeddingModel"]


def test_governed_investigation_workflow_compiles_deterministic_gate() -> None:
    wf_def = build_governed_investigation_workflow(_executor()).to_workflow_def()
    assert wf_def.name == "governed_secops_investigation"
    assert [t.type for t in wf_def.tasks] == ["AGENT", "SWITCH"]
    gated_branch = wf_def.tasks[1].decision_cases["true"]
    assert [t.type for t in gated_branch] == ["HUMAN", "HTTP", "HTTP_POLL"]
    # Ensure secret reference remains server-side placeholder, never plaintext
    respond_headers = gated_branch[1].input_parameters["http_request"]._headers
    assert respond_headers == {"X-Authorization": ["${workflow.secrets.CONDUCTOR_OPERATOR_TOKEN}"]}
