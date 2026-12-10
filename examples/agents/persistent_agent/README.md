# Persistent Agent Reference Architecture (`secops_steward`)

End-to-end Python reference implementation for building **persistent AI agents** on Orkes Conductor using **Conductor Agents** and **Workflows-as-Code**—without hand-maintained JSON definitions.

## Architecture Pillars

| File | Pattern | Key Conductor Primitives |
|---|---|---|
| [`agent.py`](agent.py) | **1 & 2a. Bounded Agent + Heartbeat Schedule** | `Agent`, `@tool`, `@tool(approval_required=True, credentials=[...])`, `mcp_tool`, `search_tool`, `RegexGuardrail`, `Schedule`, `runtime.deploy(..., schedules=[...])` |
| [`event_router.py`](event_router.py) | **2b. Event-Driven Webhook Wakeups** | `ConductorWorkflow` (`>>`), `wait_for_webhook`, `SubWorkflowTask` |
| [`dream_consolidation.py`](dream_consolidation.py) | **3. Dual-Plane Memory & Nightly "Dream" Consolidation** | `@worker_task`, parallel `FORK_JOIN` (`[branch_a, branch_b]`), `JsonJQTask`, `LlmSearchIndex`, `LlmChatComplete`, `LlmIndexText` |
| [`governance.py`](governance.py) | **4. Zero-Trust Deterministic Approval (`Approve != Resume`)** | `AgentRuntime.start()`, `EventType.WAITING`, `runtime.approve()` / `runtime.reject()`, `SwitchTask`, `HumanTask`, `HttpPollTask`, `${workflow.secrets.*}` |

## Prerequisites

1. A running Conductor server (`conductor server start` locally or [Orkes Developer Edition](https://developer.orkescloud.com)).
2. Configure environment variables from the repository root:

```shell
export CONDUCTOR_SERVER_URL=http://localhost:8080/api
export CONDUCTOR_AGENT_LLM_MODEL=openai/gpt-4o-mini
```

*(Optional for enterprise clusters)* Set `SECOPS_MCP_URL` and `SECOPS_VECTOR_DB` to switch `secops_steward` from local quickstart tool stubs to server-side `mcp_tool` (`LIST_MCP_TOOLS` / `CALL_MCP_TOOL`) and `search_tool` (`LLM_SEARCH_INDEX`).

## Quickstart

Run from the `python-sdk` repository root:

```shell
# 1. Dry-run compile & inspect required worker tasks
python -m examples.agents.persistent_agent.agent plan

# 2. Deploy the agent + reconcile its 30-minute Quartz heartbeat schedule
python -m examples.agents.persistent_agent.agent deploy

# 3. Start stateless tool workers (in a separate terminal)
python -m examples.agents.persistent_agent.agent serve

# 4. Inspect or register the companion Workflows-as-Code pipelines
python -m examples.agents.persistent_agent.event_router print-def
python -m examples.agents.persistent_agent.dream_consolidation print-def
python -m examples.agents.persistent_agent.governance print-def
```

## Offline Unit Tests (No Server or API Keys Required)

```shell
pytest tests/unit/ai/test_persistent_agent_example.py
```
