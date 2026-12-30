"""Tests for the agent harness: plan tool, file tools, and the entry point."""

import pytest

from conductor.ai.agents import Agent
from conductor.ai.agents.harness import (
    COPY_DELEGATION,
    COPY_INSTRUCTIONS,
    DEFAULT_INSTRUCTIONS,
    DELEGATING_INSTRUCTIONS,
    HANDOFF_CHOICE,
    SUBAGENT_DELEGATION,
    SUBAGENT_INSTRUCTIONS,
    TAKEOVER_INSTRUCTIONS,
    TODOS_KEY,
    agent_harness,
    edit_file,
    ls,
    read_file,
    stored_todos,
    write_file,
    write_todos,
)
from conductor.ai.agents import harness_files, harness_handoff, harness_lineage
from conductor.ai.agents.guardrail import RegexGuardrail
from conductor.ai.agents.tool import ToolContext, agent_tool, get_tool_def, tool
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


def test_a_handoff_is_told_apart_from_a_sub_agent(conductor):
    assert harness_lineage.previous("refund") == "desk"  # desk handed off to refund
    assert harness_lineage.previous("billing") == "front"
    assert harness_lineage.previous("desk") is None  # root called desk as a sub-agent
    assert harness_lineage.previous("policy") is None  # refund called policy as a sub-agent
    assert harness_lineage.previous("root") is None
    assert harness_lineage.seat_of("refund") == "desk"
    assert harness_lineage.seat_of("policy") == "policy"
    # The task that started a sub-workflow is read once per execution: refund, billing,
    # desk and policy; root has none.
    harness_lineage.previous("refund")
    assert conductor.task_gets == 4


def test_an_agent_a_handoff_started_works_in_the_place_it_took_over(workspace):
    # desk is root's sub-agent; refund took over from desk, so it writes in desk's directory.
    desk = ctx(agent_name="order_desk", execution_id="desk")
    refund = ctx(agent_name="refund_specialist", execution_id="refund")
    write_file.__wrapped__(path="order.md", content="delivered 2026-12-20", context=desk)
    out = write_file.__wrapped__(path="decision.md", content="refund", context=refund)
    assert out["path"] == "/subagents/order_desk-desk/decision.md"
    assert read_file.__wrapped__(path="order.md", context=refund)["content"] == "delivered 2026-12-20"
    # Like desk, it may not write outside that directory.
    assert "own directory" in write_file.__wrapped__(path="/report.md", content="x", context=refund)["error"]
    # A sub-agent of the agent that took over gets a directory of its own, and sees the seat's files.
    policy = ctx(agent_name="policy_checker", execution_id="policy")
    assert write_file.__wrapped__(path="policy.md", content="30 days", context=policy)["path"] == (
        "/subagents/policy_checker-policy/policy.md"
    )
    got = read_file.__wrapped__(path="/subagents/order_desk-desk/order.md", context=policy)
    assert got["content"] == "delivered 2026-12-20"


def test_a_handoff_from_the_top_level_agent_works_at_the_root(workspace):
    billing = ctx(agent_name="billing", execution_id="billing")
    assert write_file.__wrapped__(path="report.md", content="r", context=billing)["path"] == "/report.md"
    front = ctx(agent_name="front_desk", execution_id="front")
    assert read_file.__wrapped__(path="/report.md", context=front)["content"] == "r"


def test_predecessors_follow_handoffs_back_but_not_to_the_parent(conductor):
    assert harness_lineage.predecessors("closer") == ("desk", "refund")
    assert harness_lineage.predecessors("refund") == ("desk",)
    # desk is root's sub-agent: root called it, it did not hand off.
    assert harness_lineage.predecessors("desk") == ()
    assert harness_lineage.predecessors("policy") == ()


def test_an_agent_that_took_over_reads_the_conversation_in_handoff_md(workspace):
    refund = ctx(agent_name="refund_specialist", execution_id="refund")
    got = read_file.__wrapped__(path="handoff.md", context=refund)
    assert got["path"] == "/subagents/order_desk-desk/handoff.md"
    text = got["content"]
    assert "## order_desk (desk)" in text
    assert "**user**: Order A-1001 arrived broken. Refund?" in text
    assert 'lookup_order({"order_id": "A-1001"})' in text  # internal inputs left out
    assert '**result of lookup_order**: {"delivered": "2026-12-20"}' in text
    assert "order_desk_transfer_to_refund_specialist" in text
    assert "You handle orders." not in text  # instructions are not part of the conversation
    # Paging works as for any file.
    assert read_file.__wrapped__(path="handoff.md", offset=0, limit=2, context=refund)["returned_lines"] == 2


