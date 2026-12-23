"""Tests for the agent harness: plan tool, file tools, and the entry point."""

import pytest

from conductor.ai.agents import Agent
from conductor.ai.agents.harness import (
    DEFAULT_INSTRUCTIONS,
    SUBAGENT_INSTRUCTIONS,
    TODOS_KEY,
    agent_harness,
    edit_file,
    ls,
    read_file,
    stored_todos,
    write_file,
    write_todos,
)
from conductor.ai.agents import harness_files, harness_lineage
from conductor.ai.agents.tool import ToolContext, get_tool_def, tool
from tests.unit.resources import fake_conductor
from tests.unit.resources.fake_conductor import conductor, server  # noqa: F401 (fixtures)


@pytest.fixture
def workspace(conductor):
    """The file tools on the fake server. On it, sub-1 is a sub-agent of exec-1."""
    return conductor


def ctx(execution_id="exec-1", state=None, agent_name="t"):
    return ToolContext(
        execution_id=execution_id,
        agent_name=agent_name,
        state=state if state is not None else {},
    )


# ── write_todos ─────────────────────────────────────────────────────────


def test_write_todos_stores_the_plan_in_state():
    c = ctx()
    out = write_todos.__wrapped__(
        todos=[
            {"content": "Look up Beijing", "status": "completed"},
            {"content": "Look up Shanghai", "status": "in_progress"},
            {"content": "Write the report", "status": "pending"},
        ],
        context=c,
    )
    # Stored as an object so a later write replaces it; the server appends
    # list-valued updates instead of replacing them.
    assert c.state[TODOS_KEY] == {"items": out["todos"]}
    assert stored_todos(c.state) == out["todos"]
    assert out["summary"] == "1/3 completed"
    assert [t["status"] for t in out["todos"]] == ["completed", "in_progress", "pending"]


def test_write_todos_rejects_bad_status_and_empty_content():
    # Returned, not raised: a failed task would be retried and count toward the circuit breaker.
    out = write_todos.__wrapped__(todos=[{"content": "x", "status": "done"}], context=ctx())
    assert "status" in out["error"]
    out = write_todos.__wrapped__(todos=[{"content": "  ", "status": "pending"}], context=ctx())
    assert "content" in out["error"]


def test_write_todos_defaults_status_to_pending():
    out = write_todos.__wrapped__(todos=[{"content": "x"}], context=ctx())
    assert out["todos"][0]["status"] == "pending"
    assert "next" not in out


def test_stored_todos_handles_missing_or_malformed_state():
    assert stored_todos(None) is None
    assert stored_todos({}) is None
    assert stored_todos({TODOS_KEY: ["not", "an", "object"]}) is None
    assert stored_todos({TODOS_KEY: {"items": [{"content": "x", "status": "pending"}]}}) == [
        {"content": "x", "status": "pending"}
    ]


def test_write_todos_tells_the_model_when_to_stop():
    c = ctx()
    plan = [{"content": "a", "status": "completed"}, {"content": "b", "status": "in_progress"}]
    out = write_todos.__wrapped__(todos=plan, context=c)
    assert "next" not in out
    out = write_todos.__wrapped__(todos=plan, context=c)
    assert out["next"].startswith("The plan is unchanged")
    out = write_todos.__wrapped__(
        todos=[{"content": "a", "status": "completed"}, {"content": "b", "status": "completed"}],
        context=c,
    )
    assert out["next"].startswith("All steps are completed")


def test_write_todos_schema_spells_out_the_item_fields():
    schema = get_tool_def(write_todos).input_schema
    todos = schema["properties"]["todos"]
    assert todos["type"] == "array"
    item = todos["items"]
    assert item["required"] == ["content", "status"]
    assert item["properties"]["status"]["enum"] == ["pending", "in_progress", "completed"]
    assert "context" not in schema["properties"]


# ── file tools ──────────────────────────────────────────────────────────


def test_file_tools_round_trip(workspace):
    c = ctx()
    assert (
        write_file.__wrapped__(path="/notes/a.md", content="one\ntwo\nthree\n", context=c)["bytes"]
        == 14
    )

    got = read_file.__wrapped__(path="notes/a.md", context=c)
    assert got["content"] == "one\ntwo\nthree"
    assert got["total_lines"] == 3

    got = read_file.__wrapped__(path="notes/a.md", offset=1, limit=1, context=c)
    assert got["content"] == "two"
    assert got["returned_lines"] == 1

    assert (
        edit_file.__wrapped__(path="notes/a.md", old_string="two", new_string="2", context=c)[
            "replacements"
        ]
        == 1
    )
    assert read_file.__wrapped__(path="notes/a.md", context=c)["content"] == "one\n2\nthree"

    listing = ls.__wrapped__(path="/", context=c)
    assert [(e["name"], e["type"]) for e in listing["entries"]] == [("notes", "dir")]
    listing = ls.__wrapped__(path="notes", context=c)
    assert listing["entries"][0]["name"] == "a.md"
    assert listing["entries"][0]["size"] == 12


