# Strands Agents on Conductor

Strands agents running as durable Conductor executions, one feature per folder. A plain agent is
**translated** (the server runs the model loop); anything else runs **passthrough**, unchanged in
a worker. See the [Strands Agents guide](../../../docs/agents/frameworks/strands.md).

| Folder | Strands feature | Runs as | Strands sample |
|---|---|---|---|
| [`01-first-agent`](./01-first-agent/) | `Agent`, system prompt | translated | [01-first-agent](https://github.com/strands-agents/samples/tree/main/python/01-learn/01-first-agent) |
| [`02-tools`](./02-tools/) | `@tool` functions | translated | [02-tools-and-mcp](https://github.com/strands-agents/samples/tree/main/python/01-learn/02-tools-and-mcp) |
| [`03-model-providers`](./03-model-providers/) | Bedrock, Anthropic, OpenAI, LiteLLM, Ollama | translated | [03-model-providers](https://github.com/strands-agents/samples/tree/main/python/01-learn/03-model-providers) |
| [`04-mcp-tools`](./04-mcp-tools/) | `MCPClient` | passthrough | [02-tools-and-mcp](https://github.com/strands-agents/samples/tree/main/python/01-learn/02-tools-and-mcp) |
| [`05-streaming`](./05-streaming/) | `runtime.stream()` events | translated | [04-streaming](https://github.com/strands-agents/samples/tree/main/python/01-learn/04-streaming) |
| [`06-agents-as-tools`](./06-agents-as-tools/) | `Agent.as_tool()` | passthrough | [10-agents-as-tools](https://github.com/strands-agents/samples/tree/main/python/01-learn/10-agents-as-tools) |
| [`07-swarm`](./07-swarm/) | `Swarm` | passthrough | [11-swarm](https://github.com/strands-agents/samples/tree/main/python/01-learn/11-swarm) |
| [`08-graph`](./08-graph/) | `GraphBuilder` | passthrough | [12-graph](https://github.com/strands-agents/samples/tree/main/python/01-learn/12-graph) |
| [`09-hooks`](./09-hooks/) | `HookProvider`, `cancel_tool` | passthrough | [16-hooks-lifecycle](https://github.com/strands-agents/samples/tree/main/python/01-learn/16-hooks-lifecycle) |
| [`10-plugins`](./10-plugins/) | `Plugin`, `@hook`, `@tool` | passthrough | [14-plugins](https://github.com/strands-agents/samples/tree/main/python/01-learn/14-plugins) |
| [`11-conversation-management`](./11-conversation-management/) | `SummarizingConversationManager` | passthrough | [17-conversation-management](https://github.com/strands-agents/samples/tree/main/python/01-learn/17-conversation-management) |
| [`12-structured-output`](./12-structured-output/) | `structured_output_model` | passthrough | [19-structured-output](https://github.com/strands-agents/samples/tree/main/python/01-learn/19-structured-output) |
| [`13-session-management`](./13-session-management/) | `FileSessionManager` with `session_id` | passthrough | [20-session-management](https://github.com/strands-agents/samples/tree/main/python/01-learn/20-session-management) |
| [`14-deploy-and-serve`](./14-deploy-and-serve/) | `serve()`, run by name | translated | |

Not supported yet: Strands interrupts (human-in-the-loop) end the task.

## Running

```shell
pip install 'conductor-python[strands]'
export CONDUCTOR_SERVER_URL=http://localhost:8080/api
python examples/agents/strands/01-first-agent/first_agent.py
```

The examples use the model in `STRANDS_MODEL` (`provider/model_id`, default
`bedrock/global.anthropic.claude-sonnet-4-6`); see [`example_model.py`](./example_model.py).
Translated agents call the model through the Conductor server, so configure that provider
there; passthrough agents call it from the worker.
