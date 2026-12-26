"""Every Strands example serializes in the mode its README documents.

Loads each script under examples/agents/strands, takes its module-level ``agent`` (what it
passes to AgentRuntime), and checks the payload's mode. The graphs, swarms and hooks also run
here with a scripted model. Nothing reaches a server or a real model.
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("strands")

from strands.models import Model

from conductor.ai.agents.frameworks.serializer import serialize_agent

EXAMPLES = Path(__file__).resolve().parents[3] / "examples" / "agents" / "strands"

# Ports of examples/agents/adk, with the same numbers and names.
TRANSLATED_PORTS = {"00", "01", "02", "05", "06", "08", "09", "15", "16", "18", "35"}
PORTS = sorted(path.name for path in EXAMPLES.glob("[0-9][0-9]_*.py"))

MODES = {
    **{name: "translate" if name[:2] in TRANSLATED_PORTS else "passthrough" for name in PORTS},
    "01-first-agent/first_agent.py": "translate",
    "02-tools/tools.py": "translate",
    "03-model-providers/model_providers.py": "translate",
    "04-mcp-tools/mcp_agent.py": "passthrough",
    "05-streaming/streaming.py": "translate",
    "06-agents-as-tools/agents_as_tools.py": "passthrough",
    "07-swarm/swarm.py": "passthrough",
    "08-graph/graph.py": "passthrough",
    "09-hooks/hooks.py": "passthrough",
    "10-plugins/plugins.py": "passthrough",
    "11-conversation-management/conversation_management.py": "passthrough",
    "12-structured-output/structured_output.py": "passthrough",
    "13-session-management/session_management.py": "passthrough",
    "14-deploy-and-serve/serve.py": "translate",
}

# Scripts without an agent of their own.
HELPERS = {"example_model.py", "example_graph.py", "example_swarm.py", "run_all.py", "04-mcp-tools/weather_server.py", "14-deploy-and-serve/run_by_name.py"}


@pytest.fixture(autouse=True)
def _examples_importable(monkeypatch):
    monkeypatch.syspath_prepend(str(EXAMPLES))  # as when a script is run directly
    monkeypatch.delenv("STRANDS_MODEL", raising=False)  # the default, Bedrock, builds offline
    monkeypatch.delenv("GH_TOKEN", raising=False)  # no connection to GitHub's MCP server


def _load(script: str):
    name = "strands_example_" + script.replace("/", "_").replace("-", "_").removesuffix(".py")
    spec = importlib.util.spec_from_file_location(name, EXAMPLES / script)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # tool workers resolve functions by module name
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("script", "mode"), MODES.items())
def test_example_runs_in_its_documented_mode(script, mode):
    module = _load(script)
    payload, workers = serialize_agent(getattr(module, "agent", None) or module.factual_agent)

    assert payload["mode"] == mode
    if mode == "passthrough":
        assert [w.func for w in workers] == [None]  # the runtime fills in the factory


def test_every_example_is_checked():
    scripts = {str(path.relative_to(EXAMPLES)) for path in EXAMPLES.rglob("*.py")}

    assert scripts == set(MODES) | HELPERS


def test_every_example_folder_has_a_readme():
    folders = [path for path in EXAMPLES.iterdir() if path.is_dir() and path.name[:2].isdigit()]

    assert folders
    assert [f.name for f in folders if not (f / "README.md").exists()] == []


# ── Ports of the ADK examples ────────────────────────────────────────────


def test_every_adk_example_has_a_port():
    adk = {path.name for path in (EXAMPLES.parent / "adk").glob("[0-9][0-9]_*.py")}

    assert set(PORTS) == adk


def test_ports_never_share_a_worker_name():
    # Two examples running at once would take each other's tasks.
    names = [
        worker.name
        for script in PORTS
        for agent in vars(_load(script)).values()
        if getattr(type(agent), "__name__", "") in ("Agent", "StrandsAgentFactory")
        for worker in serialize_agent(agent)[1]
    ]

    assert sorted(names) == sorted(set(names))


class _Script(Model):
    """Calls the scripted tools for the agent's system prompt, then replies with text."""

    def __init__(self, turns, prompts):
        self.turns = turns  # [(system prompt fragment, tool name, input) or (fragment, text)
        # or (fragment, [(tool name, input), ...]) for several calls in one turn]
        self.prompts = prompts  # every (system prompt, last message text) the model received

    def update_config(self, **model_config):
        pass

    def get_config(self):
        return {"model_id": "scripted"}

    async def structured_output(self, output_model, prompt, system_prompt=None, **kwargs):
        raise NotImplementedError
        yield  # pragma: no cover

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
        text = "\n".join(block["text"] for block in messages[-1]["content"] if "text" in block)
        self.prompts.append((system_prompt or "", text, json.dumps(messages, default=str)))
        turn = next((t for t in self.turns if t[0] in (system_prompt or "")), None)
        if turn is not None:
            self.turns.remove(turn)
        yield {"messageStart": {"role": "assistant"}}
        calls = []
        if turn is not None:
            calls = [turn[1:]] if len(turn) == 3 else turn[1] if isinstance(turn[1], list) else []
        if calls:
            for i, (name, tool_input) in enumerate(calls):
                tool_use = {"name": name, "toolUseId": f"c{len(self.prompts)}-{i}"}
                yield {"contentBlockStart": {"start": {"toolUse": tool_use}}}
                yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(tool_input)}}}}
                yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "tool_use"}}
        else:
            reply = turn[1] if turn is not None else f"reply {len(self.prompts)}"
            yield {"contentBlockDelta": {"delta": {"text": reply}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "end_turn"}}
        yield {
            "metadata": {
                "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
                "metrics": {"latencyMs": 1},
            }
        }


