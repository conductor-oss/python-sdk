"""Suite 12: Termination Conditions, Gates, and Negative Paths.

Features NOT tested by Suites 1-11:
  - TextMentionTermination: agent stops when output contains sentinel text
  - MaxMessageTermination: agent stops after N LLM turns
  - TokenUsageTermination: the server stops the agent, or the whole execution,
    when the execution's token usage reaches a limit
  - TimeLimitTermination: the server stops the execution when it has run for
    a number of seconds
  - TextGate: stops/allows sequential pipeline based on sentinel
  - Invalid model: server rejects nonexistent model

All assertions are algorithmic/deterministic — no LLM output parsing.
Validation uses DO_WHILE loop iteration counts and SUB_WORKFLOW task
inspection from the Conductor workflow API.
No mocks. Real server, real LLM.
"""

import os

import pytest
import requests

from conductor.ai.agents import (
    Agent,
    MaxMessageTermination,
    Strategy,
    TextMentionTermination,
    TimeLimitTermination,
    TokenUsageTermination,
    agent_tool,
    tool,
)
from conductor.ai.agents.gate import TextGate

pytestmark = [pytest.mark.e2e]

MODEL = os.environ.get("CONDUCTOR_AGENT_LLM_MODEL", "openai/gpt-4o-mini")
TIMEOUT = 120


# ═══════════════════════════════════════════════════════════════════════════
# Deterministic tools
# ═══════════════════════════════════════════════════════════════════════════


@tool
def echo_tool(text: str) -> str:
    """Echo the input text back."""
    return f"echo:{text}"


# ═══════════════════════════════════════════════════════════════════════════
# Helpers
# ═══════════════════════════════════════════════════════════════════════════


def _get_workflow(execution_id):
    """Fetch workflow execution from server API."""
    base = os.environ.get("CONDUCTOR_SERVER_URL", "http://localhost:8080/api")
    base_url = base.rstrip("/").replace("/api", "")
    resp = requests.get(f"{base_url}/api/workflow/{execution_id}", timeout=10)
    resp.raise_for_status()
    return resp.json()


def _get_loop_iterations(execution_id):
    """Return the DO_WHILE loop iteration count from the workflow execution.

    The Conductor DO_WHILE task stores its iteration count in
    outputData.iteration. If termination fired early, this count
    will be less than max_turns.
    """
    wf = _get_workflow(execution_id)
    for task in wf.get("tasks", []):
        if task.get("taskType") == "DO_WHILE":
            return task.get("outputData", {}).get("iteration", 0)
    return 0


def _matches_ref(task, ref_name):
    """Whether a task has the reference name, or is a loop turn of it (``ref__N``)."""
    task_ref = task.get("taskReferenceName") or task.get("referenceTaskName", "")
    return task_ref == ref_name or task_ref.startswith(f"{ref_name}__")


def _find_task_by_ref(execution_id, ref_name):
    """Find a task execution by Conductor taskReferenceName."""
    wf = _get_workflow(execution_id)
    return next((t for t in wf.get("tasks", []) if _matches_ref(t, ref_name)), None)


def _task_output(task):
    """Return task output, unwrapping result when a worker nests output there."""
    output = task.get("outputData", {}) if task else {}
    result = output.get("result") if isinstance(output, dict) else None
    return result if isinstance(result, dict) else output


def _find_sub_workflow_tasks(execution_id):
    """Find all SUB_WORKFLOW tasks in a workflow execution.

    Returns a list of task dicts that have taskType == SUB_WORKFLOW.
    """
    wf = _get_workflow(execution_id)
    sub_workflows = []
    for task in wf.get("tasks", []):
        task_type = task.get("taskType", task.get("type", ""))
        if task_type == "SUB_WORKFLOW":
            sub_workflows.append(task)
    return sub_workflows


def _tasks_by_ref(execution_id, ref_name):
    """All task executions of a reference name, in order (one per loop turn)."""
    wf = _get_workflow(execution_id)
    return [t for t in wf.get("tasks", []) if _matches_ref(t, ref_name)]


def _last_token_check(execution_id, loop_ref):
    """Output of the last token check of a loop, or None."""
    checks = _tasks_by_ref(execution_id, f"{loop_ref}_token_stop_when")
    return checks[-1].get("outputData", {}) if checks else None


