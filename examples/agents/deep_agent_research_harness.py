"""Deep agent — research agent harnesses and compare them with ours.

Same harness and tools as deep_agent_research_neocloud.py (the server's
web_search and web_fetch, a file workspace). The task is different:
survey the agent harness SDKs that exist today, profile the main ones, and say
which of their ideas fit the Conductor agent harness and which do not.

Requirements: as for deep_agent_research_neocloud.py.
"""

from pathlib import Path

from conductor.ai.agents import Agent, AgentRuntime, EventType
from conductor.ai.agents.deep import deep_agent, export_run, list_run_files, read_run_file
from deep_agent_research_neocloud import web_fetch, web_search
from settings import settings

MAX_FRAMEWORKS = 8

OUR_HARNESS = """
Our harness is the Conductor agent harness (conductor-oss: the Conductor orchestration
server plus its SDKs; deep_agent() in the python-sdk).
- Where it is used: enterprises that already run Conductor for durable business workflows
  and microservice orchestration, with workers in several languages, and that want agents
  to run inside that same platform: long-running, durable, observable in the same UI,
  retried and audited like any other workflow, next to existing non-agent tasks.
- Shape: an agent compiles to a workflow. The ReAct loop runs on the server, which makes
  the LLM call (providers are pluggable) and rebuilds the conversation from the executed
  tasks. Every turn, tool call and result is a stored task, so a run survives restarts and
  can be inspected or replayed.
- Tools are workflow tasks: Python @tool functions run as workers; HTTP, MCP and other
  system tasks run on the server; tool calls in one turn run in parallel. Sub-agents are
  tools backed by sub-workflows; a swarm strategy hands control between peer agents.
  Human approval, guardrails, memory, scheduling and event streaming are workflow features.
- The deep agent layer adds a plan the model keeps (write_todos), a file workspace shared
  with sub-agents, and the rule that long material goes to files and the model gets a
  preview.
- Principle: agent instructions say what, not how; the harness supplies the plan, the
  workspace and the sub-agent mechanics.
"""

TASK = (
    "Research the 'agent harness' as a design pattern and how we should apply it. An "
    "agent harness is the scaffolding around a model that turns it into an agent that "
    "gets long tasks done: the loop, context management, a plan the model keeps, a file "
    "workspace, sub-agents, tools, verification, and the rules for what goes into the "
    "model's context. Find out: (1) where the pattern comes from and how the people who "
    "coined it describe it (for example Anthropic's writing on Claude Code and building "
    "agents, LangChain's deepagents, the OpenWorker harness SDK by Andrew Ng, OpenAI's "
    "Codex and agent harnesses, and anyone else who writes about harness engineering); "
    "(2) what components make up the pattern and what each one is for; (3) which "
    "products implement the pattern (for example the Claude Agent SDK and Claude Code, "
    "deepagents, OpenWorker, Codex CLI, OpenHands, Goose) and which only offer an agent "
    "framework or a durable runtime without being a harness (for example the OpenAI "
    "Agents SDK, Google ADK, Microsoft Agent Framework, CrewAI, smolagents, PydanticAI, "
    "Mastra, Temporal, Restate), and what the difference is; (4) how the pattern is used "
    "in practice: what kinds of tasks it is good for and where it is overkill; (5) why "
    "the pattern is taking off now. Andrew Ng and others argue that it became viable "
    "only once model capability crossed a threshold: the model can now carry a plan, "
    "choose tools and work through a long task on its own, so the scaffolding can be "
    "generic instead of a hand-written workflow for each task. Check who says this, "
    "what evidence they give, and what it implies for how much logic should be written "
    "by hand versus left to the model.\n\n"
    "Write a short report for our engineering team, who may not know the term. Open "
    "with a one-paragraph definition of an agent harness and a short 'why now' section "
    "on the model-capability argument. Then give a table of every "
    "product you looked at, classed as harness, agent framework or durable runtime, with "
    "one line on why. Only then go on to: the components of the pattern and what each is "
    "for; how to apply the pattern in our scenario, described below (which components we "
    "already have, which we should add and how they would fit, which we should leave "
    "alone and why); and what our scenario lets us do that the others cannot. Stay at "
    "the level of positioning and components; no API or implementation detail. Cite a "
    "source for every claim about another product or author.\n\n"
    "Our harness:\n" + OUR_HARNESS
)

framework_profiler = Agent(
    name="framework_profiler",
    model=settings.llm_model,
    instructions=(
        "You research one product or one author's writing on agent harnesses for an "
        "engineering team that is collecting ideas, not evaluating APIs. Read the "
        "documentation, posts and source where you can. Write to profile.md what it says "
        "an agent harness is, what scenario it is built for, which harness components it "
        "has and which of them are its notable ideas, with the source URL for every fact. "
        "Stay high level; no API or implementation detail."
    ),
    tools=[web_search, web_fetch],
    metadata={"description": "Researches one agent SDK or harness and writes a sourced profile."},
)

agent = deep_agent(
    name="harness_research_lead",
    model=settings.llm_model,
    instructions=(
        "You are a senior engineer doing a technology survey. First list the sources, "
        "products and authors that matter for this topic in candidates.md with a line on "
        f"each. Then use framework_profiler for the {MAX_FRAMEWORKS} most relevant ones. "
        "Write the findings and the recommendations to report.md with sources."
    ),
    # The lead gets web_fetch too: the built-in search returns short snippets, so a list
    # page has to be opened to build the candidate list instead of searched for piecemeal.
    tools=[web_search, web_fetch],
    subagents=[framework_profiler],
    max_turns=80,
)


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        handle = runtime.start(agent, TASK)
        print(f"Started: {handle.execution_id}\n")

        for event in handle.stream():
            if event.type == EventType.TOOL_CALL:
                print(f"  [tool_call] {event.tool_name}({str(event.args)[:100]})")
            elif event.type == EventType.TOOL_RESULT:
                print(f"  [tool_result] {event.tool_name} -> {str(event.result)[:160]}")
            elif event.type == EventType.DONE:
                print(f"\nDone: {event.output}")

        print("\nWorkspace files:")
        for path, entry in list_run_files(handle.execution_id).items():
            print(f"  /{path}  {entry.size} bytes  written by {entry.owner[:8]}")

        out = Path("workspace") / f"harness-research-{handle.execution_id}"
        export_run(handle.execution_id, out)
        print(f"\nExported the workspace to {out.resolve()}")
        try:
            print("--- /report.md ---")
            print(read_run_file(handle.execution_id, "/report.md"))
        except FileNotFoundError:
            print("(no report.md)")