def test_the_conversation_accumulates_along_the_handoff_chain(workspace):
    closer = ctx(agent_name="closer", execution_id="closer")
    text = read_file.__wrapped__(path="handoff.md", context=closer)["content"]
    # Every agent before it in the place, oldest first.
    assert text.index("## order_desk (desk)") < text.index("## refund_specialist (refund)")
    assert "**assistant**: Delivered 8 days ago: refundable." in text
    # refund read its own handoff file; that copy of desk's conversation is left out.
    assert text.count("# Handoff: the conversation before you took over") == 1
    assert "(the handoff file of this agent" in text
    # The state block the server puts before each user message is left out.
    assert "Context:" not in text
    assert text.count("**user**: Order A-1001 arrived broken. Refund?") == 2


def test_handoff_md_is_only_for_an_agent_that_took_over(workspace):
    desk = ctx(agent_name="order_desk", execution_id="desk")
    assert read_file.__wrapped__(path="handoff.md", context=desk)["error"] == "no such file"
    # Another agent's handoff file is not served from a path outside its own directory.
    refund = ctx(agent_name="refund_specialist", execution_id="refund")
    assert read_file.__wrapped__(path="/handoff.md", context=refund)["error"] == "no such file"


def test_handoff_md_is_listed_and_read_only_for_an_agent_that_took_over(workspace):
    refund = ctx(agent_name="refund_specialist", execution_id="refund")
    entries = {e["name"]: e for e in ls.__wrapped__(context=refund)["entries"]}
    assert "read-only" in entries["handoff.md"]["written_by"]
    # Listing does not build the conversations: the size would need them.
    assert not harness_handoff._conversations
    out = write_file.__wrapped__(path="handoff.md", content="notes", context=refund)
    assert "cannot be changed" in out["error"]
    out = edit_file.__wrapped__(path="handoff.md", old_string="Order", new_string="x", context=refund)
    assert "cannot be changed" in out["error"] and out["replacements"] == 0
    # An agent that did not take over may use the name for a file of its own.
    desk = ctx(agent_name="order_desk", execution_id="desk")
    assert "handoff.md" not in {e["name"] for e in ls.__wrapped__(context=desk)["entries"]}
    assert "error" not in write_file.__wrapped__(path="handoff.md", content="mine", context=desk)


def test_the_conversation_cache_keeps_the_newest_few(workspace, monkeypatch):
    monkeypatch.setattr(harness_handoff, "CONVERSATION_CACHE_LIMIT", 2)
    closer = ctx(agent_name="closer", execution_id="closer")
    read_file.__wrapped__(path="handoff.md", context=closer)  # caches desk and refund
    harness_handoff._conversation("billing")
    assert list(harness_handoff._conversations) == ["refund", "billing"]


def test_a_transfer_task_named_otherwise_is_logged(conductor, monkeypatch, caplog):
    # The server names the task that starts a handoff <from>_transfer_<to>
    # (AgentCompiler.compileHybrid). A different name is treated as a sub-agent, with a warning.
    monkeypatch.setitem(fake_conductor.TASK_REFS, "t-refund", "order_desk_transfer_v2_refund_specialist")
    with caplog.at_level("WARNING", logger="conductor.ai.agents.harness_lineage"):
        assert harness_lineage.previous("refund") is None
    assert "looks like a handoff" in caplog.text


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
        "harness_delegate",
    ]
    assert agent.max_turns == 50
    assert agent.instructions.startswith(DELEGATING_INSTRUCTIONS)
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


def wired_subagent(agent, name):
    """The copy of sub-agent *name* that the harness wired into *agent*'s tools."""
    return {get_tool_def(t).name: get_tool_def(t) for t in agent.tools}[name].config["agent"]


def chain(levels):
    """Sub-agents nested *levels* deep: level1 calls level2, and so on."""
    agent = Agent(name=f"level{levels}", model="m", instructions="Work.")
    for level in range(levels - 1, 0, -1):
        agent = Agent(name=f"level{level}", model="m", instructions="Work.", tools=[agent_tool(agent)])
    return agent


