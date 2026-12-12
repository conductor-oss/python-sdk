"""Suite 27: the execution's token count, for every agent shape.

Every agent loop runs a server-side token check (``AGENT_TOKEN_CHECK``) at the
end of each turn. The check reports the token usage of the whole execution:
every ``LLM_CHAT_COMPLETE`` task in the root workflow and in all its
sub-workflows, at any depth.

For each agent shape, the tests check the count three ways:
  - the test walks the execution tree itself and adds up the LLM tasks;
  - ``GET /api/agent/executions/{id}/full`` returns the same total;
  - each token check reports the LLM usage that finished before it ran.

A check counts only when some agent in the tree has a token limit, so each
root gets a limit that no test reaches.

No mocks. Real server, real LLM.
"""

import os

import pytest
import requests

from conductor.ai.agents import Agent, Strategy, agent_tool, tool
from conductor.ai.agents.handoff import OnTextMention
from conductor.ai.agents.termination import TokenUsageTermination

pytestmark = [pytest.mark.e2e]

MODEL = os.environ.get("CONDUCTOR_AGENT_LLM_MODEL", "openai/gpt-4o-mini")
TIMEOUT = 180
# High enough that no test stops on it; it only makes the checks count.
UNREACHED_LIMIT = 100_000_000


@tool
def note(text: str) -> str:
    """Write a short note and return it."""
    return f"noted:{text}"


# ── Helpers ─────────────────────────────────────────────────────────────


def _base_url():
    base = os.environ.get("CONDUCTOR_SERVER_URL", "http://localhost:8080/api")
    return base.rstrip("/").replace("/api", "")


def _get_workflow(workflow_id):
    resp = requests.get(f"{_base_url()}/api/workflow/{workflow_id}", timeout=10)
    resp.raise_for_status()
    return resp.json()


def _tree_tasks(workflow_id, seen=None):
    """Every task of a workflow and of all its sub-workflows, at any depth."""
    seen = set() if seen is None else seen
    if workflow_id in seen:
        return []
    seen.add(workflow_id)
    tasks = []
    for task in _get_workflow(workflow_id).get("tasks", []):
        tasks.append(task)
        sub_id = task.get("subWorkflowId") or (task.get("outputData") or {}).get("subWorkflowId")
        if sub_id:
            tasks.extend(_tree_tasks(sub_id, seen))
    return tasks


def _llm_total(task):
    """Total tokens of one LLM task, as the server counts them."""
    out = task.get("outputData") or {}
    prompt = int(out.get("promptTokens") or 0)
    completion = int(out.get("completionTokens") or 0)
    used = int(out.get("tokenUsed") or 0)
    return used if used > 0 else prompt + completion


def _check_count(tasks):
    """Compare every token check with the LLM tasks that finished around it."""
    llm = [t for t in tasks if t.get("taskType") == "LLM_CHAT_COMPLETE"]
    checks = [t for t in tasks if t.get("taskType") == "AGENT_TOKEN_CHECK"]
    for check in checks:
        reported = (check.get("outputData") or {}).get("token_usage", {}).get("total_tokens")
        start, end = check.get("startTime", 0), check.get("endTime", 0)
        # An LLM task in a parallel branch can finish while the check reads,
        # so the count is between the usage finished at its start and at its end.
        low = sum(_llm_total(t) for t in llm if 0 < t.get("endTime", 0) <= start)
        high = sum(_llm_total(t) for t in llm if 0 < t.get("endTime", 0) <= end)
        assert reported is not None, f"check {check['referenceTaskName']} has no token_usage"
        assert low <= reported <= high, (
            f"check {check['referenceTaskName']} reported {reported}, "
            f"LLM usage finished before it: {low}..{high}"
        )
    return checks


# ── Agent shapes ────────────────────────────────────────────────────────


def _worker(name, model):
    return Agent(
        name=name,
        model=model,
        max_turns=3,
        instructions="Call the note tool once with a one-word note, then answer in one sentence.",
        tools=[note],
    )


def _plain(name, model, text="Answer in one short sentence."):
    return Agent(name=name, model=model, max_turns=2, instructions=text)