def _run(script, turns=()):
    """Run an example's agent as its worker would; return (result, prompts)."""
    module = _load(script)
    turns, prompts = list(turns), []
    module.make_model = lambda **kwargs: _Script(turns, prompts)
    result = module.agent.factory()("the task")
    assert turns == [], "the example never made these scripted calls"
    return result, prompts


def _order(graph_result):
    return [node.node_id for node in graph_result.execution_order]


@pytest.mark.parametrize("script", [name for name in PORTS if name[:2] not in TRANSLATED_PORTS | {"03", "30"}])
def test_port_runs_to_completion(script):
    result, prompts = _run(script)

    assert prompts
    assert getattr(result, "status", None) is None or result.status.value == "completed"


@pytest.mark.parametrize("script", ["03_structured_output.py", "30_thinking_config.py"])
def test_port_with_a_special_model_builds(script):
    assert _load(script).agent.factory().name


def test_thinking_config_turns_on_openai_reasoning(monkeypatch):
    pytest.importorskip("openai")
    monkeypatch.setenv("STRANDS_MODEL", "openai/gpt-6-luna")

    config = _load("30_thinking_config.py").make_thinking_model().get_config()
    assert config["model_id"] == "gpt-6-luna"
    assert config["params"] == {"reasoning": {"effort": "medium"}}


@pytest.mark.parametrize(
    ("script", "order"),
    [
        ("07_output_key_state.py", ["analysis_results", "chart_suggestions", "report"]),
        ("11_sequential_agent.py", ["researcher", "writer", "editor"]),
        ("13_loop_agent.py", ["writer", "critic"] * 3),
        ("20_blog_writer.py", ["blog_researcher", "blog_writer", "blog_editor"]),
        ("24_planner.py", ["plan", "report"]),
        ("27_security_agent.py", ["red_team_agent", "target_agent", "security_evaluator"]),
        (
            "28_movie_pipeline.py",
            ["concept_developer", "scriptwriter", "visual_director", "audio_designer", "producer"],
        ),
        ("32_nested_strategies.py", ["research_phase", "summary"]),
        ("34_ml_engineering.py", ["data_analyst", "exploration", "evaluator", "refinement", "reporter"]),
    ],
)
def test_graph_runs_its_nodes_in_order(script, order):
    result, _ = _run(script)

    assert _order(result) == order


def test_ml_refinement_runs_two_rounds():
    result, _ = _run("34_ml_engineering.py")

    assert _order(result.results["refinement"].result) == ["optimizer", "validator"] * 2


@pytest.mark.parametrize(
    ("script", "last_prompt", "sources"),
    [
        ("07_output_key_state.py", "report coordinator", ["analysis_results", "chart_suggestions"]),
        ("27_security_agent.py", "security evaluator", ["red_team_agent", "target_agent"]),
        (
            "28_movie_pipeline.py",
            "You are the producer",
            ["concept_developer", "scriptwriter", "visual_director", "audio_designer"],
        ),
        ("34_ml_engineering.py", "technical writer", ["data_analyst", "exploration", "evaluator", "refinement"]),
    ],
)
def test_last_node_sees_every_earlier_node(script, last_prompt, sources):
    _, prompts = _run(script)

    (seen,) = [text for system, text, _ in prompts if last_prompt in system]
    assert [source for source in sources if f"From {source}:" not in seen] == []


def test_loop_writer_keeps_its_earlier_drafts():
    _, prompts = _run("13_loop_agent.py", [("You are a writer", "first draft"), ("poetry critic", "more autumn")])

    second_round = [history for system, _, history in prompts if "You are a writer" in system][1]
    assert "first draft" in second_round and "more autumn" in second_round


def test_swarm_hands_off_and_returns():
    result, _ = _run(
        "04_sub_agents.py",
        [
            ("travel planning coordinator", "handoff_to_agent", {"agent_name": "flight_specialist", "message": "go"}),
            ("flight specialist", "handoff_to_agent", {"agent_name": "strands_travel_coordinator", "message": "done"}),
        ],
    )

    assert [node.node_id for node in result.node_history] == [
        "strands_travel_coordinator",
        "flight_specialist",
        "strands_travel_coordinator",
    ]