def test_a_subagent_of_a_subagent_is_wired_like_a_subagent():
    @tool
    def search(q: str) -> dict:
        """Search."""
        return {"q": q}

    researcher = Agent(name="researcher", model="m", instructions="Research.", tools=[search])
    team_lead = Agent(name="team_lead", model="m", instructions="Lead.", tools=[agent_tool(researcher)])
    agent = agent_harness(name="lead", model="m", subagents=[team_lead], approval=["search"])

    wired_lead = wired_subagent(agent, "team_lead")
    wired_researcher = wired_subagent(wired_lead, "researcher")
    file_tools = {"harness_ls", "harness_read_file", "harness_write_file", "harness_edit_file"}
    for wired in (wired_lead, wired_researcher):
        assert file_tools <= set(names(wired))
        assert "harness_write_todos" not in names(wired)
        assert SUBAGENT_INSTRUCTIONS in wired.instructions
    # Only an agent with sub-agents is told how to delegate.
    assert SUBAGENT_DELEGATION in wired_lead.instructions
    assert SUBAGENT_DELEGATION not in wired_researcher.instructions
    # A tool only the grandchild has is a valid approval name, and approval reaches it.
    assert {get_tool_def(t).name: get_tool_def(t) for t in wired_researcher.tools}["search"].approval_required
    # The caller's agents are left unchanged.
    assert names(team_lead) == ["researcher"]
    assert team_lead.tools[0].config["agent"] is researcher
    assert names(researcher) == ["search"]
    assert researcher.instructions == "Research."


def test_max_depth_limits_how_deep_subagents_nest():
    agent_harness(name="lead", model="m", subagents=[chain(3)])
    with pytest.raises(ValueError, match=r"level4 is nested 4 levels.*max_depth allows 3"):
        agent_harness(name="lead", model="m", subagents=[chain(4)])
    agent_harness(name="lead", model="m", subagents=[chain(4)], max_depth=4)

    agent_harness(name="lead", model="m", subagents=[chain(1)], max_depth=1)
    with pytest.raises(ValueError, match="level2 is nested 2 levels"):
        agent_harness(name="lead", model="m", subagents=[chain(2)], max_depth=1)
    with pytest.raises(ValueError, match="max_depth must be at least 1"):
        agent_harness(name="lead", model="m", max_depth=0)


def tools_by_name(agent):
    return {get_tool_def(t).name: get_tool_def(t) for t in agent.tools}


def test_harness_delegate_hands_work_to_a_copy_with_the_same_tools():
    @tool
    def search(q: str) -> dict:
        """Search."""
        return {"q": q}

    helper = Agent(name="helper", model="m", instructions="Help.")
    agent = agent_harness(
        name="lead",
        model="m",
        instructions="Write the final answer to report.md.",
        tools=[search],
        subagents=[helper],
        approval=["search"],
        max_turns=40,
        delegate=True,
    )
    copy1 = wired_subagent(agent, "harness_delegate")
    assert copy1.name == "lead_delegate_1"
    assert copy1.model == "m"
    assert copy1.max_turns == 40
    # The same tools as the agent, its own plan, the user's sub-agents, and a copy of its own.
    assert names(copy1) == names(agent)
    assert tools_by_name(copy1)["search"].approval_required
    assert wired_subagent(copy1, "helper").instructions.endswith(SUBAGENT_INSTRUCTIONS)
    # A copy writes like a sub-agent and gets the user's instructions as background only.
    assert copy1.instructions.startswith(COPY_INSTRUCTIONS)
    assert SUBAGENT_DELEGATION in copy1.instructions
    assert COPY_DELEGATION in copy1.instructions
    assert "## Background: the main agent's task\nWrite the final answer to report.md." in copy1.instructions
    assert "for you\nis the root" not in copy1.instructions
    assert "Today is" in copy1.instructions
    # The main agent is told about copies too.
    assert COPY_DELEGATION in agent.instructions


def test_copies_nest_down_to_max_depth():
    def copies(agent):
        chain = []
        while "harness_delegate" in names(agent):
            agent = wired_subagent(agent, "harness_delegate")
            chain.append(agent)
        return chain

    assert [c.name for c in copies(agent_harness(name="lead", model="m", delegate=True))] == [
        "lead_delegate_1",
        "lead_delegate_2",
        "lead_delegate_3",
    ]
    deepest = copies(agent_harness(name="lead", model="m", delegate=True))[-1]
    assert "harness_delegate" not in names(deepest)
    assert SUBAGENT_DELEGATION not in deepest.instructions
    assert COPY_DELEGATION not in deepest.instructions
    assert len(copies(agent_harness(name="lead", model="m", max_depth=1, delegate=True))) == 1


