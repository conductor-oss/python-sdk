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

An agent that can't be translated is rejected with the reasons. Strands interrupts aren't
supported yet. See the [Strands examples](../../../examples/agents/strands/README.md).

**Expected result:** the agent runs as a durable Conductor-agent execution. **Next:** read
[runtime modes](../concepts/deploy-serve-run.md).