SHAPES = {
    "single_with_tools": lambda m: _worker("e2e_s27_single", m),
    "agent_tool": lambda m: Agent(
        name="e2e_s27_agent_tool",
        model=m,
        max_turns=3,
        instructions="Call the e2e_s27_at_child tool once, then answer in one sentence.",
        tools=[agent_tool(_worker("e2e_s27_at_child", m))],
    ),
    "hybrid": lambda m: Agent(
        name="e2e_s27_hybrid",
        model=m,
        max_turns=3,
        instructions="Call the note tool once, then answer in one sentence.",
        tools=[note],
        agents=[_plain("e2e_s27_hybrid_helper", m)],
    ),
    "handoff": lambda m: Agent(
        name="e2e_s27_handoff",
        model=m,
        strategy=Strategy.HANDOFF,
        agents=[_worker("e2e_s27_handoff_a", m), _plain("e2e_s27_handoff_b", m)],
    ),
    "sequential": lambda m: Agent(
        name="e2e_s27_sequential",
        model=m,
        strategy=Strategy.SEQUENTIAL,
        agents=[_worker("e2e_s27_seq_a", m), _plain("e2e_s27_seq_b", m)],
    ),
    "parallel": lambda m: Agent(
        name="e2e_s27_parallel",
        model=m,
        strategy=Strategy.PARALLEL,
        agents=[_worker("e2e_s27_par_a", m), _worker("e2e_s27_par_b", m)],
    ),
    "round_robin": lambda m: Agent(
        name="e2e_s27_round_robin",
        model=m,
        strategy=Strategy.ROUND_ROBIN,
        max_turns=3,
        agents=[_plain("e2e_s27_rr_a", m), _plain("e2e_s27_rr_b", m)],
    ),
    "swarm": lambda m: Agent(
        name="e2e_s27_swarm",
        model=m,
        strategy=Strategy.SWARM,
        max_turns=3,
        agents=[
            _plain("e2e_s27_sw_a", m, "Answer in one short sentence, then say GOTO_B."),
            _plain("e2e_s27_sw_b", m),
        ],
        handoffs=[OnTextMention(text="GOTO_B", target="e2e_s27_sw_b")],
    ),
    "plan_execute": lambda m: Agent(
        name="e2e_s27_plan_execute",
        model=m,
        strategy=Strategy.PLAN_EXECUTE,
        tools=[note],
        planner=Agent(
            name="e2e_s27_planner",
            model=m,
            max_turns=3,
            instructions=(
                "Produce a JSON plan inside a ```json fence with exactly one step "
                "that calls the ``note`` tool with text='hello'. Use this shape:\n"
                '```json\n{"steps": [{"tool": "note", "args": {"text": "hello"}}]}\n```'
            ),
        ),
        fallback=_worker("e2e_s27_fallback", m),
        fallback_max_turns=3,
    ),
}


@pytest.mark.timeout(400)
class TestSuite27TokenCount:
    """The execution's token count is the same everywhere it is read."""

    @pytest.mark.parametrize("shape", list(SHAPES))
    def test_count_matches_the_llm_tasks(self, runtime, model, shape):
        agent = SHAPES[shape](model)
        agent.termination = TokenUsageTermination(max_total_tokens=UNREACHED_LIMIT)
        result = runtime.run(agent, "Say something about the sea.", timeout=TIMEOUT)
        diag = f"shape={shape} status={result.status} execution_id={result.execution_id}"
        assert result.status in ("COMPLETED", "FAILED", "TERMINATED"), diag

        tasks = _tree_tasks(result.execution_id)
        total = sum(_llm_total(t) for t in tasks if t.get("taskType") == "LLM_CHAT_COMPLETE")
        assert total > 0, f"No LLM usage found. {diag}"

        full = requests.get(
            f"{_base_url()}/api/agent/executions/{result.execution_id}/full", timeout=10
        ).json()
        assert full["aggregateTokenUsage"]["totalTokens"] == total, (
            f"Aggregate {full['aggregateTokenUsage']} != tree sum {total}. {diag}"
        )

        checks = _check_count(tasks)
        if shape != "plan_execute":
            # A plan-execute run whose planner has no tools and whose plan
            # succeeds has no agent loop, so no check runs.
            assert checks, f"No token check ran. {diag}"
        print(f"\n[{shape}] total={total} checks={len(checks)}")
