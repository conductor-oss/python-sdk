# Python SDK for Conductor

[![CI](https://github.com/conductor-oss/python-sdk/actions/workflows/pull_request.yml/badge.svg)](https://github.com/conductor-oss/python-sdk/actions/workflows/pull_request.yml)
[![PyPI](https://img.shields.io/pypi/v/conductor-python.svg)](https://pypi.org/project/conductor-python/)
[![Python Versions](https://img.shields.io/pypi/pyversions/conductor-python.svg)](https://pypi.org/project/conductor-python/)
[![License](https://img.shields.io/pypi/l/conductor-python.svg)](LICENSE)

**Durable agent orchestration for Python.** Write an agent as plain Python, and [Conductor](https://github.com/conductor-oss/conductor) runs it so it finishes. Every model call and tool call is a saved, retryable step, so a crash, a deploy, or a three-week wait for human approval resumes the run instead of starting it over.

```python
from conductor.ai.agents import Agent, AgentRuntime, tool


@tool
def get_weather(city: str) -> str:
    """Get the current weather for a city."""
    return f"72°F and sunny in {city}"


agent = Agent(
    name="weather",
    model="openai/gpt-4o-mini",
    instructions="Answer concisely.",
    tools=[get_weather],
)

if __name__ == "__main__":
    with AgentRuntime() as runtime:
        result = runtime.run(agent, "What's the weather in Seattle?")
        result.print_result()
```

Conductor compiles this agent into a **durable workflow**. The server calls the model, `get_weather` runs in your process as a Conductor task, and you can inspect every step's input, output, and retries in the Conductor UI. The same SDK builds the [workflows and workers](#workflow-and-worker-quickstart) that run alongside your agents.

Conductor is open-source durable execution for workflows, microservices, and AI agents. It was created at Netflix, is free under Apache 2.0, and is maintained by [Orkes](https://orkes.io) and the community.

**Already have a LangGraph or LangChain agent?** 

Keep it. Pass the compiled graph to `AgentRuntime` and it runs as a durable, persistent Conductor execution: nodes, model calls, and tool calls become saved, retryable steps, and the state lives on the Conductor server instead of in your process. Kill the worker mid-run, start it again, and the run picks up where it left off. See [Coming from LangGraph or LangChain](#coming-from-langgraph-or-langchain) and the [46 LangGraph samples](examples/agents/langgraph/README.md).

**Coming from Temporal?** You get the same durable execution without replay. There are no determinism rules and no patch markers, and model calls, MCP tools, and human approval are built-in tasks rather than activities you write. See [Coming from Temporal](#coming-from-temporal).

**[Run your first agent](#ai-agent-quickstart)** · **[Orchestrate agents](#agent-orchestration-on-both-levels)** · **[Bring your framework agent](#framework-bridges)** · **[Use Developer Cloud](https://developer.orkescloud.com/)**

**Get involved:** [⭐ Star Conductor OSS](https://github.com/conductor-oss/conductor) · [Choose a Conductor OSS contribution](https://github.com/conductor-oss/conductor/contribute) · [Contribution guide](https://github.com/conductor-oss/conductor/blob/main/CONTRIBUTING.md)

**Using an AI coding agent?** Load [Conductor Skills](https://github.com/conductor-oss/conductor-skills) so it can create, run, and operate Conductor agents and workflows:

```shell
npm install -g @conductor-oss/conductor-skills && conductor-skills --all
```

## Choose your path

| I want to… | Start here |
|---|---|
| Build a durable agent with tools and human approval | [Run an AI agent example](#ai-agent-quickstart) |
| Orchestrate several agents with handoffs, pipelines, parallel fan-out, or plan-and-execute | [Agent orchestration, on both levels](#agent-orchestration-on-both-levels) |
| Keep my LangGraph or LangChain agent and make it durable and persistent | [Coming from LangGraph or LangChain](#coming-from-langgraph-or-langchain) |
| See how this differs from Temporal | [Coming from Temporal](#coming-from-temporal) |
| Make my Google ADK, OpenAI Agents, Claude Agent SDK, or Strands agent durable | [Use framework bridges](#framework-bridges) |
| Deploy agents and serve them in production | [Deploy and serve](#deploy-and-serve) |
| Build a durable workflow and Python worker | [Run the core hello-world example](#workflow-and-worker-quickstart) |
| Browse all examples | [Agent examples](examples/agents/README.md) · [Core examples](docs/examples.md) |
| Navigate the SDK documentation | [AI agent guide](docs/agents/README.md) · [Documentation hub](docs/README.md) |

## Choose your Conductor server

Agents and workflows run on a Conductor server, and this SDK connects your Python code to it. Use the hosted Developer Edition by default, or run Conductor locally when you need a self-managed development environment.

### Recommended: Orkes Developer Edition

[Orkes Developer Edition](https://developer.orkescloud.com/) is the default hosted option, free and with nothing to install. Create an application and access key in the Developer Edition UI, then configure this SDK with its API endpoint. Keep the key and secret out of source control.

```shell
export CONDUCTOR_SERVER_URL=https://developer.orkescloud.com/api
export CONDUCTOR_AUTH_KEY=<your-key-id>
export CONDUCTOR_AUTH_SECRET=<your-key-secret>
```

For another hosted or self-managed remote cluster, use that cluster's `/api` URL and its application credentials instead. See [server setup](docs/server-setup.md) for details.

### Local alternative: Conductor CLI

The CLI is the preferred local-server path. Install the CLI, start the server, then point the SDK at its API endpoint.

```shell
npm install -g @conductor-oss/conductor-cli
conductor server start
conductor server status
export CONDUCTOR_SERVER_URL=http://localhost:8080/api
```

Building agents? The server calls the model, so export your provider key (for example `OPENAI_API_KEY`) in the same shell before `conductor server start`.

### Docker fallback

Use Docker when you need a containerized local server instead of the CLI:

```shell
docker run --rm -p 8080:8080 -p 1234:5000 conductoross/conductor:latest
export CONDUCTOR_SERVER_URL=http://localhost:8080/api
```

The Docker server UI is available at [http://localhost:1234](http://localhost:1234). See [server setup](docs/server-setup.md) for full local, remote, and authentication guidance.

## Why Conductor?

| | |
|---|---|
| **Durable by default** | Every model call, tool call, and task is a saved step. After a crash, deploy, or restart, the run resumes from its last completed step instead of starting over. |
| **Agent orchestration on both levels** | A model orchestrates tools inside an agent. Handoffs, pipelines, parallel fan-out, routers, swarms, and plan-and-execute orchestrate the agents around it. Both run as durable workflows. |
| **Waits cost nothing** | A human approval, timer, or external signal can wait for days or months. The run sits in storage and holds no application threads. |
| **Tools are distributed tasks** | Each `@tool` call is a Conductor task with its own retries and timeouts. Scale tool workers independently of the agents that call them. |
| **Plans that survive restarts** | Define the agent graph in Python or let an LLM plan it at runtime. Conductor executes each plan as a durable sub-workflow, not a transient in-process loop. |
| **Bring your framework** | Keep your Google ADK, LangChain, LangGraph, OpenAI Agents, Claude Agent SDK, or Strands agent. The SDK runs it as a durable, inspectable execution. |
| **See every run** | Inspect each step's input, output, timing, and retries in the UI or API. Pause, resume, retry, or terminate any run. |
| **Open source, no lock-in** | Apache 2.0, created at Netflix. Run against self-hosted Conductor OSS or a hosted Orkes cluster. |

See the maintained [planner-context example](examples/agents/115_plan_execute_planner_context.py) for a durable plan-and-execute graph, or start with the [agent examples](examples/agents/README.md).

### Coming from LangGraph or LangChain

Keep the graph you already built. The SDK compiles it into a Conductor workflow, and the Conductor server, not your process, owns the run. Your agent becomes durable and persistent without changing how you author it.

**Fragment**; the [ReAct-with-tools sample](examples/agents/langgraph/02_react_with_tools.py) is the complete version:

```python
graph = create_agent(ChatOpenAI(model="gpt-4o-mini"), tools=[calculate, count_words], name="react_tools_agent")

result = runtime.run(graph, "What is sqrt(256) + 2**10?")  # your graph, unchanged
```

On its own, LangGraph persists state through a checkpointer. Durability needs one plus a thread ID, the in-memory checkpointers lose their state on restart, and a failed run resumes when something invokes the graph again with the same thread ID. On Conductor:

- **The server owns the run.** Each node, model call, and tool call is a saved step on the Conductor server. If the worker process dies, start it again. The server hands it the stalled step and the run continues, with no resume code. See [crash and resume](examples/agents/langgraph/46_crash_and_resume.py).
- **The server enforces retries and timeouts** on every step, and tools run as workers that you scale by adding processes.
- **Human approval waits as long as it needs.** A node marked `@human_task` becomes a Conductor `HUMAN` task, and the run sits in storage until someone answers. See [human in the loop](examples/agents/langgraph/22_human_in_the_loop.py).
- **You can see the run.** The Conductor UI shows each step's input, output, timing, and retries.

Graphs without a checkpointer compile step by step: a `create_agent` graph becomes a loop of server-side model calls and tool tasks, and a custom `StateGraph` becomes a task per node, with a node's model call lifted into its own server-side step. A graph that carries its own checkpointer runs as a single Conductor task, which keeps its thread memory working.

From a clone of this repository:

```shell
pip install 'conductor-python[langchain,langgraph]'
cd examples/agents/langgraph
python 02_react_with_tools.py
```

Expected outcome: the sample prints the agent's answer and an execution ID. The samples build a `ChatOpenAI` model, so set `OPENAI_API_KEY` in your shell and configure an OpenAI provider on the server. The [46 LangGraph samples](examples/agents/langgraph/README.md) cover ReAct agents, custom [`StateGraph`](examples/agents/langgraph/04_simple_stategraph.py) pipelines, [subgraphs](examples/agents/langgraph/21_subgraph.py), [supervisors](examples/agents/langgraph/25_supervisor.py), and more. Continue with the [LangGraph](docs/agents/frameworks/langgraph.md) and [LangChain](docs/agents/frameworks/langchain.md) guides.

### Coming from Temporal

Temporal and Conductor both save every completed step and resume a run after a crash. They differ in how they resume, and in what you write to build an agent.

- **No replay, so no determinism rules.** Temporal replays workflow code against its Event History, so that code must be deterministic and model calls belong in Activities. Conductor advances each run from its saved state instead of re-executing your code against a history. Agent and tool code is ordinary Python, with no sandbox and no restricted imports.
- **Model calls are built in.** The LLM call, MCP tool calls, HTTP calls, and human approval are tasks the server runs. You write no activity code for them, and provider keys stay on the server.
- **Agents are a first-class API.** `Agent(...)` gives you the loop, tools, guardrails, handoffs, human approval, and nine multi-agent strategies out of the box.
- **Deploy without patch markers.** Workflow definitions are versioned, and a run in flight finishes on the version it started with.
- **The run is a graph you can read and operate.** The Conductor UI shows the steps that ran, with each one's input, output, and retries. Pause, resume, retry, or terminate any run.
- **A plan can be data.** An LLM can write the plan at runtime, and Conductor runs it as a durable sub-workflow.

One thing stays the same: tool calls are delivered at least once, like Activities, so keep their side effects idempotent.

## Requirements and compatibility

- Python 3.10+
- A running OSS or Orkes Conductor server selected in [Choose your Conductor server](#choose-your-conductor-server)
- For agents, an LLM provider configured on that server
- Docker when using the Docker local-server option
- Node.js and Java only when running a local server with the Conductor CLI; see the [Conductor prerequisites](https://github.com/conductor-oss/conductor#get-running-in-60-seconds)

The CI workflows are the source of truth for the server versions exercised by this SDK. See the [agent E2E matrix](.github/workflows/agent-e2e.yml) for its pinned server version.

## Install the SDK

```shell
python3 -m venv conductor-env
source conductor-env/bin/activate  # Windows: conductor-env\Scripts\activate
```

### AI agents

Install the complete Conductor agent surface, including supported framework bridges:

```shell
pip install 'conductor-python[agents]'
```

### Workflows and workers

The base package includes the workflow, task, worker, metadata, scheduler, and metrics clients:

```shell
pip install conductor-python
```

### Modules

| Package or extra | Use it for |
|---|---|
| `conductor-python[agents]` | Durable Conductor agents, tools, guardrails, handoffs, and all supported framework bridges |
| `conductor-python` | Workflow, task, worker, metadata, scheduler, and metrics clients |
| `conductor-python[langchain-anthropic]` | LangChain Anthropic model integration (`ChatAnthropic`) |
| `conductor-python[adk]` | Google ADK bridge |
| `conductor-python[langchain]` | LangChain bridge |
| `conductor-python[langgraph]` | LangGraph bridge |
| `conductor-python[openai-agents]` | OpenAI Agents bridge |
| `conductor-python[claude]` | Claude Agent SDK bridge |
| `conductor-python[strands]` | Strands Agents bridge |

## AI agent quickstart

Use this path when your agent needs LLM reasoning, tools, guardrails, handoffs, or human approval. Select a [server](#choose-your-conductor-server) first. The server calls the model, so the provider credential belongs there: for a local server, set it in the server environment before starting it; for Developer Edition, configure the provider integration in the hosted cluster. The [agent getting-started guide](docs/agents/getting-started.md) covers both paths.

From a clone of this repository, run the maintained basic-agent example:

```shell
export CONDUCTOR_AGENT_LLM_MODEL=openai/gpt-4o-mini
cd examples/agents
python 01_basic_agent.py
```

Expected outcome: the example prints the model response with its token usage and an execution ID. Open that execution in the Conductor UI to see each model call as a saved step. Set `CONDUCTOR_AGENT_LLM_MODEL` to any `provider/model` your server has a provider for.

To write your own, start from the agent at the top of this page. Keep the `if __name__ == "__main__":` guard, because the runtime starts tool workers in separate processes that import your module again. Continue with the [AI agent guide](docs/agents/README.md), [tools guide](docs/agents/concepts/tools.md), and [agent examples](examples/agents/README.md).

## Agent orchestration, on both levels

Inside an agent, a model orchestrates tools. Around the agents, a workflow orchestrates them. Conductor runs both durably.

### 1. An agent orchestrates its tools

Each tool call is a Conductor task: saved, retried on failure, and visible in the run. Mark a tool `approval_required=True` and the run pauses in storage until a person decides, whether that takes a minute or a month, then continues from that step.

**Fragment**; the [human-in-the-loop example](examples/agents/09_human_in_the_loop.py) is the complete version:

```python
@tool(approval_required=True)
def transfer_funds(from_acct: str, to_acct: str, amount: float) -> dict:
    """Move money between two accounts."""
    return {"status": "completed", "amount": amount}


handle = runtime.start(agent, "Transfer $500 from ACC-789 to ACC-456.")
for event in handle.stream():
    if event.type == EventType.WAITING:
        handle.approve()  # or handle.reject("Over the daily limit")
    elif event.type == EventType.DONE:
        print(event.output)
```

A tool can be a Python function (`@tool`), an HTTP endpoint (`http_tool`), an MCP server (`mcp_tool`), an OpenAPI spec (`api_tool`), a person (`human_tool`), another agent (`agent_tool`), or a `@worker_task` worker you already run. See the [tools guide](docs/agents/concepts/tools.md), [guardrails](docs/agents/concepts/guardrails.md), and the [HTTP and MCP tools](examples/agents/04_http_and_mcp_tools.py) and [existing workers](examples/agents/14_existing_workers.py) examples.

### 2. Agents and workflows orchestrate agents

Compose agents the way you compose functions. A strategy decides who runs next, and Conductor runs the whole graph durably, so every specialist's steps are saved and visible in the execution history.

**Fragment**; the [sequential pipeline](examples/agents/06_sequential_pipeline.py) and [handoffs](examples/agents/05_handoffs.py) examples are the complete versions:

```python
pipeline = researcher >> writer >> editor  # each output feeds the next agent

support = Agent(
    name="support",
    model="openai/gpt-4o-mini",
    instructions="Route each request to the right specialist.",
    agents=[billing, technical, sales],
    strategy=Strategy.HANDOFF,  # the model picks the specialist
)
```

| Strategy | Who runs next |
|---|---|
| `SEQUENTIAL` or `>>` | Agents run in order. Each output is the next agent's input. |
| `PARALLEL` | Every agent runs at once on the same input, and the results are joined. |
| `HANDOFF` | The parent agent's model picks a specialist. |
| `ROUTER` | A dedicated router picks a specialist for each request. |
| `SWARM` | Agents transfer control to each other until the task is done. |
| `ROUND_ROBIN`, `RANDOM`, `MANUAL` | A multi-turn discussion in fixed rotation, in random order, or with a person picking each speaker. |
| `PLAN_EXECUTE` | A planner writes a typed plan. Conductor runs it as a durable sub-workflow and can replan. |

Once deployed, an agent is also a step in any Conductor workflow. The server exposes it as an `AGENT` task that a workflow can fan out, gate behind a human approval, or mix with every other task type; see [a workflow orchestrates agents](https://github.com/conductor-oss/conductor#2-a-workflow-orchestrates-agents). Continue with the [multi-agent guide](docs/agents/concepts/multi-agent.md) and the [parallel](examples/agents/07_parallel_agents.py), [router](examples/agents/08_router_agent.py), and [swarm](examples/agents/17_swarm_orchestration.py) examples.

### Framework bridges

Keep using the Python agent framework your team already knows. Pass the agent or graph you already built to `AgentRuntime`, and Conductor runs it as a durable, inspectable execution.

The SDK bridges native [Google ADK](docs/agents/frameworks/google-adk.md), [LangChain](docs/agents/frameworks/langchain.md), [LangGraph](docs/agents/frameworks/langgraph.md), [OpenAI Agents](docs/agents/frameworks/openai.md), [Claude Agent SDK](docs/agents/frameworks/claude-agent-sdk.md), and [Strands Agents](docs/agents/frameworks/strands.md) agents into durable Conductor agents. For LangGraph and LangChain, start at [Coming from LangGraph or LangChain](#coming-from-langgraph-or-langchain). Runnable samples: [LangGraph](examples/agents/langgraph/README.md) · [Google ADK](examples/agents/adk/README.md) · [OpenAI Agents](examples/agents/openai/README.md) · [Strands Agents](examples/agents/strands/README.md).

### Deploy and serve

`runtime.run()` is the local quickstart. In production, register the agent once and serve its tools from long-lived worker processes.

**Fragment**; see [agent runtime modes](docs/agents/concepts/deploy-serve-run.md):

```python
runtime.deploy(agent)  # CI/CD: compile and register; nothing executes
runtime.serve(agent)   # worker service: start tool workers and block
```

Start more `serve()` processes to add tool capacity. A run outlives the worker that started it, and `runtime.resume(execution_id, agent)` reattaches workers to a run already in flight. Deployed agents can also run on a [schedule](docs/agents/concepts/scheduling.md). See [deployment and scaling](docs/deployment-scaling.md).

## Workflow and worker quickstart

Agents are one kind of durable execution. The same SDK defines workflows and the Python workers behind them, and the two meet: agents call your existing workers as tools, and workflows call deployed agents as steps.

With a server selected above, this maintained example registers a workflow, starts a Python worker, executes the workflow, and prints its result.

```shell
cd examples/helloworld
python helloworld.py
```

Expected outcome: the workflow finishes with `COMPLETED` and prints its greeting output. For worker patterns, workflow definitions, and testing, continue with the [core examples catalog](docs/examples.md), [worker guide](docs/workers.md), and [workflow guide](docs/workflows.md).

Prefer no agent code? Build the loop in the workflow itself with the native LLM, MCP, and vector task types. See the [agentic workflow](examples/agentic_workflow.py) and [RAG workflow](examples/rag_workflow.py) examples.

## Common tasks

| Need | Start with |
|---|---|
| Build Python Conductor agents | [Agent concepts](docs/agents/concepts/agents.md) |
| Add tools and human approval | [Agent tools](docs/agents/concepts/tools.md) · [streaming and approval](docs/agents/concepts/streaming-hitl.md) |
| Orchestrate multiple agents | [Multi-agent strategies](docs/agents/concepts/multi-agent.md) · [termination](docs/agents/concepts/termination.md) |
| Constrain and validate agent output | [Guardrails](docs/agents/concepts/guardrails.md) · [structured output](docs/agents/concepts/structured-output.md) |
| Use another agent framework | [Google ADK](docs/agents/frameworks/google-adk.md) · [LangChain](docs/agents/frameworks/langchain.md) · [LangGraph](docs/agents/frameworks/langgraph.md) · [OpenAI Agents](docs/agents/frameworks/openai.md) · [Claude Agent SDK](docs/agents/frameworks/claude-agent-sdk.md) · [Strands Agents](docs/agents/frameworks/strands.md) |
| Deploy, serve, and run Conductor agents | [Agent runtime modes](docs/agents/concepts/deploy-serve-run.md) · [scheduling](docs/agents/concepts/scheduling.md) |
| Implement and scale Python workers | [Workers guide](docs/workers.md) · [reliability](docs/reliability.md) |
| Define and evolve workflows | [Workflows guide](docs/workflows.md) · [lifecycle/versioning](docs/workflow-lifecycle.md) |
| Upload/download workflow-scoped files | [Python compatibility](docs/compatibility.md#workflow-scoped-files) |
| Test workflows and workers | [Workflow testing](docs/workflow-testing.md) |
| Expose worker metrics | [Observability](docs/observability.md) |
| Host Python workers in an application | [FastAPI worker example](examples/fastapi_worker_service.py) · [deployment/scaling](docs/deployment-scaling.md) |
| Manage schedules and events | [Schedules/events guide](docs/schedules-events.md) |
| Find typed clients and API references | [Core API map](docs/api-map.md) |

## Troubleshooting

| Symptom | Check |
|---|---|
| Connection refused | The server is healthy at `http://localhost:8080/health`; `CONDUCTOR_SERVER_URL` ends in `/api`. |
| Task remains `SCHEDULED` | A worker is polling the exact task type and has enough worker capacity. |
| Authentication failure | `CONDUCTOR_AUTH_KEY` and `CONDUCTOR_AUTH_SECRET` are set for the target server. |
| Conductor agent cannot call a model | The server, not only the Python process, has a valid LLM provider credential, and the model name matches a provider configured there. |
| `RuntimeError` about starting a new process | The runtime is created under `if __name__ == "__main__":`. Tool workers start in separate processes that import your module again. |

## Support and project policies

**Contribute upstream:** [Choose a Conductor OSS contribution](https://github.com/conductor-oss/conductor/contribute) · [Read the Conductor OSS contribution guide](https://github.com/conductor-oss/conductor/blob/main/CONTRIBUTING.md)

- [SDK issues](https://github.com/conductor-oss/python-sdk/issues) for Python SDK bugs and feature requests
- [Conductor server issues](https://github.com/conductor-oss/conductor/issues) for OSS server behavior
- [Conductor Code of Conduct](https://github.com/conductor-oss/conductor/blob/main/CODE_OF_CONDUCT.md) for community expectations and conduct reporting
- [Conductor security policy](https://github.com/conductor-oss/conductor/security/policy) for private vulnerability reporting
- [Conductor Slack](https://join.slack.com/t/orkes-conductor/shared_invite/zt-4gilmdmpj-Fu_PxACC60BG4ctur8OeDg) and the [Orkes Community Forum](https://community.orkes.io/) for questions

## License

Apache 2.0. See [LICENSE](LICENSE).
