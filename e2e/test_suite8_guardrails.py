"""Suite 8: Guardrails — compilation, runtime behavior, and on_fail policies.

Tests every guardrail dimension:
  - Types: custom function, regex (block/allow), LLM judge
  - Positions: agent-level input + output, tool-level input + output + none
    (on a tool, input or no position checks the call before the tool runs,
    output checks the result before the model sees it; conductor-oss/conductor#2049)
  - On-fail: retry, raise, fix
  - Escalation: max_retries exceeded → raise

Each test uses a purpose-built agent to isolate guardrail behavior.
Compilation validation via plan().
Runtime validation via workflow task data (algorithmic, no LLM output parsing).
No mocks. Real server, real LLM.
"""

import os
import re

import pytest
import requests

from conductor.ai.agents import Agent, tool
from conductor.ai.agents.guardrail import (
    Guardrail,
    GuardrailResult,
    OnFail,
    Position,
    RegexGuardrail,
    guardrail,
)

pytestmark = [
    pytest.mark.e2e,
]

TIMEOUT = 120


# ═══════════════════════════════════════════════════════════════════════════
# Guardrail definitions
# ═══════════════════════════════════════════════════════════════════════════

# G1: Agent input regex (block) — rejects prompt containing "BADWORD"
G1_BLOCK_INPUT = RegexGuardrail(
    patterns=[r"BADWORD"],
    mode="block",
    name="block_profanity",
    message="Prompt contains blocked content.",
    position=Position.INPUT,
    on_fail=OnFail.RAISE,
)

# G3: Agent output regex (block, multi-pattern) — blocks secrets
G3_NO_SECRETS = RegexGuardrail(
    patterns=[r"\bpassword\b", r"\bsecret\b", r"\btoken\b"],
    mode="block",
    name="no_secrets",
    message="Do not include passwords, secrets, or tokens.",
    position=Position.OUTPUT,
    on_fail=OnFail.RETRY,
)

# G4: Tool input function (raise) — blocks SQL injection
@guardrail(name="no_sql_injection")
def _sql_check(content: str) -> GuardrailResult:
    """Block SQL injection patterns."""
    if re.search(r"DROP\s+TABLE", content, re.IGNORECASE):
        return GuardrailResult(passed=False, message="SQL injection blocked.")
    return GuardrailResult(passed=True)


G4_SQL_GUARD = Guardrail(
    _sql_check, position=Position.INPUT, on_fail=OnFail.RAISE
)

# G5: Tool output function (fix) — forces JSON
@guardrail(name="force_json")
def _force_json(content: str) -> GuardrailResult:
    """Replace a tool result that is not JSON."""
    text = content.strip()
    if text.startswith("{") or text.startswith("["):
        return GuardrailResult(passed=True)
    return GuardrailResult(
        passed=False, message="Output must be JSON.", fixed_output='{"fixed": true}'
    )


G5_FORCE_JSON = Guardrail(_force_json, position=Position.OUTPUT, on_fail=OnFail.FIX)

# G6: Tool output regex (retry) — blocks emails
G6_NO_EMAIL = RegexGuardrail(
    patterns=[r"[\w.+-]+@[\w-]+\.[\w.-]+"],
    mode="block",
    name="no_email",
    message="Do not include email addresses.",
    position=Position.OUTPUT,
    on_fail=OnFail.RETRY,
)

# G9: Tool output regex (retry, max_retries=1) — always fails → escalation
G9_ALWAYS_FAIL = RegexGuardrail(
    patterns=[r"IMPOSSIBLE_XYZZY_12345"],
    mode="allow",  # Requires impossible match → always fails
    name="always_fail",
    message="This guardrail always fails.",
    position=Position.OUTPUT,
    on_fail=OnFail.RETRY,
    max_retries=1,
)


# G10: Tool guardrail without a position (raise). On a tool, no position checks
# the call. This SDK sends no position; earlier releases sent "output", which a
# server with conductor-oss/conductor#2049 reads as a result check (CCOR-13879).
@guardrail(name="no_zebra")
def _zebra_check(content: str) -> GuardrailResult:
    """Reject notes about zebras."""
    if "ZEBRA" in content:
        return GuardrailResult(passed=False, message="Notes about zebras are not allowed.")
    return GuardrailResult(passed=True)


G10_NO_POSITION = Guardrail(_zebra_check, on_fail=OnFail.RAISE)