def test_a_copy_gets_only_the_subagents_that_fit_below_it():
    # level1 calls level2: the sub-agent takes two levels.
    agent = agent_harness(name="lead", model="m", subagents=[chain(2)], delegate=True)
    copy1 = wired_subagent(agent, "harness_delegate")
    copy2 = wired_subagent(copy1, "harness_delegate")
    copy3 = wired_subagent(copy2, "harness_delegate")
    assert "level1" in names(copy1)  # levels 2 and 3
    assert "level1" not in names(copy2)  # would need levels 3 and 4
    assert "level1" not in names(copy3)
    # copy2 still delegates to copy3, so it is told how.
    assert SUBAGENT_DELEGATION in copy2.instructions


def test_approval_can_name_a_subagent_at_any_level():
    researcher = Agent(name="researcher", model="m", instructions="Research.")
    team_lead = Agent(name="team_lead", model="m", instructions="Lead.", tools=[agent_tool(researcher)])
    agent = agent_harness(
        name="lead", model="m", subagents=[team_lead], approval=["team_lead", "researcher"], delegate=True
    )
    assert tools_by_name(agent)["team_lead"].approval_required
    assert tools_by_name(wired_subagent(agent, "team_lead"))["researcher"].approval_required
    # The copy's sub-agents wait for approval too.
    copy1 = wired_subagent(agent, "harness_delegate")
    assert tools_by_name(copy1)["team_lead"].approval_required


def test_approval_can_name_harness_delegate():
    agent = agent_harness(name="lead", model="m", approval=["harness_delegate"], delegate=True)
    assert tools_by_name(agent)["harness_delegate"].approval_required
    copy1 = wired_subagent(agent, "harness_delegate")
    assert tools_by_name(copy1)["harness_delegate"].approval_required


def test_copies_are_on_by_default_and_can_be_left_out():
    agent = agent_harness(name="lead", model="m")
    assert "harness_delegate" in names(agent)
    assert COPY_DELEGATION in agent.instructions
    without = agent_harness(name="lead", model="m", delegate=False)
    assert "harness_delegate" not in names(without)
    assert COPY_DELEGATION not in without.instructions
    # Without copies, harness_delegate is not a valid approval name.
    with pytest.raises(ValueError, match="harness_delegate"):
        agent_harness(name="lead", model="m", delegate=False, approval=["harness_delegate"])


def test_approval_refuses_an_agent_that_can_be_handed_off_to():
    @tool
    def refund(order: str) -> dict:
        """Refund."""
        return {"order": order}

    billing = Agent(name="billing", model="m", instructions="Bill.", tools=[refund])
    # Approval could guard only the call: a handoff to billing would not wait.
    with pytest.raises(ValueError, match="cannot guard an agent that can be handed off to: billing"):
        agent_harness(name="front", model="m", agents=[billing], approval=["billing"])
    # The same at any level.
    desk = Agent(name="desk", model="m", instructions="Desk.", agents=[billing])
    with pytest.raises(ValueError, match="handed off to: billing"):
        agent_harness(name="lead", model="m", subagents=[desk], approval=["billing"])
    # Approval on the tool billing uses holds whether billing is called or handed off to.
    agent = agent_harness(name="front", model="m", agents=[billing], approval=["refund"])
    assert tools_by_name(agent.agents[0])["refund"].approval_required
    assert tools_by_name(wired_subagent(agent, "billing"))["refund"].approval_required


def test_an_agent_in_agents_can_be_called_and_handed_off_to():
    billing = Agent(name="billing", model="m", instructions="Bill.")
    agent = agent_harness(name="front", model="m", agents=[billing])
    # Handed off to: it takes over the agent's place.
    assert [a.name for a in agent.agents] == ["billing"]
    assert TAKEOVER_INSTRUCTIONS in agent.agents[0].instructions
    # Called: wired like a sub-agent, in a directory of its own.
    called = wired_subagent(agent, "billing")
    assert called.instructions.endswith(SUBAGENT_INSTRUCTIONS)
    assert TAKEOVER_INSTRUCTIONS not in called.instructions
    # The agent is told how to choose; an agent without agents is not.
    assert HANDOFF_CHOICE in agent.instructions
    assert HANDOFF_CHOICE not in agent_harness(name="front", model="m").instructions
    # A copy can call it too, but not hand off to it.
    copy1 = wired_subagent(agent, "harness_delegate")
    assert "billing" in names(copy1)
    assert copy1.agents == []


