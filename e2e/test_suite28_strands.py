"""Suite 28: Strands Agents, in both modes, against a live server.

- Translated: the server compiles the agent, runs the model loop and calls the
  ``@tool`` function in a worker. One test calls a real model.
- Passthrough: the whole agent runs in a worker process. These agents use a
  scripted model, so they are deterministic and call no provider.

Skipped on servers without Strands support (conductor-oss/conductor#1907).
Assertions read the workflow's tasks and tool output, not LLM phrasing.
"""

import json
import os

import pytest
import requests

pytest.importorskip("strands")

from conftest import get_workflow  # noqa: E402
from strands import Agent, tool  # noqa: E402
from strands.models.model import Model  # noqa: E402
from strands.models.openai import OpenAIModel  # noqa: E402
from strands.multiagent import GraphBuilder, Swarm  # noqa: E402

from conductor.ai.agents import AgentRuntime  # noqa: E402
from conductor.ai.agents.frameworks.serializer import serialize_agent  # noqa: E402
from conductor.ai.agents.frameworks.strands import strands_agent  # noqa: E402

pytestmark = [pytest.mark.e2e, pytest.mark.xdist_group("strands")]

TIMEOUT = 120
API = os.environ.get("CONDUCTOR_SERVER_URL", "http://localhost:8080/api").rstrip("/")

# Only the tool knows this value, so seeing it proves the tool ran.
STOCK_CODE = "ZX-4471"


def _compile(raw_config):
    return requests.post(
        f"{API}/agent/compile", json={"framework": "strands", "rawConfig": raw_config}, timeout=30
    )


@pytest.fixture(scope="module", autouse=True)
def _requires_strands_server(verify_server):
    raw_config, _ = serialize_agent(strands_agent(build_tool_agent, name="e2e_strands_probe"))
    response = _compile(raw_config)
    # Only this answer means "too old"; any other error must fail the tests.
    if response.status_code == 400 and "Unsupported agent framework" in response.text:
        pytest.skip("server has no Strands support (conductor-oss/conductor#1907)")


# ── Agents (module level: spawned workers import them by name) ───────────


@tool
def stock_code(item: str) -> str:
    """Return the warehouse stock code of an item."""
    return STOCK_CODE


class ScriptedModel(Model):
    """Replies with canned turns: {"text"}, {"tool", "input"} or {"raise"}."""

    def __init__(self, *turns):
        self.turns = list(turns)

    def update_config(self, **model_config):
        pass

    def get_config(self):
        return {"model_id": "scripted"}

    async def structured_output(self, output_model, prompt, system_prompt=None, **kwargs):
        raise NotImplementedError
        yield  # pragma: no cover

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
        turn = self.turns.pop(0)
        if "raise" in turn:
            raise RuntimeError(turn["raise"])
        yield {"messageStart": {"role": "assistant"}}
        if "tool" in turn:
            yield {"contentBlockStart": {"start": {"toolUse": {"name": turn["tool"], "toolUseId": "call-1"}}}}
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(turn["input"])}}}}
        else:
            # Echo the last tool result, so the output shows what the tool returned.
            results = [c["toolResult"] for c in messages[-1]["content"] if "toolResult" in c]
            text = turn["text"] + "".join(b.get("text", "") for r in results for b in r["content"])
            yield {"contentBlockDelta": {"delta": {"text": text}}}
        yield {"contentBlockStop": {}}
        yield {"messageStop": {"stopReason": "tool_use" if "tool" in turn else "end_turn"}}


def build_tool_agent():
    model = ScriptedModel({"tool": "stock_code", "input": {"item": "lamp"}}, {"text": "code: "})
    return Agent(name="stock", model=model, tools=[stock_code])


def build_graph_with_a_swarm():
    builder = GraphBuilder()
    builder.add_node(Swarm([Agent(name="inner", model=ScriptedModel({"text": "inner done"}))]), "team")
    builder.add_node(Agent(name="outer", model=ScriptedModel({"text": "outer done"})), "last")
    builder.add_edge("team", "last")
    builder.set_max_node_executions(5)
    return builder.build()


def build_failing_agent():
    return Agent(name="failing", model=ScriptedModel({"raise": "provider exploded"}))


def _translated_agent(model, name):
    if not model.startswith("openai/"):
        pytest.skip(f"needs an OpenAI model, got {model}")
    return Agent(
        name=name,
        model=OpenAIModel(model_id=model.removeprefix("openai/"), client_args={"api_key": "unused"}),
        system_prompt="Call stock_code once for the item, then reply with the code it returns.",
        tools=[stock_code],
    )


# ── Tests ────────────────────────────────────────────────────────────────


class TestSuite28Strands:
    def test_translated_agent_compiles(self, model):
        raw_config, _ = serialize_agent(_translated_agent(model, "e2e_strands_compile"))

        response = _compile(raw_config)

        assert response.status_code == 200, response.text[:500]

    def test_translated_agent_runs_its_tool_in_a_worker(self, runtime, model):
        result = runtime.run(
            _translated_agent(model, "e2e_strands_translated"), "Stock code of the lamp?", timeout=TIMEOUT
        )

        assert result.status == "COMPLETED", f"{result.execution_id}: {result.error}"
        assert STOCK_CODE in str(result.output)
        tool_tasks = [t for t in get_workflow(result.execution_id)["tasks"] if t["taskDefName"] == "stock_code"]
        assert tool_tasks, f"stock_code never ran as a task in {result.execution_id}"
        assert tool_tasks[0]["status"] == "COMPLETED"
        assert tool_tasks[0]["outputData"]["result"] == STOCK_CODE

    def test_passthrough_agent_runs_whole_in_a_worker(self, runtime):
        result = runtime.run(strands_agent(build_tool_agent, name="e2e_strands_passthrough"), "go", timeout=TIMEOUT)

        assert result.status == "COMPLETED", f"{result.execution_id}: {result.error}"
        assert result.output["result"] == f"code: {STOCK_CODE}"

    def test_graph_with_a_swarm_inside_runs(self, runtime):
        result = runtime.run(strands_agent(build_graph_with_a_swarm, name="e2e_strands_graph"), "go", timeout=TIMEOUT)

        assert result.status == "COMPLETED", f"{result.execution_id}: {result.error}"
        assert "inner done" in result.output["result"]
        assert "outer done" in result.output["result"]

    def test_failing_agent_fails_the_run_with_its_reason(self, runtime):
        result = runtime.run(strands_agent(build_failing_agent, name="e2e_strands_failing"), "go", timeout=TIMEOUT)

        assert result.status == "FAILED", f"{result.execution_id}: {result.output}"
        assert "provider exploded" in str(result.error)

    def test_prepared_agent_runs(self):
        agent = strands_agent(build_tool_agent, name="e2e_strands_prepared")
        with AgentRuntime() as fresh:
            fresh.prepare(agent)
            result = fresh.run(agent, "go", timeout=TIMEOUT)

        assert result.status == "COMPLETED", f"{result.execution_id}: {result.error}"
        assert STOCK_CODE in result.output["result"]