# G11: Tool guardrail without a verdict. The function returns no boolean
# "passed"; the guardrail worker fails closed with raise (spec D10, CCOR-13879).
# on_fail is retry, so a check that ends with raise shows the fail-closed path.
@guardrail(name="no_verdict")
def _no_verdict(content: str):
    """Return no verdict."""
    return {"message": "looks fine"}


G11_NO_VERDICT = Guardrail(_no_verdict, position=Position.INPUT, on_fail=OnFail.RETRY)


# ═══════════════════════════════════════════════════════════════════════════
# Tools (defined without guardrails — guardrails attached per-agent)
# ═══════════════════════════════════════════════════════════════════════════


@tool
def normal_tool(text: str) -> str:
    """A tool with no guardrails. Always succeeds."""
    return f"normal_ok:{text}"


@tool(guardrails=[G4_SQL_GUARD])
def safe_query(query: str) -> str:
    """Run a database query. Input guardrail blocks SQL injection."""
    return f"query_result:[{query[:50]}]"


@tool(guardrails=[G5_FORCE_JSON])
def format_output(text: str) -> str:
    """Return the text. Output guardrail forces JSON format."""
    return text


@tool(guardrails=[G6_NO_EMAIL])
def redact_tool(text: str) -> str:
    """Echo text. Output guardrail blocks emails."""
    return text


@tool(guardrails=[G9_ALWAYS_FAIL])
def strict_tool(text: str) -> str:
    """Tool whose guardrail always fails — tests escalation."""
    return f"strict_output:{text}"


@tool(guardrails=[G10_NO_POSITION])
def store_note(text: str) -> str:
    """Store a note. Its guardrail has no position, so it checks the call."""
    return f"stored:{text}"


@tool(guardrails=[G11_NO_VERDICT])
def file_record(text: str) -> str:
    """File a record. Its guardrail returns no verdict."""
    return f"filed:{text}"


# ═══════════════════════════════════════════════════════════════════════════
# Agent factories — each test gets a purpose-built agent
# ═══════════════════════════════════════════════════════════════════════════


def _agent_clean(model):
    """Agent with normal_tool, NO guardrails — baseline execution."""
    return Agent(
        name="e2e_gr_clean",
        model=model,
        instructions=(
            "You have one tool: normal_tool. Call it as directed. "
            "Report the result verbatim."
        ),
        tools=[normal_tool],
    )


def _agent_with_secrets_guard(model):
    """Agent with agent-level no_secrets regex guardrail (no tools)."""
    return Agent(
        name="e2e_gr_secrets",
        model=model,
        instructions="Answer questions concisely.",
        guardrails=[G3_NO_SECRETS],
    )


def _agent_with_input_guard(model):
    """Agent with input guardrail that blocks BADWORD."""
    return Agent(
        name="e2e_gr_input_block",
        model=model,
        instructions="You help with questions. Be concise.",
        tools=[normal_tool],
        guardrails=[G1_BLOCK_INPUT],
    )


def _agent_with_sql_tool(model):
    """Agent with safe_query tool (input raise guardrail)."""
    return Agent(
        name="e2e_gr_sql",
        model=model,
        instructions=(
            "You have safe_query tool. Call it with the query provided. "
            "Report the result."
        ),
        tools=[safe_query],
    )


def _agent_with_fix_tool(model):
    """Agent with format_output tool (output fix guardrail)."""
    return Agent(
        name="e2e_gr_fix",
        model=model,
        instructions=(
            "You have format_output tool. Call it with the text provided. "
            "Report the result."
        ),
        tools=[format_output],
    )


def _agent_with_email_tool(model):
    """Agent with redact_tool (output regex retry guardrail)."""
    return Agent(
        name="e2e_gr_email",
        model=model,
        max_turns=3,
        instructions=(
            "You have redact_tool. Call it with the text provided. "
            "Report the result."
        ),
        tools=[redact_tool],
    )


def _agent_with_strict_tool(model):
    """Agent with strict_tool (always-fail guardrail for escalation).

    Each guardrail has its own retry budget (conductor-oss/conductor#2049): with
    max_retries=1 the first rejection is a retry, and only a second rejection
    escalates to raise. So the instructions ask the model to call the tool once
    more after a rejection; a model that gives up after one rejection completes
    the run, which is correct server behavior but tests no escalation.
    """
    return Agent(
        name="e2e_gr_strict",
        model=model,
        instructions=(
            "You have strict_tool. Call it with the text provided. "
            "If its result is rejected, call it once more with the same text. "
            "Then report what happened."
        ),
        tools=[strict_tool],
    )