def test_a_subagent_is_only_called():
    helper = Agent(name="helper", model="m", instructions="Help.")
    agent = agent_harness(name="lead", model="m", subagents=[helper])
    assert "helper" in names(agent)
    assert agent.agents == []
    assert HANDOFF_CHOICE not in agent.instructions
    # Listed in both, it is one tool.
    agent = agent_harness(name="lead", model="m", subagents=[helper], agents=[helper])
    assert names(agent).count("helper") == 1
    assert [a.name for a in agent.agents] == ["helper"]


def test_a_subagent_can_call_the_agents_it_hands_off_to():
    refund = Agent(name="refund", model="m", instructions="Refund.")
    desk = Agent(name="desk", model="m", instructions="Desk.", agents=[refund])
    wired_desk = wired_subagent(agent_harness(name="lead", model="m", subagents=[desk]), "desk")
    assert [a.name for a in wired_desk.agents] == ["refund"]
    assert wired_subagent(wired_desk, "refund").instructions.endswith(SUBAGENT_INSTRUCTIONS)
    assert HANDOFF_CHOICE in wired_desk.instructions
    assert SUBAGENT_DELEGATION in wired_desk.instructions
    # The agent that took over can call the agents it hands off to as well.
    closer = Agent(name="closer", model="m", instructions="Close.")
    billing = Agent(name="billing", model="m", instructions="Bill.", agents=[closer])
    took_over = agent_harness(name="front", model="m", agents=[billing]).agents[0]
    assert "closer" in names(took_over)
    assert HANDOFF_CHOICE in took_over.instructions


def test_an_agent_in_agents_that_does_not_fit_below_is_only_handed_off_to():
    checker = Agent(name="checker", model="m", instructions="Check.")
    billing = Agent(name="billing", model="m", instructions="Bill.", tools=[agent_tool(checker)])
    # Called, billing would be level 1 and checker level 2.
    agent = agent_harness(name="front", model="m", agents=[billing], max_depth=1)
    assert "billing" not in names(agent)
    assert [a.name for a in agent.agents] == ["billing"]
    assert "billing" in names(agent_harness(name="front", model="m", agents=[billing], max_depth=2))


def test_a_handoff_agent_keeps_its_own_settings():
    guard = RegexGuardrail(name="no_card", patterns=[r"\b\d{16}\b"], mode="block")
    billing = Agent(
        name="billing", model="m", instructions="Bill.", guardrails=[guard], temperature=0.0, max_tokens=500
    )
    took_over = agent_harness(name="front", model="m", agents=[billing], max_turns=30).agents[0]
    assert took_over.guardrails == [guard]
    assert took_over.temperature == 0.0
    assert took_over.max_tokens == 500
    # The harness sets what it needs.
    assert took_over.max_turns == 30
    assert "harness_read_file" in names(took_over)
    assert billing.tools in ([], None)  # the caller's agent is left unchanged


def test_only_handoff_is_supported_for_agents():
    closer = Agent(name="closer", model="m", instructions="Close.")
    pipeline = Agent(name="billing", model="m", instructions="Bill.", agents=[closer], strategy="sequential")
    # A handoff agent, a sub-agent and the top-level agent: a fixed flow is a workflow, not a handoff.
    with pytest.raises(ValueError, match="billing has agents with strategy sequential"):
        agent_harness(name="front", model="m", agents=[pipeline])
    with pytest.raises(ValueError, match="billing has agents with strategy sequential"):
        agent_harness(name="front", model="m", subagents=[pipeline])
    with pytest.raises(ValueError, match="front has agents with strategy router"):
        agent_harness(name="front", model="m", agents=[closer], strategy="router")
    # Handoff, the default when an agent has agents, is fine.
    agent_harness(name="front", model="m", agents=[Agent(name="b", model="m", instructions="B.", agents=[closer])])