def test_edit_file_requires_a_unique_match(workspace):
    c = ctx()
    write_file.__wrapped__(path="x.txt", content="a b a", context=c)
    out = edit_file.__wrapped__(path="x.txt", old_string="a", new_string="z", context=c)
    assert out["replacements"] == 0 and "2 times" in out["error"]
    out = edit_file.__wrapped__(
        path="x.txt", old_string="a", new_string="z", replace_all=True, context=c
    )
    assert out["replacements"] == 2
    assert read_file.__wrapped__(path="x.txt", context=c)["content"] == "z b z"


def test_a_write_cut_off_at_the_output_limit_is_reported(workspace):
    c = ctx()
    out = write_file.__wrapped__(path="report.md", content=None, context=c)
    assert "output token limit" in out["error"] and out["path"] == "/report.md"
    assert not workspace.records

    write_file.__wrapped__(path="x.txt", content="a", context=c)
    out = edit_file.__wrapped__(path="x.txt", old_string="a", new_string=None, context=c)
    assert out["replacements"] == 0 and "output token limit" in out["error"]
    assert read_file.__wrapped__(path="x.txt", context=c)["content"] == "a"


def test_a_retry_does_not_apply_an_edit_the_attempt_before_it_stored(workspace):
    def task(task_id, retried_task_id=""):
        return ToolContext(execution_id="exec-1", agent_name="t", task_id=task_id, retried_task_id=retried_task_id)

    write_file.__wrapped__(path="list.md", content="intro\n## End", context=task("w1"))
    edit = dict(path="list.md", old_string="## End", new_string="- item\n## End")
    assert edit_file.__wrapped__(**edit, context=task("e1"))["replacements"] == 1

    # Conductor retries a timed-out task as a new task that names the attempt before it.
    assert edit_file.__wrapped__(**edit, context=task("e2", retried_task_id="e1"))["note"] == "already applied"
    assert read_file.__wrapped__(path="list.md", context=ctx())["content"].count("- item") == 1


def test_missing_file_is_reported_not_raised(workspace):
    c = ctx()
    assert read_file.__wrapped__(path="nope.txt", context=c)["error"] == "no such file"
    assert (
        edit_file.__wrapped__(path="nope.txt", old_string="a", new_string="b", context=c)["error"]
        == "no such file"
    )
    assert ls.__wrapped__(path="nope", context=c)["error"] == "no such directory"


def test_paths_cannot_escape_the_workspace(workspace, caplog):
    c = ctx()
    assert "outside" in write_file.__wrapped__(path="../escape.txt", content="x", context=c)["error"]
    assert "outside" in read_file.__wrapped__(path="/notes/../../escape.txt", context=c)["error"]
    assert "outside" in ls.__wrapped__(path="../..", context=c)["error"]
    # Returned refusals leave no failed task, so each one is logged with its execution.
    refusals = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Refused ")]
    assert [m.split()[1] for m in refusals] == ["harness_write_file", "harness_read_file", "harness_ls"]
    assert c.execution_id in refusals[0]
    assert not workspace.records


def test_runs_get_separate_file_trees(workspace):
    write_file.__wrapped__(path="r.md", content="one", context=ctx("exec-1"))
    write_file.__wrapped__(path="r.md", content="two", context=ctx("exec-2"))
    assert read_file.__wrapped__(path="r.md", context=ctx("exec-1"))["content"] == "one"
    assert read_file.__wrapped__(path="r.md", context=ctx("exec-2"))["content"] == "two"


def test_a_call_without_an_execution_is_refused(workspace):
    with pytest.raises(ValueError, match="running execution"):
        write_file.__wrapped__(path="r.md", content="x", context=None)


def test_subagent_relative_paths_resolve_to_its_own_directory(workspace):
    sub = ctx(agent_name="analyst", execution_id="sub-1")
    out = write_file.__wrapped__(path="notes.md", content="x", context=sub)
    assert out["path"] == "/subagents/analyst-sub-1/notes.md"
    # The run's root execution owns the file.
    assert [r["workflowId"] for r in workspace.records.values()] == ["exec-1"]
    assert ls.__wrapped__(context=sub)["entries"][0]["name"] == "notes.md"