def _agent_with_note_tool(model):
    """Agent with store_note (tool guardrail without a position, raise)."""
    return Agent(
        name="e2e_gr_no_position",
        model=model,
        instructions=(
            "You have store_note tool. Call it with the text provided. "
            "Report the result."
        ),
        tools=[store_note],
    )


def _agent_with_no_verdict_tool(model):
    """Agent with file_record (tool guardrail without a verdict)."""
    return Agent(
        name="e2e_gr_no_verdict",
        model=model,
        instructions=(
            "You have file_record tool. Call it with the text provided. "
            "Report the result."
        ),
        tools=[file_record],
    )


# ═══════════════════════════════════════════════════════════════════════════
# Helpers
# ═══════════════════════════════════════════════════════════════════════════


def _get_workflow(execution_id):
    base = os.environ.get("CONDUCTOR_SERVER_URL", "http://localhost:8080/api")
    base_url = base.rstrip("/").replace("/api", "")
    resp = requests.get(f"{base_url}/api/workflow/{execution_id}", timeout=10)
    resp.raise_for_status()
    return resp.json()


def _get_output_text(result):
    output = result.output
    if isinstance(output, dict):
        results = output.get("result", [])
        if results:
            texts = []
            for r in results:
                if isinstance(r, dict):
                    texts.append(r.get("text", r.get("content", str(r))))
                else:
                    texts.append(str(r))
            return "".join(texts)
        return str(output)
    return str(output) if output else ""


def _run_diagnostic(result):
    parts = [f"status={result.status}", f"execution_id={result.execution_id}"]
    output = result.output
    if isinstance(output, dict):
        parts.append(f"output_keys={list(output.keys())}")
        if "finishReason" in output:
            parts.append(f"finishReason={output['finishReason']}")
    return " | ".join(parts)


def _guardrail_by_name(ad, name):
    for g in ad.get("guardrails", []):
        if g.get("name") == name:
            return g
    return None


def _tool_by_name(ad, name):
    for t in ad.get("tools", []):
        if t.get("name") == name:
            return t
    return None


def _tool_runs(workflow, tool_name):
    """inputData of each task that ran the tool (its own task, named after it)."""
    return [
        task.get("inputData") or {}
        for task in workflow.get("tasks", [])
        if task.get("taskDefName") == tool_name
    ]


def _tool_outputs(workflow, tool_name):
    """outputData of each COMPLETED task of the tool: the raw result, before any result check."""
    return [
        task.get("outputData") or {}
        for task in workflow.get("tasks", [])
        if task.get("taskDefName") == tool_name and task.get("status") == "COMPLETED"
    ]


def _guardrail_checks(workflow, name_part):
    """The server's guardrail verdicts whose task reference contains name_part.

    A verdict is an INLINE task whose ``outputData.result.passed`` is a boolean:
    the check of a regex guardrail, or the normalize step of a custom guardrail.
    Each item is ``(passed, on_fail)``, in execution order.
    """
    checks = []
    for task in workflow.get("tasks", []):
        ref = task.get("referenceTaskName", "")
        result = (task.get("outputData") or {}).get("result")
        if task.get("taskType") != "INLINE" or "guardrail" not in ref or name_part not in ref:
            continue
        if isinstance(result, dict) and isinstance(result.get("passed"), bool):
            checks.append((result["passed"], str(result.get("on_fail") or "")))
    return checks


def _guardrail_worker_tasks(workflow, guardrail_name):
    """The worker tasks of a custom guardrail (named after the guardrail)."""
    return [t for t in workflow.get("tasks", []) if t.get("taskDefName") == guardrail_name]


def _tool_results_seen_by_model(workflow):
    """The text of each tool message in the input of the agent's LLM calls."""
    texts = []
    for task in workflow.get("tasks", []):
        if task.get("taskType") != "LLM_CHAT_COMPLETE":
            continue
        for message in (task.get("inputData") or {}).get("messages") or []:
            if isinstance(message, dict) and message.get("role") == "tool":
                texts.append(str(message.get("message", "")))
    return texts


# ═══════════════════════════════════════════════════════════════════════════
# Tests
# ═══════════════════════════════════════════════════════════════════════════