def test_a_handoff_agent_gets_copies_when_the_agent_has_them():
    billing = Agent(name="billing", model="m", instructions="Bill.")
    took_over = agent_harness(name="front", model="m", agents=[billing], delegate=True).agents[0]
    assert "harness_delegate" in names(took_over)
    assert took_over.instructions.startswith(DELEGATING_INSTRUCTIONS)


def test_an_agent_a_sub_agent_hands_off_to_is_wired_in_its_place():
    @tool
    def refund_policy(days: int) -> dict:
        """Policy."""
        return {"days": days}

    checker = Agent(name="checker", model="m", instructions="Check.", tools=[refund_policy])
    refund = Agent(name="refund", model="m", instructions="Refund.", tools=[agent_tool(checker)])
    desk = Agent(name="desk", model="m", instructions="Desk.", agents=[refund])
    agent = agent_harness(name="lead", model="m", subagents=[desk], approval=["refund_policy"])

    wired_desk = wired_subagent(agent, "desk")
    wired_refund = wired_desk.agents[0]
    assert wired_refund.name == "refund"
    assert {"harness_read_file", "harness_write_file"} <= set(names(wired_refund))
    assert SUBAGENT_INSTRUCTIONS in wired_refund.instructions
    # Its own sub-agent is one level down, wired like any sub-agent.
    wired_checker = wired_subagent(wired_refund, "checker")
    assert SUBAGENT_INSTRUCTIONS in wired_checker.instructions
    assert tools_by_name(wired_checker)["refund_policy"].approval_required
    # The caller's agents are left unchanged.
    assert desk.agents[0] is refund


def test_handoffs_take_over_the_top_level_agent_as_agent_harnesses():
    @tool
    def refund_policy(days: int) -> dict:
        """Policy."""
        return {"days": days}

    checker = Agent(name="checker", model="m", instructions="Check.")
    billing = Agent(
        name="billing", model="", instructions="Decide refunds.", tools=[refund_policy, agent_tool(checker)]
    )
    agent = agent_harness(name="front", model="m", agents=[billing], approval=["refund_policy"], max_turns=30)

    assert [a.name for a in agent.agents] == ["billing"]
    took_over = agent.agents[0]
    # It gets what the top-level agent has: a plan, the file tools and sub-agents.
    assert names(took_over) == [
        "harness_write_todos",
        "harness_ls",
        "harness_read_file",
        "harness_write_file",
        "harness_edit_file",
        "refund_policy",
        "checker",
        "harness_delegate",
    ]
    assert took_over.instructions.startswith(DELEGATING_INSTRUCTIONS)
    assert "## Your task\nDecide refunds." in took_over.instructions
    assert took_over.model == "m"  # the top-level agent's model when it has none
    assert took_over.max_turns == 30
    assert tools_by_name(took_over)["refund_policy"].approval_required
    assert wired_subagent(took_over, "checker").instructions.endswith(SUBAGENT_INSTRUCTIONS)
    # Without agents to hand off to the agent has none.
    assert agent_harness(name="front", model="m").agents == []


def test_only_an_agent_that_takes_over_is_told_to_read_handoff_md():
    refund = Agent(name="refund", model="m", instructions="Refund.")
    desk = Agent(name="desk", model="m", instructions="Desk.", agents=[refund])
    billing = Agent(name="billing", model="m", instructions="Bill.")
    agent = agent_harness(name="lead", model="m", subagents=[desk], agents=[billing])
    wired_desk = wired_subagent(agent, "desk")
    assert TAKEOVER_INSTRUCTIONS in wired_desk.agents[0].instructions
    assert TAKEOVER_INSTRUCTIONS in agent.agents[0].instructions
    assert TAKEOVER_INSTRUCTIONS not in wired_desk.instructions
    assert TAKEOVER_INSTRUCTIONS not in agent.instructions


def test_an_agent_that_takes_over_is_described_by_its_own_instructions():
    refund = Agent(name="refund", model="m", instructions="Decide refunds.")
    desk = Agent(name="desk", model="m", instructions="Desk.", agents=[refund])
    billing = Agent(name="billing", model="m", instructions="Bill.", metadata={"description": "Billing."})
    agent = agent_harness(name="lead", model="m", subagents=[desk], agents=[billing])
    # Not the harness prompt in its instructions: the server shows this in transfer_to_<name>.
    assert wired_subagent(agent, "desk").agents[0].metadata == {"description": "Decide refunds."}
    assert agent.agents[0].metadata == {"description": "Billing."}
    assert refund.metadata in (None, {})  # the caller's agent is left unchanged