def test_subagent_reads_anywhere_but_writes_only_at_home(workspace):
    write_file.__wrapped__(path="/brief.md", content="brief", context=ctx())
    sub = ctx(agent_name="analyst", execution_id="sub-1")
    assert read_file.__wrapped__(path="/brief.md", context=sub)["content"] == "brief"
    assert "own directory" in write_file.__wrapped__(path="/report.md", content="x", context=sub)["error"]
    out = edit_file.__wrapped__(path="/brief.md", old_string="b", new_string="c", context=sub)
    assert "own directory" in out["error"] and out["replacements"] == 0


def test_top_level_agent_sees_subagent_files(workspace):
    sub = ctx(agent_name="analyst", execution_id="sub-1")
    write_file.__wrapped__(path="result.md", content="r", context=sub)
    parent = ctx()
    listing = ls.__wrapped__(path="/subagents", context=parent)
    assert listing["entries"] == [{"name": "analyst-sub-1", "type": "dir", "size": 0}]
    got = read_file.__wrapped__(path="/subagents/analyst-sub-1/result.md", context=parent)
    assert got["content"] == "r"


def test_top_level_agent_cannot_change_a_subagent_directory(workspace):
    sub = ctx(agent_name="analyst", execution_id="sub-1")
    path = write_file.__wrapped__(path="tests.py", content="assert True", context=sub)["path"]
    parent = ctx()
    assert "belongs to a sub-agent" in write_file.__wrapped__(path=path, content="", context=parent)["error"]
    out = edit_file.__wrapped__(path=path, old_string="True", new_string="1", context=parent)
    assert "belongs to a sub-agent" in out["error"]
    assert read_file.__wrapped__(path=path, context=parent)["content"] == "assert True"


def test_export_files_copies_the_workspace_layout(workspace, tmp_path):
    c = ctx()
    write_file.__wrapped__(path="/src/m.py", content="x = 1", context=c)
    write_file.__wrapped__(path="/notes.md", content="n", context=c)
    out = tmp_path / "export"
    assert harness_files.export_files(c, out, prefix="/src") == ["src/m.py"]
    assert (out / "src" / "m.py").read_text() == "x = 1"
    assert not (out / "notes.md").exists()


def test_read_file_refuses_a_negative_offset_or_an_empty_limit(workspace):
    write_file.__wrapped__(path="r.md", content="a\nb", context=ctx())
    assert "offset" in read_file.__wrapped__(path="r.md", offset=-1, context=ctx())["error"]
    assert "limit" in read_file.__wrapped__(path="r.md", limit=0, context=ctx())["error"]
    out = edit_file.__wrapped__(path="r.md", old_string="", new_string="x", context=ctx())
    assert out["error"] == "old_string is empty" and out["replacements"] == 0


# ── the parent chain ────────────────────────────────────────────────


def test_ancestors_walk_the_parent_chain_once(conductor):
    found = harness_lineage._lineage
    assert found.ancestors("sub-a-1") == ("sub-a", "root")
    assert found.ancestors("sub-a-1") == ("sub-a", "root")
    assert found.ancestors("sub-a") == ("root",)
    assert found.ancestors("root") == ()
    # Each workflow is read once; the walk caches every level it passes.
    assert conductor.workflow_gets_by_id == {"sub-a-1": 1, "sub-a": 1, "root": 1}
    assert conductor.workflow_gets_with_tasks == 0


def test_a_failed_parent_lookup_raises_and_is_not_cached(conductor):
    conductor.fail_status = 500
    with pytest.raises(Exception, match="500"):
        harness_lineage.ancestors("sub-1")
    conductor.fail_status = None
    assert harness_lineage.ancestors("sub-1") == ("exec-1",)


def test_an_unknown_writer_has_no_ancestors_but_other_errors_raise(conductor):
    assert harness_lineage.ancestors_if_known("export") == ()
    conductor.fail_status = 500
    with pytest.raises(Exception, match="500"):
        harness_lineage.ancestors_if_known("sub-1")


def test_a_cycle_in_the_parent_chain_raises(conductor, monkeypatch):
    monkeypatch.setitem(fake_conductor.PARENTS, "loop-a", "loop-b")
    monkeypatch.setitem(fake_conductor.PARENTS, "loop-b", "loop-a")
    with pytest.raises(ValueError, match="cycle"):
        harness_lineage.ancestors("loop-a")


# ── agent_harness ──────────────────────────────────────────────────────────


def names(agent):
    return [get_tool_def(t).name for t in agent.tools]


