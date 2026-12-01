"""Deep agent — the coding example with high-level instructions only.

Same specification, tools and sub-agents as deep_agent_coding.py, but the main
agent gets a one-line goal instead of a step-by-step procedure. It must plan
the work itself and decide when to use the test writer and the reviewer.

Requirements:
    - The same as deep_agent_coding.py
"""

from pathlib import Path

from conductor.ai.agents import Agent, AgentRuntime, EventType
from conductor.ai.agents.deep import deep_agent, export_run, list_run_files
from deep_agent_coding import SPECIFICATION, run_tests
from settings import settings

test_writer = Agent(
    name="test_writer",
    model=settings.llm_model,
    instructions="You write pytest tests for a specification without seeing the implementation.",
    metadata={"description": "Writes tests for a specification."},
)

code_reviewer = Agent(
    name="code_reviewer",
    model=settings.llm_model,
    instructions="You review code against a specification.",
    metadata={"description": "Reviews code against a specification."},
)

agent = deep_agent(
    name="coding_agent_minimal",
    model=settings.llm_model,
    instructions="You are a software engineer. Deliver working, tested code for the user's request.",
    tools=[run_tests],
    subagents=[test_writer, code_reviewer],
    max_turns=40,
)


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        handle = runtime.start(agent, f"Build this.\n\n{SPECIFICATION}")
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

        out = Path("workspace") / f"coding-minimal-{handle.execution_id}"
        export_run(handle.execution_id, out)
        print(f"\nExported the workspace to {out.resolve()}")