def test_an_agent_a_sub_agent_hands_off_to_is_called_only_when_the_call_fits():
    # desk (level 1) hands off to refund, which calls checker: refund taking over is on
    # level 1 and checker on 2; desk calling refund puts refund on 2 and checker on 3.
    checker = Agent(name="checker", model="m", instructions="Check.")
    refund = Agent(name="refund", model="m", instructions="Refund.", tools=[agent_tool(checker)])
    desk = Agent(name="desk", model="m", instructions="Desk.", agents=[refund])
    wired_desk = wired_subagent(agent_harness(name="lead", model="m", subagents=[desk], max_depth=3), "desk")
    assert "refund" in names(wired_desk)
    wired_desk = wired_subagent(agent_harness(name="lead", model="m", subagents=[desk], max_depth=2), "desk")
    assert "refund" not in names(wired_desk)
    assert [a.name for a in wired_desk.agents] == ["refund"]
    # Taking over, refund still calls checker one level down.
    with pytest.raises(ValueError, match="checker is nested 2 levels"):
        agent_harness(name="lead", model="m", subagents=[desk], max_depth=1)


def handoff_chain(length, prefix):
    """Agents that hand off one to the next: prefix1 -> prefix2 -> ... -> prefix<length>."""
    agent = Agent(name=f"{prefix}{length}", model="m", instructions="Work.")
    for i in range(length - 1, 0, -1):
        agent = Agent(name=f"{prefix}{i}", model="m", instructions="Work.", agents=[agent])
    return agent


def test_a_handoff_chain_adds_no_level():
    # Five handoffs, at the top level and under a sub-agent: only calls are limited.
    agent_harness(name="lead", model="m", agents=[handoff_chain(5, "top")])
    desk = Agent(name="desk", model="m", instructions="Desk.", agents=[handoff_chain(5, "step")])
    wired_desk = wired_subagent(agent_harness(name="lead", model="m", subagents=[desk]), "desk")
    took_over = wired_desk.agents[0]
    depth = 0
    while took_over.agents:
        took_over, depth = took_over.agents[0], depth + 1
    assert took_over.name == "step5" and depth == 4


def test_agents_cannot_form_a_cycle():
    a = Agent(name="a", model="m", instructions="A.")
    b = Agent(name="b", model="m", instructions="B.", agents=[a])
    c = Agent(name="c", model="m", instructions="C.", agents=[b])
    a.agents = [c]
    with pytest.raises(ValueError, match="agents form a cycle: a -> c -> b -> a"):
        agent_harness(name="front", model="m", agents=[a])
    # Calls too.
    x = Agent(name="x", model="m", instructions="X.")
    y = Agent(name="y", model="m", instructions="Y.", tools=[agent_tool(x)])
    x.tools = [agent_tool(y)]
    with pytest.raises(ValueError, match="agents form a cycle: x -> y -> x"):
        agent_harness(name="lead", model="m", subagents=[x])


def test_a_copy_keeps_the_agents_settings_but_not_the_top_level_ones():
    from conductor.ai.agents import RegexGuardrail, TokenUsageTermination

    guard = RegexGuardrail(name="no_ssn", patterns=[r"\d{3}-\d{2}-\d{4}"])
    agent = agent_harness(
        name="lead",
        model="m",
        delegate=True,
        guardrails=[guard],
        temperature=0.1,
        max_tokens=1234,
        reasoning_effort="low",
        credentials=["MY_KEY"],
        termination=TokenUsageTermination(max_total_tokens=999),
        metadata={"description": "Lead."},
    )
    copy1 = wired_subagent(agent, "harness_delegate")
    copy2 = wired_subagent(copy1, "harness_delegate")
    for copied in (copy1, copy2):
        # A copy is the harness's own agent: it keeps what the user set for the agent.
        assert copied.guardrails == [guard]
        assert (copied.temperature, copied.max_tokens, copied.reasoning_effort) == (0.1, 1234, "low")
        assert copied.credentials == ["MY_KEY"]
        # Settings for the top-level agent alone go back to their defaults.
        assert copied.termination is None
        assert copied.metadata == {}
        assert copied.agents == []
    # The agent itself is unchanged.
    assert agent.guardrails == [guard] and agent.termination is not None