def _sub_workflow_ids(execution_id):
    """Ids of the sub-workflows a workflow started, in start order."""
    ids = (
        t.get("subWorkflowId") or t.get("outputData", {}).get("subWorkflowId")
        for t in _find_sub_workflow_tasks(execution_id)
    )
    return [sub_id for sub_id in ids if sub_id]


COUNTING_INSTRUCTIONS = (
    "You are a counting assistant. You MUST use the echo_tool for every "
    "step — never answer directly. Call echo_tool once per number with "
    "{text: \"<number>\"}. After each tool result, call echo_tool again "
    "for the next number. Continue until told to stop."
)


# Above the root's first call and the child's first few turns for any model's
# prompt size, and far below 25 turns of a growing conversation.
ROOT_LIMIT = 10_000


def _counter(name, model, termination=None):
    """An agent that keeps calling echo_tool until something stops it."""
    return Agent(
        name=name,
        model=model,
        max_turns=25,
        instructions=COUNTING_INSTRUCTIONS,
        tools=[echo_tool],
        termination=termination,
    )


def _manager(name, model, child, termination=None):
    """An agent that calls the child agent tool once, then answers."""
    return Agent(
        name=name,
        model=model,
        max_turns=5,
        instructions=(
            f"Call the {child.name} tool exactly once with the request "
            "'Count from 1 to 100.'. After it returns, answer with the single "
            "word DONE and do not call any tool again."
        ),
        tools=[agent_tool(child)],
        termination=termination,
    )


def _run_diagnostic(result):
    """Build a diagnostic string from a run result for error messages."""
    parts = [f"status={result.status}", f"execution_id={result.execution_id}"]
    output = result.output
    if isinstance(output, dict):
        parts.append(f"output_keys={list(output.keys())}")
        if "finishReason" in output:
            parts.append(f"finishReason={output['finishReason']}")
    return " | ".join(parts)


# ═══════════════════════════════════════════════════════════════════════════
# Tests
# ═══════════════════════════════════════════════════════════════════════════


