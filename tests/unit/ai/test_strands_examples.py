"""Every Strands example serializes in the mode its README documents.

Loads each script under examples/agents/strands, takes its module-level ``agent`` (what it
passes to AgentRuntime), and checks the payload's mode. Nothing reaches a server or a model.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

pytest.importorskip("strands")

from conductor.ai.agents.frameworks.serializer import serialize_agent

EXAMPLES = Path(__file__).resolve().parents[3] / "examples" / "agents" / "strands"

MODES = {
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
HELPERS = {"example_model.py", "04-mcp-tools/weather_server.py", "14-deploy-and-serve/run_by_name.py"}


def _load(script: str):
    name = "strands_example_" + script.replace("/", "_").replace("-", "_").removesuffix(".py")
    spec = importlib.util.spec_from_file_location(name, EXAMPLES / script)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # tool workers resolve functions by module name
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("script", "mode"), MODES.items())
def test_example_runs_in_its_documented_mode(script, mode, monkeypatch):
    monkeypatch.delenv("STRANDS_MODEL", raising=False)  # the default, Bedrock, builds offline

    payload, workers = serialize_agent(_load(script).agent)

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