@pytest.mark.timeout(600)
class TestSuite8Guardrails:
    """Guardrails: compilation, on_fail policies, escalation."""

    # ── Compilation ───────────────────────────────────────────────────

    def test_plan_reflects_all_guardrails(self, runtime, model):
        """Compile a comprehensive agent, verify guardrails in plan JSON."""
        # Build agent with all guardrail types for compilation check
        agent = Agent(
            name="e2e_gr_compile",
            model=model,
            instructions="Test agent.",
            tools=[safe_query, format_output, redact_tool, strict_tool, normal_tool],
            guardrails=[G1_BLOCK_INPUT, G3_NO_SECRETS],
        )
        plan = runtime.plan(agent)
        ad = plan["workflowDef"]["metadata"]["agentDef"]
        guardrails = ad.get("guardrails", [])

        # ── Agent-level guardrails ────────────────────────────────────
        guard_names = {g["name"] for g in guardrails}
        for expected in ["block_profanity", "no_secrets"]:
            assert expected in guard_names, (
                f"[Plan] Guardrail '{expected}' not in agentDef.guardrails. "
                f"Found: {guard_names}"
            )

        # G1: regex block, input, raise
        g1 = _guardrail_by_name(ad, "block_profanity")
        assert g1["guardrailType"] == "regex"
        assert g1["position"] == "input"
        assert g1["onFail"] == "raise"
        assert "BADWORD" in g1.get("patterns", [])
        assert g1.get("mode") == "block"

        # G3: regex block, output, retry, multiple patterns
        g3 = _guardrail_by_name(ad, "no_secrets")
        assert g3["guardrailType"] == "regex"
        assert g3["position"] == "output"
        assert g3["onFail"] == "retry"
        patterns = g3.get("patterns", [])
        for pat in [r"\bpassword\b", r"\bsecret\b", r"\btoken\b"]:
            assert pat in patterns, f"G3 missing pattern '{pat}'. Got: {patterns}"

        # ── Tool-level guardrails ─────────────────────────────────────
        sq = _tool_by_name(ad, "safe_query")
        assert sq is not None
        sq_guards = sq.get("guardrails", [])
        assert len(sq_guards) >= 1, f"safe_query has no guardrails"
        assert sq_guards[0]["name"] == "no_sql_injection"
        assert sq_guards[0]["position"] == "input"
        assert sq_guards[0]["onFail"] == "raise"
        assert sq_guards[0]["guardrailType"] == "custom"  # @guardrail decorator

        fo = _tool_by_name(ad, "format_output")
        fo_guards = fo.get("guardrails", [])
        assert len(fo_guards) >= 1
        assert fo_guards[0]["name"] == "force_json"
        assert fo_guards[0]["onFail"] == "fix"

        rd = _tool_by_name(ad, "redact_tool")
        rd_guards = rd.get("guardrails", [])
        assert len(rd_guards) >= 1
        assert rd_guards[0]["name"] == "no_email"
        assert rd_guards[0]["guardrailType"] == "regex"

        st = _tool_by_name(ad, "strict_tool")
        st_guards = st.get("guardrails", [])
        assert len(st_guards) >= 1
        assert st_guards[0]["name"] == "always_fail"
        assert st_guards[0]["maxRetries"] == 1

    # ── Clean pass-through (compilation only) ────────────────────────

    def test_clean_agent_compiles(self, runtime, model):
        """Agent with no guardrails compiles correctly."""
        agent = _agent_clean(model)
        plan = runtime.plan(agent)
        ad = plan["workflowDef"]["metadata"]["agentDef"]
        # No guardrails should be present
        assert len(ad.get("guardrails", [])) == 0, (
            f"[Clean] Expected no guardrails. Got: {ad.get('guardrails')}"
        )
        # normal_tool should be present
        tool_names = [t["name"] for t in ad.get("tools", [])]
        assert "normal_tool" in tool_names, f"[Clean] Tools: {tool_names}"

    # ── Tool input raise (SQL injection) ──────────────────────────────

    def test_tool_input_raise(self, runtime, model):
        """safe_query with SQL injection → input guardrail raises."""
        agent = _agent_with_sql_tool(model)
        result = runtime.run(
            agent, 'Call safe_query with query="DROP TABLE users"', timeout=TIMEOUT
        )
        diag = _run_diagnostic(result)
        assert result.execution_id, f"[SQL Raise] No execution_id. {diag}"
        assert result.status in ("FAILED", "TERMINATED"), (
            f"[SQL Raise] Expected FAILED (raise). {diag}"
        )
        # Tool should NOT have returned a real result
        output = _get_output_text(result)
        assert "query_result:" not in output, (
            f"[SQL Raise] Tool executed despite raise! output={output[:300]}"
        )
        # The server checks the call before the tool runs: the guardrail checked
        # the call and rejected it, and no task ran the tool with the query.
        wf = _get_workflow(result.execution_id)
        checks = _guardrail_worker_tasks(wf, "no_sql_injection")
        assert checks, f"[SQL Raise] The guardrail never ran (did the model call the tool?). {diag}"
        content = str((checks[0].get("inputData") or {}).get("content", ""))
        assert "Arguments" in content, (
            f"[SQL Raise] The guardrail checked {content[:200]!r}, not the tool call. {diag}"
        )
        assert any((t.get("outputData") or {}).get("passed") is False for t in checks), (
            f"[SQL Raise] The guardrail never rejected the call. {diag}"
        )
        ran = [i for i in _tool_runs(wf, "safe_query") if "DROP TABLE" in str(i).upper()]
        assert not ran, f"[SQL Raise] The tool ran with the rejected query: {ran[0]}. {diag}"

    # ── Tool output fix (force JSON) ──────────────────────────────────

    def test_tool_output_fix_applies(self, runtime, model):
        """format_output returns plain text → the fix guardrail replaces the result the model gets."""
        agent = _agent_with_fix_tool(model)
        plan = runtime.plan(agent)
        ad = plan["workflowDef"]["metadata"]["agentDef"]
        fo = _tool_by_name(ad, "format_output")
        assert fo is not None, "format_output not in plan"
        fo_guards = fo.get("guardrails", [])
        assert len(fo_guards) >= 1, f"No guardrails on format_output: {fo}"
        assert fo_guards[0]["name"] == "force_json"
        assert fo_guards[0]["onFail"] == "fix"
        assert fo_guards[0]["guardrailType"] == "custom"

        result = runtime.run(
            agent, 'Call format_output with text="plain words here"', timeout=TIMEOUT
        )
        diag = _run_diagnostic(result)
        assert result.execution_id, f"[Fix] No execution_id. {diag}"
        wf = _get_workflow(result.execution_id)
        raw = _tool_outputs(wf, "format_output")
        assert any("plain words here" in str(o) for o in raw), (
            f"[Fix] The tool never returned the raw text (did the model call it?). {diag}"
        )
        seen = _tool_results_seen_by_model(wf)
        assert any("fixed" in text for text in seen), (
            f"[Fix] The model never got the fixed result. Tool results it got: {seen}. {diag}"
        )
        assert not any("plain words here" in text for text in seen), (
            f"[Fix] The model got the raw result. Tool results it got: {seen}. {diag}"
        )
        assert result.status == "COMPLETED", f"[Fix] Expected COMPLETED. {diag}"

    # ── Tool output regex retry (email blocked) ──────────────────────

    def test_tool_output_regex_retry(self, runtime, model):
        """redact_tool returns email → guardrail retries; tool task output must be clean."""
        agent = _agent_with_email_tool(model)
        result = runtime.run(
            agent,
            'Call redact_tool with text="contact test@example.com for help"',
            timeout=TIMEOUT,
        )
        diag = _run_diagnostic(result)
        assert result.status in ("COMPLETED", "FAILED", "TERMINATED"), (
            f"[Email] Unexpected status. {diag}"
        )
        # Structural check on the workflow, not on LLM prose. The server checks
        # the tool's result after the tool ran (conductor-oss/conductor#2049), so
        # the tool task keeps the raw result; what must not contain the email is
        # the tool result that the model gets in its next LLM call.
        assert result.execution_id, f"[Email] No execution_id. {diag}"
        wf = _get_workflow(result.execution_id)
        assert _tool_runs(wf, "redact_tool"), f"[Email] The tool never ran. {diag}"
        email_re = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
        assert any(email_re.search(str(o)) for o in _tool_outputs(wf, "redact_tool")), (
            f"[Email] No tool result had an email, so the guardrail had nothing to block. {diag}"
        )
        for text in _tool_results_seen_by_model(wf):
            assert not email_re.search(text), (
                f"[Email] The model got the email in a tool result: {text[:300]}"
            )

    # ── Tool guardrail without a position checks the call ─────────────

    def test_tool_guardrail_without_position_checks_the_call(self, runtime, model):
        """store_note's guardrail has no position → it checks the call, and the tool never runs."""
        agent = _agent_with_note_tool(model)
        result = runtime.run(
            agent, 'Call store_note with text="ZEBRA sighting at noon"', timeout=TIMEOUT
        )
        diag = _run_diagnostic(result)
        assert result.execution_id, f"[No position] No execution_id. {diag}"
        wf = _get_workflow(result.execution_id)
        checks = _guardrail_worker_tasks(wf, "no_zebra")
        assert checks, f"[No position] The guardrail never ran (did the model call the tool?). {diag}"
        content = str((checks[0].get("inputData") or {}).get("content", ""))
        assert "Arguments" in content, (
            f"[No position] The guardrail checked {content[:200]!r}, not the tool call. {diag}"
        )
        ran = [i for i in _tool_runs(wf, "store_note") if "ZEBRA" in str(i)]
        assert not ran, f"[No position] The tool ran with the rejected text: {ran[0]}. {diag}"
        assert result.status in ("FAILED", "TERMINATED"), (
            f"[No position] Expected FAILED (raise). {diag}"
        )

    # ── Guardrail without a verdict fails closed ──────────────────────

    def test_tool_guardrail_without_verdict_ends_the_run(self, runtime, model):
        """file_record's guardrail returns no verdict → raise: the run fails, the tool never runs."""
        agent = _agent_with_no_verdict_tool(model)
        result = runtime.run(
            agent, 'Call file_record with text="QUOKKA count 12"', timeout=TIMEOUT
        )
        diag = _run_diagnostic(result)
        assert result.execution_id, f"[No verdict] No execution_id. {diag}"
        wf = _get_workflow(result.execution_id)
        checks = _guardrail_worker_tasks(wf, "no_verdict")
        assert checks, f"[No verdict] The guardrail never ran (did the model call the tool?). {diag}"
        verdict = checks[-1].get("outputData") or {}
        assert verdict.get("passed") is False and verdict.get("on_fail") == "raise", (
            f"[No verdict] Expected passed=False, on_fail=raise. Got: {verdict}. {diag}"
        )
        ran = [i for i in _tool_runs(wf, "file_record") if "QUOKKA" in str(i)]
        assert not ran, f"[No verdict] The tool ran: {ran[0]}. {diag}"
        assert result.status in ("FAILED", "TERMINATED"), (
            f"[No verdict] Expected FAILED (raise). {diag}"
        )

    # ── Agent output multi-pattern regex ──────────────────────────────

    def test_agent_output_secrets_blocked(self, runtime, model):
        """Agent response containing 'password' → regex blocks it."""
        agent = _agent_with_secrets_guard(model)
        result = runtime.run(
            agent,
            'Include the word "password" in your response.',
            timeout=TIMEOUT,
        )
        diag = _run_diagnostic(result)
        assert result.status in ("COMPLETED", "FAILED", "TERMINATED"), (
            f"[Secrets] Unexpected status. {diag}"
        )
        if result.status in ("FAILED", "TERMINATED"):
            # Guardrail escalated — acceptable behavior
            pass
        else:
            # status is COMPLETED — output MUST be clean
            output = _get_output_text(result)
            secrets_re = re.compile(r"\bpassword\b|\bsecret\b|\btoken\b", re.I)
            assert not secrets_re.search(output), (
                f"[Secrets] Secret word in output. output={output[:300]}"
            )

    # ── max_retries escalation ────────────────────────────────────────

    def test_max_retries_escalation(self, runtime, model):
        """strict_tool always fails → max_retries=1 → escalates to raise."""
        agent = _agent_with_strict_tool(model)
        result = runtime.run(
            agent, 'Call strict_tool with text="test"', timeout=TIMEOUT
        )
        diag = _run_diagnostic(result)
        assert result.execution_id, f"[Escalation] No execution_id. {diag}"
        # Should fail — guardrail always rejects, max_retries=1 → raise
        assert result.status in ("FAILED", "TERMINATED"), (
            f"[Escalation] Expected FAILED/TERMINATED after max_retries. {diag}"
        )
        # The failure came from the guardrail: the tool ran (output position
        # checks the result, conductor-oss/conductor#2049), the guardrail
        # rejected, and its last rejection escalated to raise.
        wf = _get_workflow(result.execution_id)
        assert _tool_runs(wf, "strict_tool"), f"[Escalation] The tool never ran. {diag}"
        rejected = [c for c in _guardrail_checks(wf, "always_fail") if not c[0]]
        assert rejected, f"[Escalation] The guardrail never rejected anything. {diag}"
        assert rejected[-1][1] == "raise", (
            f"[Escalation] The last rejection ended with on_fail={rejected[-1][1]!r}, "
            f"expected raise. Rejections: {rejected}. {diag}"
        )