def test_a_handoff_agent_keeps_its_own_settings_and_its_copies_carry_them():
    from conductor.ai.agents import RegexGuardrail

    lead_guard = RegexGuardrail(name="lead_guard", patterns=["x"])
    own_guard = RegexGuardrail(name="own_guard", patterns=["y"])
    billing = Agent(name="billing", model="m", instructions="Bill.", guardrails=[own_guard], temperature=0.4)
    agent = agent_harness(name="lead", model="m", agents=[billing], delegate=True, guardrails=[lead_guard])
    took_over = agent.agents[0]
    # The user defined it: it keeps its own settings and gets none of the agent's.
    assert took_over.guardrails == [own_guard]
    assert took_over.temperature == 0.4
    # Its copies are the harness's: they carry its settings, not the agent's.
    copied = wired_subagent(took_over, "harness_delegate")
    assert copied.guardrails == [own_guard]
    assert copied.temperature == 0.4
    assert billing.tools in (None, [])  # the user's agent is left unchanged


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
    assert agent.instructions.startswith(DELEGATING_INSTRUCTIONS)
    assert "Today is" in agent.instructions
    assert "Give the source of each claim" in agent.instructions
    assert "## Your task" not in agent.instructions
    assert names(agent) == [
        "harness_write_todos",
        "harness_ls",
        "harness_read_file",
        "harness_write_file",
        "harness_edit_file",
        "harness_delegate",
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


def called_agents(agent, found=None):
    """Every agent wired as an agent tool anywhere below *agent*, by name, with its tool names."""
    found = {} if found is None else found
    for t in agent.tools or []:
        td = get_tool_def(t)
        if td.tool_type == "agent_tool":
            nested = td.config["agent"]
            found.setdefault(nested.name, set()).add(tuple(names(nested)))
            called_agents(nested, found)
    for a in agent.agents or []:
        called_agents(a, found)
    return found


def test_an_agent_has_the_same_tools_wherever_it_is_called():
    # The server keeps one workflow per agent name, so every wiring must match.
    researcher = Agent(name="researcher", model="m", instructions="Research.")
    comparer = Agent(name="comparer", model="m", instructions="Compare.", agents=[researcher])
    helper = Agent(name="helper", model="m", instructions="Help.", tools=[agent_tool(comparer)])
    agent = agent_harness(name="lead", model="m", agents=[comparer], subagents=[helper])
    wirings = called_agents(agent)
    assert wirings["comparer"] == {tuple(names(wired_subagent(agent, "comparer")))}
    assert "researcher" in names(wired_subagent(agent, "comparer"))
    assert all(len(tools) == 1 for tools in wirings.values()), wirings
    # A copy too deep for comparer and the researcher it calls does not get comparer.
    copy2 = wired_subagent(wired_subagent(agent, "harness_delegate"), "harness_delegate")
    assert "comparer" not in names(copy2)
    # An agent tool reached at two levels: comparer under helper (level 2) and under
    # deep -> inner (level 3), where the researcher it calls would be on level 4.
    inner = Agent(name="inner", model="m", instructions="Inner.", tools=[agent_tool(comparer)])
    deep = Agent(name="deep", model="m", instructions="Deep.", tools=[agent_tool(inner)])
    with pytest.raises(ValueError, match="comparer is called at levels where it gets different tools"):
        agent_harness(name="lead", model="m", subagents=[helper, deep], delegate=False)
    agent = agent_harness(name="lead", model="m", subagents=[helper, deep], delegate=False, max_depth=4)
    assert all(len(tools) == 1 for tools in called_agents(agent).values()), called_agents(agent)


def test_the_call_tool_describes_the_agent_like_its_transfer_tool():
    billing = Agent(name="billing", model="m", instructions="Decide refunds.")
    closer = Agent(name="closer", model="m", instructions="Close.", metadata={"description": "Closes cases."})
    agent = agent_harness(name="front", model="m", agents=[billing, closer])
    assert tools_by_name(agent)["billing"].description == "Decide refunds."
    assert agent.agents[0].metadata == {"description": "Decide refunds."}
    assert tools_by_name(agent)["closer"].description == "Closes cases."
    # Without instructions to show, the call tool says what it does.
    from conductor.ai.agents.agent import PromptTemplate

    templated = Agent(name="templated", model="m", instructions=PromptTemplate("t"))
    agent = agent_harness(name="lead", model="m", subagents=[templated])
    assert tools_by_name(agent)["templated"].description.startswith("Delegate a self-contained task")
