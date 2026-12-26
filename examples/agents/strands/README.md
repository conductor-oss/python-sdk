# Strands Agents on Conductor

Strands agents running as durable Conductor executions. A plain agent is
**translated** (the server runs the model loop); anything else runs **passthrough**, unchanged in
a worker. See the [Strands Agents guide](../../../docs/agents/frameworks/strands.md).

## Ports of the ADK examples

Each file matches the [ADK example](../adk/) with the same name: same scenario, tools and (where
it still applies) prompt.

| Example | In ADK | In Strands | Runs as |
|---|---|---|---|
| [`00_hello_world.py`](./00_hello_world.py) | `Agent` | `Agent` | translated |
| [`01_basic_agent.py`](./01_basic_agent.py) | `Agent` | `Agent` | translated |
| [`02_function_tools.py`](./02_function_tools.py) | `FunctionTool` | `@tool` | translated |
| [`03_structured_output.py`](./03_structured_output.py) | `output_schema` | `structured_output_model` | passthrough |
| [`04_sub_agents.py`](./04_sub_agents.py) | `sub_agents` | `Swarm` | passthrough |
| [`05_generation_config.py`](./05_generation_config.py) | `generate_content_config` | model `temperature` | translated |
| [`06_streaming.py`](./06_streaming.py) | `runtime.stream()` | `runtime.stream()` | translated |
| [`07_output_key_state.py`](./07_output_key_state.py) | `output_key` | `Graph` node ids | passthrough |
| [`08_instruction_templating.py`](./08_instruction_templating.py) | `{variable}` in instructions | `str.format()` on the system prompt | translated |
| [`09_multi_tool_agent.py`](./09_multi_tool_agent.py) | several tools | several `@tool` functions | translated |
| [`10_hierarchical_agents.py`](./10_hierarchical_agents.py) | nested `sub_agents` | nested `Agent.as_tool()` | passthrough |
| [`11_sequential_agent.py`](./11_sequential_agent.py) | `SequentialAgent` | `Graph` with one path | passthrough |
| [`12_parallel_agent.py`](./12_parallel_agent.py) | `ParallelAgent` | `Graph` without edges | passthrough |
| [`13_loop_agent.py`](./13_loop_agent.py) | `LoopAgent` | `Graph` with a conditional cycle | passthrough |
| [`14_callbacks.py`](./14_callbacks.py) | `before_tool_callback`, `after_tool_callback` | `BeforeToolCallEvent`, `AfterToolCallEvent` | passthrough |
| [`15_global_instruction.py`](./15_global_instruction.py) | `global_instruction` | shared system prompt prefix | translated |
| [`16_customer_service.py`](./16_customer_service.py) | customer-service sample | `@tool` | translated |
| [`17_financial_advisor.py`](./17_financial_advisor.py) | financial-advisor sample | `Agent.as_tool()` | passthrough |
| [`18_order_processing.py`](./18_order_processing.py) | order-processing sample | `@tool` | translated |
| [`19_supply_chain.py`](./19_supply_chain.py) | supply-chain sample | `Agent.as_tool()` | passthrough |
| [`20_blog_writer.py`](./20_blog_writer.py) | blog-writer sample | `Graph` | passthrough |
| [`21_agent_tool.py`](./21_agent_tool.py) | `AgentTool` | `Agent.as_tool()` | passthrough |
| [`22_transfer_control.py`](./22_transfer_control.py) | `disallow_transfer_to_*` | `Swarm` with a hook on `handoff_to_agent` | passthrough |
| [`23_callbacks.py`](./23_callbacks.py) | `before_model_callback`, `after_model_callback` | `BeforeModelCallEvent`, `AfterModelCallEvent` | passthrough |
| [`24_planner.py`](./24_planner.py) | `BuiltInPlanner` | `Graph` with a planning node | passthrough |
| [`25_camel_security.py`](./25_camel_security.py) | CaMeL security policy | `Graph` inside a `@tool` | passthrough |
| [`26_safety_guardrails.py`](./26_safety_guardrails.py) | reviewer agent | `AfterModelCallEvent` hook | passthrough |
| [`27_security_agent.py`](./27_security_agent.py) | red-team pipeline | `Graph` | passthrough |
| [`28_movie_pipeline.py`](./28_movie_pipeline.py) | short-movie pipeline | `Graph` with full history | passthrough |
| [`29_include_contents.py`](./29_include_contents.py) | `include_contents="none"` | `as_tool(preserve_context=...)` | passthrough |
| [`30_thinking_config.py`](./30_thinking_config.py) | `ThinkingConfig` | adaptive thinking (Claude) or reasoning effort (OpenAI) | passthrough |
| [`31_shared_state.py`](./31_shared_state.py) | `ToolContext.state` | `ToolContext.agent.state` | passthrough |
| [`32_nested_strategies.py`](./32_nested_strategies.py) | `ParallelAgent` in `SequentialAgent` | `Graph` in a `Graph` | passthrough |
| [`33_software_bug_assistant.py`](./33_software_bug_assistant.py) | agent tool and MCP | `as_tool()` and `MCPClient` | passthrough |
| [`34_ml_engineering.py`](./34_ml_engineering.py) | sequential, parallel and loop | nested `Graph`s | passthrough |
| [`35_rag_agent.py`](./35_rag_agent.py) | Conductor vector search | `@tool` with SQLite full-text search | translated |

Things that differ from ADK:

- A `Swarm` or `Graph` runs inside one worker task, so a retry starts it again from the beginning,
  and its output lists every agent's answer. ADK agents become separate server-side steps.
- A graph node sees only the nodes with an edge into it, and starts when any one of those edges is
  satisfied. [`example_graph.py`](./example_graph.py) has the condition that waits for all of them.
- In a `Swarm`, a handoff doesn't end the agent's turn, so a model can hand off repeatedly or to
  several agents at once. [`example_swarm.py`](./example_swarm.py) has the hook that allows one.

## One feature per folder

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
python examples/agents/strands/01_basic_agent.py
python examples/agents/strands/run_all.py 02 11   # several at once; no numbers runs them all
```

The examples use the model in `STRANDS_MODEL` (`provider/model_id`, default
`bedrock/global.anthropic.claude-sonnet-4-6`); see [`example_model.py`](./example_model.py).
Translated agents call the model through the Conductor server, so configure that provider
there; passthrough agents call it from the worker.
