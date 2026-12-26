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

## Human approval

[`36_human_in_the_loop.py`](./36_human_in_the_loop.py) has no ADK counterpart. The agent uses
Strands' `HumanInTheLoop`, and Conductor waits in a `HUMAN` task until someone approves or rejects
the refund, in the terminal or in the Conductor UI. Runs as passthrough.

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
