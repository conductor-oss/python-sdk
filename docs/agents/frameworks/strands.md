# Strands Agents

**Prerequisites:** install `conductor-python[strands]`. Translated agents use the model provider
configured on the Conductor server.

```shell
pip install 'conductor-python[strands]'
```

Pass a named `strands.Agent` to `AgentRuntime.run()`. A plain agent is translated: the server
runs its model loop, and each `@tool` function runs as a Conductor worker. Plain means a supported
model with only `temperature` and `max_tokens` set, a string system prompt, sync `@tool`
functions with JSON arguments, and nothing else attached (hooks, plugins, session manager,
structured output, MCP tools).

```python
agent = Agent(name="researcher", model=BedrockModel(model_id="global.anthropic.claude-sonnet-4-6"),
              system_prompt="You are a research assistant.", tools=[lookup])
with AgentRuntime() as runtime:
    print(runtime.run(agent, "What is durable execution?").output)
```

Any other agent, including a `Swarm` or `Graph`, runs unchanged in a worker. Pass a module-level
function that builds a new agent on every call; it receives `session_id` if it accepts one.

```python
from conductor.ai.agents.frameworks.strands import strands_agent

runtime.run(strands_agent(build_agent, name="researcher"), "...", session_id="user-42")
```

A retry of the worker task runs the whole agent again from the beginning.

An agent that can't be translated is rejected with the reasons. See the [Strands examples](../../../examples/agents/strands/README.md).

## Human approval

When a passthrough agent, `Swarm` or `Graph` stops on a Strands interrupt, the execution waits in a
`HUMAN` task and then resumes the agent where it stopped. Strands' `HumanInTheLoop` works as is:

```python
def build_agent():
    return Agent(name="refunds", model=model, tools=[lookup_order, issue_refund],
                 interventions=[HumanInTheLoop(allowed_tools=["lookup_order"])])

handle = runtime.start(strands_agent(build_agent, name="refunds"), "Refund order ORD-1001")
for event in handle.stream():
    if event.type == EventType.WAITING:
        print(handle.get_status().pending_tool["parameters"]["reason"])
        handle.approve()  # or handle.reject()
```

| Answer | What the interrupt receives |
|---|---|
| `handle.approve()` / `handle.reject()` | `"y"` / `"n"`, for every waiting interrupt. A reject reason isn't passed on |
| `handle.respond({"response": value})` | `value`, for every waiting interrupt |
| `handle.respond({"responses": {id: value}})` | One answer each, by interrupt id or name; the rest are asked again |

- The server must support this; an older one fails the task when the agent stops. Agents deployed
  before a server upgrade need to be deployed again.
- The paused agent, including its conversation, is stored in the execution as JSON.
- If the worker fails after an approval, the retry resumes from the approval and can run the
  approved tool a second time. Make such tools safe to repeat.

**Expected result:** the agent runs as a durable Conductor-agent execution. **Next:** read
[runtime modes](../concepts/deploy-serve-run.md).
