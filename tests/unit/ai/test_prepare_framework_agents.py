"""``AgentRuntime.prepare()`` registers framework workers the way ``start()`` does."""

from unittest.mock import MagicMock, patch

import pytest

from conductor.ai.agents.frameworks.serializer import WorkerInfo
from conductor.ai.agents.runtime._worker_entries import (
    GraphWorkerEntry,
    PassthroughWorkerEntry,
    ToolWorkerEntry,
)
from conductor.ai.agents.runtime.config import AgentConfig
from conductor.ai.agents.runtime.runtime import AgentRuntime
from conductor.client.configuration.configuration import Configuration


def lookup(term: str) -> str:
    return term


def _worker(func, name="worker"):
    return WorkerInfo(name=name, description="", input_schema={}, func=func)


@pytest.fixture
def runtime():
    runtime = AgentRuntime.__new__(AgentRuntime)
    runtime._config = AgentConfig()
    runtime._conductor_config = Configuration(server_api_url="http://testserver:8080/api")
    runtime._auth_key = runtime._auth_secret = None
    runtime._registered_tool_names = set()
    runtime._workers_started = False
    runtime._worker_start_lock = MagicMock()
    runtime._worker_manager = MagicMock()
    return runtime


def _prepare(runtime, framework, raw_config, workers, agent=None):
    """The function ``prepare()`` registers for a serialized framework agent."""
    serializer = "conductor.ai.agents.frameworks.serializer"
    with (
        patch(f"{serializer}.detect_framework", return_value=framework),
        patch(f"{serializer}.serialize_agent", return_value=(raw_config, workers)),
        patch("conductor.ai.agents.runtime._worker_entries.probe_spawn_safety"),
        patch("conductor.client.worker.worker_task.worker_task") as worker_task,
    ):
        runtime.prepare(agent or MagicMock())
    ((registered,), _) = worker_task.return_value.call_args
    return registered


@pytest.mark.parametrize("framework", ["langgraph", "langchain", "strands"])
def test_passthrough_agent_gets_its_framework_worker(runtime, framework):
    agent_worker = _worker(None)

    registered = _prepare(runtime, framework, {}, [agent_worker])

    assert isinstance(registered, PassthroughWorkerEntry)


def test_claude_agent_gets_its_framework_worker(runtime):
    options = pytest.importorskip("claude_code_sdk").ClaudeCodeOptions()

    registered = _prepare(runtime, "claude_agent_sdk", {}, [_worker(None)], agent=options)

    assert isinstance(registered, PassthroughWorkerEntry)


def test_graph_agent_gets_graph_workers(runtime):
    registered = _prepare(runtime, "langgraph", {"_graph": {}}, [_worker(lookup)])

    assert isinstance(registered, GraphWorkerEntry)


def test_tools_of_a_translated_agent_get_tool_workers(runtime):
    registered = _prepare(runtime, "google_adk", {}, [_worker(lookup)])

    assert isinstance(registered, ToolWorkerEntry)


def test_polling_waits_for_the_first_start(runtime):
    for workers in ([_worker(None)], [_worker(lookup)]):
        _prepare(runtime, "strands", {}, workers)

    runtime._worker_manager.start.assert_not_called()
    # start() begins polling for names it hasn't seen, so prepare() must not claim them.
    assert runtime._registered_tool_names == set()