def test_agent_harness_assembles_tools_and_prompt():
    from conductor.ai.agents import tool

    @tool
    def user_tool(x: str) -> dict:
        """A user tool."""
        return {"x": x}

    helper = Agent(name="helper", model="m", instructions="Help.")
    agent = agent_harness(
        name="lead",
        model="m",
        instructions="Do the task.",
        tools=[user_tool],
        subagents=[helper],
        approval=["harness_write_file"],
    )

    assert isinstance(agent, Agent)
    assert names(agent) == [
        "harness_write_todos",
        "harness_ls",
        "harness_read_file",
        "harness_write_file",
        "harness_edit_file",
        "user_tool",
        "helper",
    ]
    assert agent.max_turns == 50
    assert agent.instructions.startswith(DEFAULT_INSTRUCTIONS)
    assert "Do the task." in agent.instructions

    by_name = {get_tool_def(t).name: get_tool_def(t) for t in agent.tools}
    assert by_name["harness_write_file"].approval_required is True
    assert by_name["harness_write_file"].func is not None
    assert by_name["harness_edit_file"].approval_required is False
    assert by_name["helper"].tool_type == "agent_tool"

    # The caller's sub-agent is left unchanged; the harness wires a copy.
    assert helper.tools in (None, [])
    assert helper.instructions == "Help."
    wired = by_name["helper"].config["agent"]
    assert wired is not helper
    assert wired.instructions.startswith("Help.")
    assert wired.instructions.endswith(SUBAGENT_INSTRUCTIONS)
    assert "Today is" in wired.instructions
    assert "Give the source of each claim" in wired.instructions
    # The copy shares the workspace but not the plan, and approval applies to it.
    sub_tools = {get_tool_def(t).name: get_tool_def(t) for t in wired.tools}
    assert "harness_write_todos" not in sub_tools
    file_tools = {"harness_ls", "harness_read_file", "harness_write_file", "harness_edit_file"}
    assert file_tools <= set(sub_tools)
    assert sub_tools["harness_write_file"].approval_required is True


def test_approval_covers_the_plan_tool_and_refuses_an_unknown_name():
    helper = Agent(name="helper", model="m", instructions="Help.")
    agent = agent_harness(name="lead", model="m", subagents=[helper], approval=["harness_write_todos"])
    by_name = {get_tool_def(t).name: get_tool_def(t) for t in agent.tools}
    assert by_name["harness_write_todos"].approval_required is True

    with pytest.raises(ValueError, match="write_file"):
        agent_harness(name="lead", model="m", approval=["write_file"])

    # A tool only a sub-agent has is a valid name, and approval applies to the sub-agent's copy.
    @tool
    def only_here(x: str) -> dict:
        """Only the sub-agent has this tool."""
        return {"x": x}

    worker = Agent(name="worker", model="m", instructions="Work.", tools=[only_here])
    agent = agent_harness(name="lead", model="m", subagents=[worker], approval=["only_here"])
    wired = {get_tool_def(t).name: get_tool_def(t) for t in agent.tools}["worker"].config["agent"]
    assert {get_tool_def(t).name: get_tool_def(t) for t in wired.tools}["only_here"].approval_required is True


def test_agent_harness_leaves_the_environment_alone(monkeypatch):
    import os

    before = dict(os.environ)
    analyst = Agent(name="analyst", model="m", instructions="x")
    agent_harness(name="a", model="m", subagents=[analyst])
    assert dict(os.environ) == before


def test_agent_harness_applies_approval_to_user_tools():
    from conductor.ai.agents import tool

    @tool
    def send_email(to: str) -> dict:
        """Send."""
        return {"to": to}

    agent = agent_harness(name="a", model="m", tools=[send_email], approval=["send_email"])
    td = {get_tool_def(t).name: get_tool_def(t) for t in agent.tools}["send_email"]
    assert td.approval_required is True


def test_agent_harness_without_instructions_uses_the_default_prompt_and_date():
    agent = agent_harness(name="a", model="m")
    assert agent.instructions.startswith(DEFAULT_INSTRUCTIONS)
    assert "Today is" in agent.instructions
    assert "Give the source of each claim" in agent.instructions
    assert "## Your task" not in agent.instructions
    assert names(agent) == [
        "harness_write_todos",
        "harness_ls",
        "harness_read_file",
        "harness_write_file",
        "harness_edit_file",
    ]


def test_tool_context_names_the_agent_and_the_task():
    from conductor.ai.agents.runtime._dispatch import make_tool_worker
    from conductor.client.http.models import Task

    @tool
    def whoami(context: ToolContext = None) -> dict:
        """Report the context."""
        return {"agent": context.agent_name, "task": context.task_id, "run": context.execution_id}

    td = get_tool_def(whoami)
    worker = make_tool_worker(td.func, td.name, tool_def=td)
    task = Task(
        task_id="task-9",
        workflow_instance_id="wf-1",
        workflow_type="planner",
        input_data={},
    )

    result = worker(task)

    assert result.status.name == "COMPLETED"
    assert result.output_data == {"agent": "planner", "task": "task-9", "run": "wf-1"}
