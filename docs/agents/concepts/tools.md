# Tools

**Audience:** authors exposing Python or server-native capabilities to a
Conductor agent.

## Prerequisites

Install `conductor-python[agents]`. Tool functions must be importable by worker
processes and safe to receive more than once.

## Define a Python tool

`@tool` converts Python type hints and docstrings into a tool schema. Each call is
a durable, retryable Conductor task.

```python
from conductor.ai.agents import ToolContext, tool

@tool(credentials=["GITHUB_TOKEN"])
def create_issue(title: str, context: ToolContext) -> str:
    token = context.get_credential("GITHUB_TOKEN")
    return f"created: {title}"
```

## Choose the right tool

| Need | Factory or pattern |
|---|---|
| Python business logic | `@tool` |
| HTTP endpoint | `http_tool` |
| OpenAPI/Postman discovery | `api_tool` |
| MCP server | `mcp_tool` |
| Human decision | `human_tool` |
| PDF, media, or vector retrieval | built-in PDF/media/index/search factories |
| Another Conductor agent | `agent_tool` |
| A workflow already registered on the server | `workflow_tool` |

The built-in factories compile to Conductor system tasks where possible; prefer
them to hand-written wrapper workers. Declare credentials on the tool or agent so
the server resolves them into task runtime metadata. Do not read credentials from
ambient environment variables or store them in workflow input.

Use command/code tools only with an allowlist. See [security](../../security.md)
and the complete Python signatures in [API reference](../reference/api.md).

## Use a registered workflow as a tool

`workflow_tool` lets an agent start a workflow that is already registered on the
server, by name. The agent can then check it, wait for it, cancel it or retry it.

```python
from conductor.ai.agents import Agent, workflow_tool

sre = Agent(
    name="sre",
    model="openai/gpt-4o",
    instructions="Start servers with start_server, then wait for them.",
    tools=[workflow_tool("start_server", sync_wait_seconds=2)],
)
```

What the server does with the tool:

- It takes the description and the input schema from the workflow definition.
  Set `description=` to replace the description, and `tool_name=` to show the
  LLM a different name.
- It pins the workflow version when the agent is compiled: the version you
  give, or the latest one. The agent keeps that version for the whole run.
- It rejects the agent before it runs if the workflow or the version does not
  exist.
- It passes the LLM's arguments as the workflow input, and nothing else.
- It adds four companion tools to the agent once: `get_workflow_status`,
  `wait_for_workflow`, `cancel_workflow` and `retry_workflow`. The agent cannot
  have its own tools with these names.

### A call waits briefly, then returns a handle

A call starts the workflow and waits up to `sync_wait_seconds` (server default
10). If the workflow ends in that time, the LLM gets the result at once:
`{"workflowId": ..., "status": "COMPLETED", "output": {...}}`. If not, the LLM
gets a handle, `{"workflowId": ..., "status": "RUNNING"}`, and continues.

The LLM decides what to do with a handle. It can do other work first, check
with `get_workflow_status`, wait with `wait_for_workflow` (default 300 seconds a
call, longer if the LLM asks), or stop the workflow with `cancel_workflow`. The
server only waits; it does not plan. Set `sync_wait_seconds` to how long the
workflow usually takes: a short workflow then returns its result in the same
call, and `0` always returns a handle.

The companion tools act only on workflows that this agent execution started.
They return an error for any other workflow ID.

### The agent waits for the workflows it started

- If the LLM tries to end while a workflow it started still runs, the agent
  reminds it, up to two times, to wait for or cancel the workflow.
- After that, the server waits for every started workflow before the agent
  ends. Each workflow's result is in the agent output under `startedWorkflows`.
- If the agent is stopped from outside (terminated, stopped by its token or
  time limit, a guardrail failure, or a failure of the agent), the server
  terminates the workflows it started that still run.

Waits have no cap of their own. Give a long workflow its own `timeoutSeconds`,
or give the agent a time limit: waits stop at the agent's time limit.

### Failed workflows are retried from the failed task

When a started workflow fails or times out, the server retries it from the
failed task. The steps that completed do not run again, and the workflow ID
stays the same. The default is 2 retries, 2 seconds apart with linear backoff.
Set `retry_count=0` to turn this off, or change it with `retry_count=` and
`retry_delay_seconds=`. A terminated workflow is not retried.

While retries remain, the LLM sees the workflow as `RUNNING`. When they are used
up, the LLM gets the failure reason and can call `retry_workflow` to retry once
more. Make the workflow safe to run a failed step again, as for any retried
task.

### Tokens and server version

LLM calls inside a started workflow count toward the agent's token limit. The
started workflow is not a sub-workflow of the agent and needs no worker. Needs a
server with workflow tools. See
[`123_workflow_tool.py`](../../../examples/agents/123_workflow_tool.py).

## Reliability and approval

Use `retry_count`, `retry_delay_seconds`, `timeout_seconds`, and an idempotency
key appropriate to the external system. Mark destructive operations with
`approval_required=True` or model them with `human_tool`. A tool may accept
`ToolContext` for execution ID, session state, and resolved credentials.

## Expected result and failures

A successful tool appears as a named task in the agent execution. A task that
remains `SCHEDULED` has no compatible worker polling; a failed credential lookup
must be fixed in the server credential store rather than by adding a secret to
the prompt.

## Next steps

Continue with [guardrails](guardrails.md), [streaming and approval](streaming-hitl.md),
or [security](../../security.md).