def test_swarm_follows_the_first_of_several_handoffs():
    # Strands alone follows the last one, so the specialists before it never run.
    handoffs = [
        ("handoff_to_agent", {"agent_name": name, "message": "go"})
        for name in ("travel_advisory_specialist", "flight_specialist", "hotel_specialist")
    ]
    result, _ = _run("04_sub_agents.py", [("travel planning coordinator", handoffs)])

    assert [node.node_id for node in result.node_history] == [
        "strands_travel_coordinator",
        "travel_advisory_specialist",
    ]


def test_handoff_ends_the_turn():
    # Strands alone calls the model again, which can keep handing off until a time limit.
    _, prompts = _run(
        "22_transfer_control.py",
        [("research coordinator", "handoff_to_agent", {"agent_name": "data_collector", "message": "go"})],
    )

    assert len([system for system, _, _ in prompts if "research coordinator" in system]) == 1


def test_coordinator_cannot_restart_finished_research():
    go = {"agent_name": "data_collector", "message": "go"}
    result, prompts = _run(
        "22_transfer_control.py",
        [
            ("research coordinator", "handoff_to_agent", go),
            ("data collection", "handoff_to_agent", {"agent_name": "analyst", "message": "data"}),
            ("data analyst", "handoff_to_agent", {"agent_name": "summarizer", "message": "analysis"}),
            ("You are a summarizer", "handoff_to_agent", {"agent_name": "research_coordinator", "message": "summary"}),
            ("research coordinator", "handoff_to_agent", go),
        ],
    )

    order = ["research_coordinator", "data_collector", "analyst", "summarizer", "research_coordinator"]
    assert [node.node_id for node in result.node_history] == order
    assert "Write the final answer now." in prompts[-1][2]


def test_transfer_control_blocks_only_the_listed_handoffs():
    result, prompts = _run(
        "22_transfer_control.py",
        [
            ("research coordinator", "handoff_to_agent", {"agent_name": "data_collector", "message": "go"}),
            ("data collection", "handoff_to_agent", {"agent_name": "research_coordinator", "message": "back"}),
            ("data collection", "handoff_to_agent", {"agent_name": "analyst", "message": "go"}),
        ],
    )

    assert [node.node_id for node in result.node_history] == ["research_coordinator", "data_collector", "analyst"]
    assert any("You can't hand off to research_coordinator." in history for _, _, history in prompts)


def test_discount_policy_blocks_large_discounts():
    turns = [("", "apply_discount", {"customer_id": "C001", "discount_percent": 30})]
    _, prompts = _run("14_callbacks.py", turns)
    assert "need a manager's approval" in prompts[-1][2]

    turns = [("", "apply_discount", {"customer_id": "C001", "discount_percent": 10})]
    _, prompts = _run("14_callbacks.py", turns)
    assert "need a manager's approval" not in prompts[-1][2]


def test_secure_responder_never_receives_or_returns_raw_data():
    result, prompts = _run(
        "25_camel_security.py",
        [
            ("customer service agent", "get_redacted_user", {"user_id": "U001"}),
            ("data collection agent", "fetch_user_data", {"user_id": "U001"}),
            ("data collection agent", "ssn 1234, balance 15000"),
            ("security validator", "ssn ***REDACTED***"),
        ],
    )

    responder = [history for system, _, history in prompts if "customer service agent" in system]
    assert "***REDACTED***" in responder[-1]
    assert "15000" not in responder[-1] and "15000" not in str(result)


def test_guardrail_masks_personal_data():
    result, _ = _run("26_safety_guardrails.py", [("", "Write to support@company.com or call 555-123-4567.")])

    assert str(result).strip() == "Write to [EMAIL REDACTED] or call [PHONE REDACTED]."


def test_shared_state_persists_between_tool_calls():
    _, prompts = _run("31_shared_state.py", [("", "add_item", {"item": "milk"}), ("", "add_item", {"item": "eggs"}), ("", "get_list", {})])

    assert "'milk', 'eggs'" in prompts[-1][2] or '"milk", "eggs"' in prompts[-1][2].replace("\\", "")


def test_rag_tools_share_documents_through_the_database(tmp_path):
    module = _load("35_rag_agent.py")
    module.DATABASE = tmp_path / "docs.db"
    for doc in module.DOCUMENTS:
        module.index_document(doc_id=doc["docId"], text=doc["text"])
    module.index_document(doc_id="guardrails", text=module.DOCUMENTS[-1]["text"])  # replaces, not duplicates

    found = module.search_knowledge_base(query='What "retry" policies are available for failed tasks?')
    assert found["documents"][0]["doc_id"] == "error-handling"
    ids = [doc["doc_id"] for doc in module.search_knowledge_base(query="guardrails", max_results=50)["documents"]]
    assert ids.count("guardrails") == 1
    assert module.search_knowledge_base(query="?!")["documents"] == []