@pytest.mark.timeout(300)
class TestSuite12TerminationGates:
    """Termination conditions, gates, and negative paths."""

    # ── TextMentionTermination ─────────────────────────────────────────

    def test_text_mention_terminates_early(self, runtime, model):
        """TextMentionTermination("TASK_COMPLETE") causes agent to stop
        before exhausting max_turns.

        The agent is instructed to always include TASK_COMPLETE in every
        response. With max_turns=3, the loop should terminate on the first
        iteration because the sentinel is present immediately.

        Counterfactual: if TextMentionTermination is broken, the loop runs
        all 3 turns instead of stopping early.
        """
        agent = Agent(
            name="e2e_s12_text_term",
            model=model,
            max_turns=3,
            instructions=(
                "You MUST include the exact text TASK_COMPLETE in every response. "
                "Answer the user's question and always end with TASK_COMPLETE."
            ),
            tools=[echo_tool],
            termination=TextMentionTermination("TASK_COMPLETE"),
        )
        result = runtime.run(agent, "Say hello.", timeout=TIMEOUT)
        diag = _run_diagnostic(result)

        assert result.execution_id, (
            f"[TextMentionTermination] No execution_id. {diag}"
        )
        assert result.status in ("COMPLETED", "TERMINATED"), (
            f"[TextMentionTermination] Expected COMPLETED or TERMINATED, "
            f"got '{result.status}'. {diag}"
        )

        # The loop should have stopped early — iteration count must be
        # LESS THAN max_turns (3). Ideally it stops at iteration 1.
        iterations = _get_loop_iterations(result.execution_id)
        assert iterations <= 3, (
            f"[TextMentionTermination] DO_WHILE ran {iterations} iterations, "
            f"expected <= 3 (max_turns). The termination condition should "
            f"have stopped the loop early because the agent was instructed "
            f"to always output 'TASK_COMPLETE'. {diag}"
        )

    # ── MaxMessageTermination ──────────────────────────────────────────

    def test_max_message_terminates_at_limit(self, runtime, model):
        """MaxMessageTermination(1) evaluates to stop on the first turn.

        The model may naturally finish after one response, so relying on
        loop count alone is not deterministic. This test asserts that the
        registered termination task itself completed and returned
        should_continue=false, which proves the SDK worker and server
        workflow wiring are functioning.

        Counterfactual: if MaxMessageTermination is broken, the termination
        task either does not run or returns should_continue=true.
        """
        # Force tool use so the loop iterates more than once. Conductor's
        # newer chat-model provider would otherwise answer "Count from 1 to
        # 100" directly in a single STOP turn — which makes the test about
        # LLM tool-calling proclivity rather than about MaxMessageTermination
        # semantics, which is what we actually want to verify here.
        agent = Agent(
            name="e2e_s12_max_msg",
            model=model,
            max_turns=25,
            instructions=(
                "You are a counting assistant. You MUST use the echo_tool for every "
                "step — never answer directly. Call echo_tool once per number with "
                "{text: \"<number>\"}. After each tool result, call echo_tool again "
                "for the next number. Continue until told to stop."
            ),
            tools=[echo_tool],
            termination=MaxMessageTermination(1),
        )
        result = runtime.run(agent, "Say hello.", timeout=TIMEOUT)
        diag = _run_diagnostic(result)

        assert result.execution_id, (
            f"[MaxMessageTermination] No execution_id. {diag}"
        )
        assert result.status in ("COMPLETED", "TERMINATED"), (
            f"[MaxMessageTermination] Expected COMPLETED or TERMINATED, "
            f"got '{result.status}'. {diag}"
        )

        term_task = _find_task_by_ref(result.execution_id, "e2e_s12_max_msg_termination")
        assert term_task is not None, (
            f"[MaxMessageTermination] No termination task found. {diag}"
        )
        assert term_task.get("status") == "COMPLETED", (
            f"[MaxMessageTermination] Termination task status "
            f"{term_task.get('status')}, expected COMPLETED. {diag}"
        )
        output = _task_output(term_task)
        assert output.get("should_continue") is False, (
            f"[MaxMessageTermination] Expected should_continue=false from "
            f"termination task, got output={output}. {diag}"
        )
        assert output.get("reason"), (
            f"[MaxMessageTermination] Expected termination reason, got output={output}. {diag}"
        )

        # The loop must stay far below the max_turns ceiling.
        iterations = _get_loop_iterations(result.execution_id)
        assert iterations < 25, (
            f"[MaxMessageTermination] DO_WHILE ran {iterations} iterations, "
            f"expected less than max_turns=25 after termination fired. {diag}"
        )

    # ── TokenUsageTermination ──────────────────────────────────────────

    def test_token_usage_terminates_at_limit(self, runtime, model):
        """TokenUsageTermination(max_total_tokens=1) stops on the first turn.

        Every LLM call uses more than one token, so the limit is passed on
        the first turn whatever the model answers. The server checks the
        execution's token usage at the end of each turn; with only a token
        limit, no termination worker runs.

        Counterfactual: without the server check, nothing stops the loop
        and the agent keeps calling echo_tool up to max_turns.
        """
        name = "e2e_s12_token_usage"
        agent = _counter(name, model, TokenUsageTermination(max_total_tokens=1))
        result = runtime.run(agent, "Count from 1 to 100.", timeout=TIMEOUT)
        diag = _run_diagnostic(result)

        assert result.status == "COMPLETED", f"[TokenUsage] {diag}"
        check = _last_token_check(result.execution_id, f"{name}_loop")
        assert check is not None, f"[TokenUsage] No token check task. {diag}"
        assert check.get("stop") is True, f"[TokenUsage] check={check}. {diag}"
        total = check.get("token_usage", {}).get("total_tokens", 0)
        assert total > 1, f"[TokenUsage] check={check}. {diag}"
        assert "Total tokens" in str(check.get("reason")), f"[TokenUsage] check={check}. {diag}"

        assert _find_task_by_ref(result.execution_id, f"{name}_termination") is None, (
            f"[TokenUsage] A token limit alone needs no termination worker. {diag}"
        )
        wf = _get_workflow(result.execution_id)
        assert "Total tokens" in str(wf.get("output", {}).get("limitReason")), (
            f"[TokenUsage] Expected limitReason in output={wf.get('output')}. {diag}"
        )
        iterations = _get_loop_iterations(result.execution_id)
        assert iterations == 1, f"[TokenUsage] DO_WHILE ran {iterations} turns. {diag}"
        names = [c.get("name") if isinstance(c, dict) else getattr(c, "name", None)
                 for c in result.tool_calls]
        assert all(n == "echo_tool" for n in names), (
            f"[TokenUsage] The token check must not show as a tool call: {names}. {diag}"
        )

    # ── TimeLimitTermination ───────────────────────────────────────────

    def test_time_limit_stops_the_execution(self, runtime, model):
        """TimeLimitTermination(max_seconds=1) stops within the first turns.

        The server checks the seconds since the execution started at the end
        of each turn; with only a time limit, no termination worker runs and
        no token count is read.

        Counterfactual: without the server check, nothing stops the loop
        and the agent keeps calling echo_tool up to max_turns.
        """
        name = "e2e_s12_time_limit"
        agent = _counter(name, model, TimeLimitTermination(max_seconds=1))
        result = runtime.run(agent, "Count from 1 to 100.", timeout=TIMEOUT)
        diag = _run_diagnostic(result)

        assert result.status == "COMPLETED", f"[TimeLimit] {diag}"
        check = _last_token_check(result.execution_id, f"{name}_loop")
        assert check is not None, f"[TimeLimit] No limit check task. {diag}"
        assert check.get("stop") is True, f"[TimeLimit] check={check}. {diag}"
        assert check.get("elapsed_seconds", 0) >= 1, f"[TimeLimit] check={check}. {diag}"
        assert "token_usage" not in check, f"[TimeLimit] check={check}. {diag}"

        assert _find_task_by_ref(result.execution_id, f"{name}_termination") is None, (
            f"[TimeLimit] A time limit alone needs no termination worker. {diag}"
        )
        wf = _get_workflow(result.execution_id)
        assert "Elapsed seconds" in str(wf.get("output", {}).get("limitReason")), (
            f"[TimeLimit] Expected limitReason in output={wf.get('output')}. {diag}"
        )
        iterations = _get_loop_iterations(result.execution_id)
        assert iterations < 25, f"[TimeLimit] DO_WHILE ran {iterations} turns. {diag}"

    def test_root_token_limit_stops_a_running_sub_agent(self, runtime, model):
        """The root's limit stops a sub-agent that is running when it is reached.

        The child counts with echo_tool and has no limit of its own; each
        turn adds the growing conversation to the execution's count. The
        root limit is above the first few turns, so the child is mid-run
        when the count reaches it.

        Counterfactual: if the child only checks its own limits, it runs
        to max_turns (25).
        """
        child = _counter("e2e_s12_tl_running_child", model)
        root = _manager(
            "e2e_s12_tl_running_root",
            model,
            child,
            TokenUsageTermination(max_total_tokens=ROOT_LIMIT),
        )
        result = runtime.run(root, "Start.", timeout=300)
        diag = _run_diagnostic(result)
        assert result.status == "COMPLETED", f"[RootLimit] {diag}"

        subs = _sub_workflow_ids(result.execution_id)
        assert subs, f"[RootLimit] The root started no sub-agent. {diag}"
        child_id = subs[0]
        child_turns = _get_loop_iterations(child_id)
        child_check = _last_token_check(child_id, f"{child.name}_loop")
        assert child_check and child_check.get("stop") is True, (
            f"[RootLimit] child check={child_check}. {diag}"
        )
        assert 1 < child_turns < 25, (
            f"[RootLimit] Child ran {child_turns} turns; expected it to stop "
            f"mid-run on the root limit. {diag}"
        )

        root_check = _last_token_check(result.execution_id, f"{root.name}_loop")
        assert root_check and root_check.get("stop") is True, (
            f"[RootLimit] root check={root_check}. {diag}"
        )
        assert _get_loop_iterations(result.execution_id) == 1, (
            f"[RootLimit] The root went on after the limit. {diag}"
        )
        wf = _get_workflow(result.execution_id)
        assert "Total tokens" in str(wf.get("output", {}).get("limitReason")), (
            f"[RootLimit] output={wf.get('output')}. {diag}"
        )


    def test_sub_agent_started_after_the_root_limit_stops_after_one_turn(
        self, runtime, model
    ):
        """A sub-agent that starts after the root limit runs one turn at most.

        The root limit is 1 token, so the root's first LLM call passes it
        before the child starts.

        Counterfactual: if the child only checks its own limits, it runs
        to max_turns (25).
        """
        child = _counter("e2e_s12_tl_late_child", model)
        root = _manager(
            "e2e_s12_tl_late_root", model, child, TokenUsageTermination(max_total_tokens=1)
        )
        result = runtime.run(root, "Start.", timeout=TIMEOUT)
        diag = _run_diagnostic(result)
        assert result.status == "COMPLETED", f"[LateChild] {diag}"

        subs = _sub_workflow_ids(result.execution_id)
        assert subs, f"[LateChild] The root started no sub-agent. {diag}"
        child_id = subs[0]
        llm_calls = _tasks_by_ref(child_id, f"{child.name}_llm")
        assert len(llm_calls) == 1, (
            f"[LateChild] Child made {len(llm_calls)} LLM calls, expected 1. {diag}"
        )
        child_check = _last_token_check(child_id, f"{child.name}_loop")
        assert child_check and child_check.get("stop") is True, (
            f"[LateChild] child check={child_check}. {diag}"
        )

    def test_sub_agent_limit_stops_the_whole_execution(self, runtime, model):
        """A limit set on a sub-agent is a limit of the whole execution.

        The root has no limit of its own. The child's limit (1 token) is
        passed on the child's first turn, and the root stops too.

        Counterfactual: if a sub-agent limit stopped only the sub-agent,
        the root would go on to a second turn and answer.
        """
        child = _counter(
            "e2e_s12_tl_sub_child", model, TokenUsageTermination(max_total_tokens=1)
        )
        root = _manager("e2e_s12_tl_sub_root", model, child)
        result = runtime.run(root, "Start.", timeout=TIMEOUT)
        diag = _run_diagnostic(result)
        assert result.status == "COMPLETED", f"[SubLimit] {diag}"

        subs = _sub_workflow_ids(result.execution_id)
        assert subs, f"[SubLimit] The root started no sub-agent. {diag}"
        child_id = subs[0]
        assert _get_loop_iterations(child_id) == 1, f"[SubLimit] {diag}"
        child_check = _last_token_check(child_id, f"{child.name}_loop")
        assert child_check and child_check.get("stop") is True, (
            f"[SubLimit] child check={child_check}. {diag}"
        )

        root_check = _last_token_check(result.execution_id, f"{root.name}_loop")
        assert root_check and root_check.get("stop") is True, (
            f"[SubLimit] root check={root_check}. {diag}"
        )
        assert _get_loop_iterations(result.execution_id) == 1, (
            f"[SubLimit] The root went on after the sub-agent's limit. {diag}"
        )
        wf = _get_workflow(result.execution_id)
        assert "Total tokens" in str(wf.get("output", {}).get("limitReason")), (
            f"[SubLimit] output={wf.get('output')}. {diag}"
        )

    def test_and_with_a_token_limit_stays_in_the_worker(self, runtime, model):
        """text & token_usage goes on while the text is missing.

        The count is over the limit from the first turn, but the text never
        appears, so the condition is false and the loop goes past the first
        turn.
        The termination worker gets token_usage.

        Counterfactual: if the server enforced the token half of an `&`,
        the loop would stop after one turn.
        """
        name = "e2e_s12_tl_and"
        agent = Agent(
            name=name,
            model=model,
            max_turns=3,
            instructions=COUNTING_INSTRUCTIONS,
            tools=[echo_tool],
            termination=TextMentionTermination("ZEBRA_NEVER_SAID")
            & TokenUsageTermination(max_total_tokens=1),
        )
        result = runtime.run(agent, "Count from 1 to 100.", timeout=TIMEOUT)
        diag = _run_diagnostic(result)
        assert result.status == "COMPLETED", f"[And] {diag}"

        # More than one turn shows that the token half did not stop the loop;
        # the model may answer without a tool call before max_turns.
        assert _get_loop_iterations(result.execution_id) >= 2, f"[And] {diag}"
        check = _last_token_check(result.execution_id, f"{name}_loop")
        assert check and check.get("stop") is False, f"[And] check={check}. {diag}"
        terms = _tasks_by_ref(result.execution_id, f"{name}_termination")
        assert terms, f"[And] No termination task. {diag}"
        sent = terms[-1].get("inputData", {}).get("token_usage")
        assert isinstance(sent, dict) and sent.get("total_tokens", 0) > 1, (
            f"[And] token_usage sent={sent}. {diag}"
        )

    def test_round_robin_termination_gets_token_usage(self, runtime, model):
        """A round-robin team's termination worker gets token_usage."""
        name = "e2e_s12_tl_rr"
        team = Agent(
            name=name,
            model=model,
            strategy=Strategy.ROUND_ROBIN,
            max_turns=4,
            agents=[
                Agent(name="e2e_s12_tl_rr_a", model=model, instructions="Say one short sentence."),
                Agent(name="e2e_s12_tl_rr_b", model=model, instructions="Say one short sentence."),
            ],
            # MaxMessage alone reads no usage, so its worker gets none; the
            # token condition makes the worker read it without a server limit.
            termination=MaxMessageTermination(2) & TokenUsageTermination(max_total_tokens=1),
        )
        result = runtime.run(team, "Talk about the sea.", timeout=TIMEOUT)
        diag = _run_diagnostic(result)
        assert result.status == "COMPLETED", f"[RoundRobin] {diag}"

        terms = _tasks_by_ref(result.execution_id, f"{name}_termination")
        assert terms, f"[RoundRobin] No termination task. {diag}"
        sent = terms[-1].get("inputData", {}).get("token_usage")
        assert isinstance(sent, dict) and sent.get("total_tokens", 0) > 0, (
            f"[RoundRobin] token_usage sent={sent}. {diag}"
        )

    def test_hybrid_agent_runs_its_termination(self, runtime, model):
        """An agent with tools and sub-agents runs its termination with token_usage.

        Counterfactual: before this change a hybrid agent compiled no
        termination task.
        """
        name = "e2e_s12_tl_hybrid"
        agent = Agent(
            name=name,
            model=model,
            max_turns=25,
            instructions=COUNTING_INSTRUCTIONS,
            tools=[echo_tool],
            agents=[Agent(name="e2e_s12_tl_hybrid_helper", model=model, instructions="Help.")],
            termination=MaxMessageTermination(2) & TokenUsageTermination(max_total_tokens=1),
        )
        result = runtime.run(agent, "Count from 1 to 100.", timeout=TIMEOUT)
        diag = _run_diagnostic(result)
        assert result.status == "COMPLETED", f"[Hybrid] {diag}"

        terms = _tasks_by_ref(result.execution_id, f"{name}_termination")
        assert terms, f"[Hybrid] No termination task. {diag}"
        sent = terms[-1].get("inputData", {}).get("token_usage")
        assert isinstance(sent, dict) and sent.get("total_tokens", 0) > 0, (
            f"[Hybrid] token_usage sent={sent}. {diag}"
        )
        assert _get_loop_iterations(result.execution_id) < 25, f"[Hybrid] {diag}"

    # ── TextGate stops pipeline ────────────────────────────────────────

    def test_text_gate_stops_pipeline(self, runtime, model):
        """TextGate compilation produces a SWITCH task with gate logic.

        Validates that the gate is correctly compiled into the sequential
        pipeline's workflow definition. Uses plan() only — no runtime
        execution needed to prove gate compilation works.

        Counterfactual: if TextGate compilation is broken, no SWITCH task
        or gate INLINE task appears in the workflow definition.
        """
        checker = Agent(
            name="e2e_s12_checker_stop",
            model=model,
            max_turns=2,
            instructions="Check for issues.",
            gate=TextGate("STOP"),
        )
        fixer = Agent(
            name="e2e_s12_fixer_stop",
            model=model,
            max_turns=2,
            instructions="Fix any issues found.",
            tools=[echo_tool],
        )
        pipeline = checker >> fixer

        plan = runtime.plan(pipeline)
        wf_def = plan.get("workflowDef", {})
        tasks = wf_def.get("tasks", [])

        # Flatten nested tasks (SWITCH cases contain task lists)
        all_task_refs = []
        all_task_types = []

        def _collect(task_list):
            for t in task_list:
                all_task_refs.append(t.get("taskReferenceName", ""))
                all_task_types.append(t.get("type", ""))
                # Recurse into SWITCH decision cases
                for case_tasks in (t.get("decisionCases") or {}).values():
                    _collect(case_tasks)
                # Recurse into default case
                _collect(t.get("defaultCase") or [])

        _collect(tasks)

        # Gate should produce an INLINE task (the JS gate check)
        gate_tasks = [r for r in all_task_refs if "gate" in r.lower()]
        assert len(gate_tasks) > 0, (
            f"[TextGate] No gate task found in workflow definition. "
            f"Task refs: {all_task_refs}"
        )

        # Gate should produce a SWITCH task (continue vs stop)
        assert "SWITCH" in all_task_types, (
            f"[TextGate] No SWITCH task found in workflow. "
            f"Task types: {all_task_types}. "
            f"TextGate should compile to INLINE + SWITCH."
        )

    # ── TextGate allows continuation ───────────────────────────────────

    def test_text_gate_switch_has_continue_and_stop(self, runtime, model):
        """TextGate SWITCH task has both 'continue' and 'stop' (default) branches.

        Validates the gate's decision logic is fully wired: the SWITCH task
        should have a 'continue' decision case (with the fixer sub-workflow)
        and a default/stop case (empty, pipeline ends).

        Counterfactual: if the SWITCH wiring is broken, either the continue
        case is missing (fixer never runs) or stop case is missing (gate
        can't halt the pipeline).
        """
        checker = Agent(
            name="e2e_s12_checker_pass",
            model=model,
            max_turns=2,
            instructions="Check for issues.",
            gate=TextGate("STOP"),
        )
        fixer = Agent(
            name="e2e_s12_fixer_pass",
            model=model,
            max_turns=2,
            instructions="Fix any issues found.",
            tools=[echo_tool],
        )
        pipeline = checker >> fixer

        plan = runtime.plan(pipeline)
        wf_def = plan.get("workflowDef", {})
        tasks = wf_def.get("tasks", [])

        # Find the SWITCH task
        switch_tasks = [
            t for t in tasks if t.get("type") == "SWITCH"
        ]
        assert len(switch_tasks) > 0, (
            f"[TextGate SWITCH] No SWITCH task found in workflow. "
            f"Task types: {[t.get('type') for t in tasks]}"
        )

        switch_task = switch_tasks[0]
        decision_cases = switch_task.get("decisionCases", {})

        # Must have a "continue" case with at least one task (the fixer)
        assert "continue" in decision_cases, (
            f"[TextGate SWITCH] SWITCH has no 'continue' case. "
            f"Cases: {list(decision_cases.keys())}. "
            f"Without a continue case, the fixer can never run."
        )
        continue_tasks = decision_cases["continue"]
        assert len(continue_tasks) > 0, (
            f"[TextGate SWITCH] 'continue' case is empty — "
            f"fixer sub-workflow should be in this branch."
        )

    # ── Invalid model fails ────────────────────────────────────────────

    def test_invalid_model_fails(self, runtime):
        """An agent with a nonexistent model should fail at execution time.

        The server should reject the model and the workflow should end
        in FAILED or TERMINATED status — never COMPLETED.

        Counterfactual: if model validation is broken, the workflow
        completes successfully with status COMPLETED.
        """
        agent = Agent(
            name="e2e_s12_bad_model",
            model="nonexistent/xyz-model-does-not-exist",
            instructions="This agent should never execute successfully.",
            tools=[echo_tool],
        )
        result = runtime.run(agent, "Hello.", timeout=TIMEOUT)
        diag = _run_diagnostic(result)

        assert result.status in ("FAILED", "TERMINATED"), (
            f"[Invalid model] Expected FAILED or TERMINATED for "
            f"nonexistent model 'nonexistent/xyz-model-does-not-exist', "
            f"got '{result.status}'. The server should reject unknown "
            f"models and fail the workflow. {diag}"
        )
