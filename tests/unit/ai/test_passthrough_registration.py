# sdk/python/tests/unit/test_passthrough_registration.py
"""Tests for passthrough worker registration path in runtime.py."""

import os
import pytest
from unittest.mock import MagicMock, patch, call  # noqa: F401


def _make_graph():
    graph = MagicMock()
    type(graph).__name__ = "CompiledStateGraph"
    graph.name = "test_graph"
    return graph


class TestSerializeAgentDispatching:
    def test_langgraph_dispatches_to_serialize_langgraph(self):
        from conductor.ai.agents.frameworks.serializer import serialize_agent

        graph = _make_graph()

        with patch("conductor.ai.agents.frameworks.langgraph.serialize_langgraph") as mock_serialize:
            mock_serialize.return_value = ({"name": "test_graph"}, [])
            serialize_agent(graph)
            mock_serialize.assert_called_once_with(graph)

    def test_langchain_dispatches_to_serialize_langchain(self):
        pytest.importorskip("langchain_core", reason="langchain_core not installed")
        from conductor.ai.agents.frameworks.serializer import serialize_agent

        executor = MagicMock()
        type(executor).__name__ = "AgentExecutor"

        with patch("conductor.ai.agents.frameworks.langchain.serialize_langchain") as mock_serialize:
            mock_serialize.return_value = ({"name": "my_exec"}, [])
            serialize_agent(executor)
            mock_serialize.assert_called_once_with(executor)

    def test_claude_agent_sdk_dispatches_to_serialize_claude_agent_sdk(self):
        from conductor.ai.agents.frameworks.serializer import serialize_agent

        options = MagicMock()
        type(options).__name__ = "ClaudeCodeOptions"

        with patch(
            "conductor.ai.agents.frameworks.claude_agent_sdk.serialize_claude_agent_sdk"
        ) as mock_serialize:
            mock_serialize.return_value = ({"name": "test_agent"}, [])
            serialize_agent(options)
            mock_serialize.assert_called_once_with(options)


class TestPassthroughTaskDef:
    def test_passthrough_task_def_has_no_timeout(self):
        from conductor.ai.agents.runtime.runtime import _passthrough_task_def

        td = _passthrough_task_def("my_graph")

        assert td.timeout_seconds == 0
        assert td.response_timeout_seconds == 10
        assert td.name == "my_graph"


def _passthrough_entry(credential_names):
    """A PassthroughWorkerEntry with a picklable payload, as the spawn probe needs."""
    from conductor.ai.agents.runtime._worker_entries import PassthroughWorkerEntry

    return PassthroughWorkerEntry(
        "conductor.ai.agents.frameworks.langgraph",
        "make_langgraph_worker",
        {"graph": "stand-in"},
        "my_graph",
        "http://testserver:8080/api",
        "my_key",
        "my_secret",
        credential_names=credential_names,
    )


class TestPassthroughCredentialStamping:
    """The passthrough TaskDef must carry the credential names in runtimeMetadata,
    otherwise the host never delivers the values to the worker."""

    def test_entry_exposes_credential_names_passed_to_the_factory(self):
        assert _passthrough_entry(["GITHUB_TOKEN"]).credential_names == ["GITHUB_TOKEN"]
        assert _passthrough_entry(None).credential_names is None

    def test_credential_names_survive_pickling_into_a_spawned_worker(self):
        import pickle

        entry = pickle.loads(pickle.dumps(_passthrough_entry(["GITHUB_TOKEN"])))

        assert entry.credential_names == ["GITHUB_TOKEN"]

    def test_build_passthrough_func_entry_exposes_credentials(self):
        from conductor.ai.agents.runtime.runtime import AgentRuntime
        from conductor.client.configuration.configuration import Configuration

        runtime = AgentRuntime.__new__(AgentRuntime)
        runtime._conductor_config = Configuration(server_api_url="http://testserver:8080/api")
        runtime._auth_key = "my_key"
        runtime._auth_secret = "my_secret"

        entry = runtime._build_passthrough_func(
            MagicMock(), "langgraph", "my_graph", credentials=["GITHUB_TOKEN"]
        )

        assert entry.credential_names == ["GITHUB_TOKEN"]

    @pytest.mark.parametrize(
        ("credential_names", "runtime_metadata"),
        [(["GITHUB_TOKEN", "OPENAI_API_KEY"], ["GITHUB_TOKEN", "OPENAI_API_KEY"]), (None, None)],
    )
    def test_register_passthrough_worker_stamps_runtime_metadata(
        self, credential_names, runtime_metadata
    ):
        from conductor.ai.agents.frameworks.serializer import WorkerInfo
        from conductor.ai.agents.runtime.config import AgentConfig
        from conductor.ai.agents.runtime.runtime import AgentRuntime

        runtime = AgentRuntime.__new__(AgentRuntime)
        runtime._config = AgentConfig(auto_start_workers=False)
        worker = WorkerInfo(
            name="my_graph",
            description="",
            input_schema={},
            func=_passthrough_entry(credential_names),
        )

        with patch("conductor.client.worker.worker_task.worker_task") as mock_worker_task:
            runtime._register_passthrough_worker(worker)

        task_def = mock_worker_task.call_args.kwargs["task_def"]
        assert task_def.name == "my_graph"
        assert task_def.runtime_metadata == runtime_metadata


class TestSerializeAgentFuncPlaceholder:
    def test_serialize_langgraph_returns_func_none_placeholder(self):
        """serialize_langgraph returns func=None; _build_passthrough_func fills it later.
        This test documents the design: serialize_agent() is only called for rawConfig,
        and _build_passthrough_func() provides the actual pre-wrapped worker func.
        """
        from conductor.ai.agents.frameworks.serializer import serialize_agent

        graph = MagicMock()
        type(graph).__name__ = "CompiledStateGraph"
        graph.name = "test_graph"

        with patch("conductor.ai.agents.frameworks.langgraph.serialize_langgraph") as mock_sl:
            mock_sl.return_value = (
                {"name": "test_graph"},
                [MagicMock(name="test_graph", func=None)],
            )
            _, workers = serialize_agent(graph)

        # func=None is expected here — it is a placeholder
        assert workers[0].func is None  # filled by _build_passthrough_func before registration


class TestBuildPassthroughFunc:
    def test_build_passthrough_func_passes_auth_to_langgraph_worker(self):
        """Verifies auth_key/auth_secret (not key_id/key_secret) are passed."""
        from conductor.ai.agents.runtime.runtime import AgentRuntime
        from conductor.ai.agents.runtime.config import AgentConfig

        config = AgentConfig()

        graph = MagicMock()
        type(graph).__name__ = "CompiledStateGraph"

        # Build a minimal runtime just to call _build_passthrough_func. The
        # factory is now deferred into a picklable PassthroughWorkerEntry
        # (idea-5 spawn safety) and runs on first task — invoke the entry to
        # verify the full propagation.
        runtime = AgentRuntime.__new__(AgentRuntime)
        runtime._config = config
        # New contract: connection comes from the Configuration-derived attrs.
        from conductor.client.configuration.configuration import Configuration

        runtime._conductor_config = Configuration(server_api_url="http://testserver:8080/api")
        runtime._auth_key = "my_key"
        runtime._auth_secret = "my_secret"
        entry = runtime._build_passthrough_func(graph, "langgraph", "test_graph")

        with patch("conductor.ai.agents.frameworks.langgraph.make_langgraph_worker") as mock_worker:
            mock_worker.return_value = MagicMock()
            entry(MagicMock())

        mock_worker.assert_called_once_with(
            graph,
            "test_graph",
            "http://testserver:8080/api",
            "my_key",
            "my_secret",
            credential_names=None,
        )

    def test_build_passthrough_func_passes_credentials_to_langgraph_worker(self):
        """Verifies credential_names are forwarded to the worker factory."""
        from conductor.ai.agents.runtime.runtime import AgentRuntime
        from conductor.ai.agents.runtime.config import AgentConfig

        config = AgentConfig()

        graph = MagicMock()
        type(graph).__name__ = "CompiledStateGraph"

        runtime = AgentRuntime.__new__(AgentRuntime)
        runtime._config = config
        # New contract: connection comes from the Configuration-derived attrs.
        from conductor.client.configuration.configuration import Configuration

        runtime._conductor_config = Configuration(server_api_url="http://testserver:8080/api")
        runtime._auth_key = "my_key"
        runtime._auth_secret = "my_secret"
        entry = runtime._build_passthrough_func(
            graph,
            "langgraph",
            "test_graph",
            credentials=["GITHUB_TOKEN"],
        )

        with patch("conductor.ai.agents.frameworks.langgraph.make_langgraph_worker") as mock_worker:
            mock_worker.return_value = MagicMock()
            entry(MagicMock())

        mock_worker.assert_called_once_with(
            graph,
            "test_graph",
            "http://testserver:8080/api",
            "my_key",
            "my_secret",
            credential_names=["GITHUB_TOKEN"],
        )

    def test_build_passthrough_func_passes_auth_to_claude_agent_sdk_worker(self):
        from conductor.ai.agents.runtime.runtime import AgentRuntime
        from conductor.ai.agents.runtime.config import AgentConfig

        config = AgentConfig()

        claude_sdk = pytest.importorskip("claude_code_sdk")
        options = claude_sdk.ClaudeCodeOptions(system_prompt="hello", max_turns=4)

        runtime = AgentRuntime.__new__(AgentRuntime)
        runtime._config = config
        # New contract: connection comes from the Configuration-derived attrs.
        from conductor.client.configuration.configuration import Configuration

        runtime._conductor_config = Configuration(server_api_url="http://testserver:8080/api")
        runtime._auth_key = "my_key"
        runtime._auth_secret = "my_secret"
        # Options travel as a plain-config dict inside a PassthroughWorkerEntry
        # (ClaudeCodeOptions is never picklable as-is — debug_stderr) and are
        # rebuilt in the worker process; invoke the entry to verify the chain.
        entry = runtime._build_passthrough_func(options, "claude_agent_sdk", "test_agent")

        with patch(
            "conductor.ai.agents.frameworks.claude_agent_sdk.make_claude_agent_sdk_worker"
        ) as mock_worker:
            mock_worker.return_value = MagicMock()
            entry(MagicMock())

        mock_worker.assert_called_once()
        called_options = mock_worker.call_args.args[0]
        assert called_options.system_prompt == "hello"
        assert called_options.max_turns == 4
        assert mock_worker.call_args.args[1:] == (
            "test_agent",
            "http://testserver:8080/api",
            "my_key",
            "my_secret",
        )
        assert mock_worker.call_args.kwargs == {"credential_names": None}


class TestClaudeCodeAgentRegistration:
    """Regression tests for idea-19: the two ``is_claude_code`` branches in
    ``_register_workers`` must route through ``_build_passthrough_func``
    (a picklable ``PassthroughWorkerEntry``) instead of building the
    ``tool_worker`` closure eagerly in the parent process, which is never
    picklable under the SDK's default ``spawn`` start method.
    """

    def _make_runtime(self, auto_start_workers=False):
        from conductor.ai.agents.runtime.runtime import AgentRuntime
        from conductor.ai.agents.runtime.config import AgentConfig
        from conductor.client.configuration.configuration import Configuration

        runtime = AgentRuntime.__new__(AgentRuntime)
        runtime._config = AgentConfig(auto_start_workers=auto_start_workers)
        runtime._conductor_config = Configuration(server_api_url="http://testserver:8080/api")
        runtime._auth_key = "my_key"
        runtime._auth_secret = "my_secret"
        return runtime

    def test_register_workers_top_level_claude_code_uses_passthrough_entry(self):
        pytest.importorskip("claude_code_sdk")
        from conductor.ai.agents.agent import Agent
        from conductor.ai.agents.runtime._worker_entries import PassthroughWorkerEntry

        agent = Agent(name="reviewer", model="claude-code/sonnet")
        runtime = self._make_runtime()

        with patch.object(runtime, "_register_passthrough_worker") as mock_register:
            runtime._register_workers(agent)

        mock_register.assert_called_once()
        worker = mock_register.call_args.args[0]
        assert worker.name == "reviewer"
        assert isinstance(worker.func, PassthroughWorkerEntry)

    def test_register_workers_nested_claude_code_sub_agent_uses_passthrough_entry(self):
        pytest.importorskip("claude_code_sdk")
        from conductor.ai.agents.agent import Agent
        from conductor.ai.agents.runtime._worker_entries import PassthroughWorkerEntry

        sub = Agent(name="builder", model="claude-code/sonnet")
        parent = Agent(name="swarm_parent", model="anthropic/claude-sonnet-4-5", agents=[sub])
        runtime = self._make_runtime()

        with patch.object(runtime, "_register_passthrough_worker") as mock_register:
            runtime._register_workers(parent)

        mock_register.assert_called_once()
        worker = mock_register.call_args.args[0]
        assert worker.name == "builder"
        assert isinstance(worker.func, PassthroughWorkerEntry)

    def test_register_workers_claude_code_top_level_pickles_under_spawn(self):
        """The actual regression test: no SpawnSafetyError under the default
        spawn probe. Before the fix this raised PicklingError("Can't pickle
        local object make_claude_agent_sdk_worker.<locals>.tool_worker")."""
        pytest.importorskip("claude_code_sdk")
        from conductor.ai.agents.agent import Agent
        from conductor.client.automator.task_handler import _decorated_functions

        agent = Agent(name="reviewer2", model="claude-code/sonnet")
        runtime = self._make_runtime()

        try:
            runtime._register_workers(agent)
        finally:
            # Real registration reaches worker_task -> register_decorated_fn,
            # which writes into this process-wide registry — clean up so
            # other tests (e.g. test_worker_manager.py) see it empty again.
            _decorated_functions.pop(("reviewer2", None), None)

    def test_register_workers_claude_code_nested_pickles_under_spawn(self):
        """Same regression test, nested sub-agent shape (mirrors `builder` in
        06_github_issue_swarm.py)."""
        pytest.importorskip("claude_code_sdk")
        from conductor.ai.agents.agent import Agent
        from conductor.client.automator.task_handler import _decorated_functions

        sub = Agent(name="builder2", model="claude-code/sonnet")
        parent = Agent(name="swarm_parent2", model="anthropic/claude-sonnet-4-5", agents=[sub])
        runtime = self._make_runtime()

        try:
            runtime._register_workers(parent)
        finally:
            _decorated_functions.pop(("builder2", None), None)


def _make_fake_task(workflow_instance_id="wf-123", prompt="test prompt", runtime_metadata=None):
    """Build a minimal Conductor-like Task object for passthrough worker tests.

    The host delivers resolved secrets on ``Task.runtimeMetadata`` (wire-only).
    """
    task = MagicMock()
    task.workflow_instance_id = workflow_instance_id
    task.task_id = "task-abc"
    task.input_data = {"prompt": prompt}
    task.runtime_metadata = runtime_metadata or {}
    return task


class TestLangchainWorkerCredentialInjection:
    """Verify that make_langchain_worker actually injects credentials into os.environ."""

    pytestmark = pytest.mark.skipif(
        not __import__("importlib").util.find_spec("langchain_core"),
        reason="langchain_core not installed",
    )

    def test_closure_credentials_injected_into_environ(self):
        """When credential_names are passed, the worker reads the host-delivered
        values off Task.runtimeMetadata and injects them into os.environ before
        calling executor.invoke(), and cleans up after."""
        from conductor.ai.agents.frameworks.langchain import make_langchain_worker

        captured_env = {}

        def fake_invoke(input_dict, **kwargs):
            # Capture what's in os.environ when the executor runs
            captured_env["GITHUB_TOKEN"] = os.environ.get("GITHUB_TOKEN")
            return {"output": "token found"}

        executor = MagicMock()
        executor.invoke.side_effect = fake_invoke

        worker_fn = make_langchain_worker(
            executor,
            "test_lc",
            "http://s:8080",
            "k",
            "s",
            credential_names=["GITHUB_TOKEN"],
        )

        task = _make_fake_task(runtime_metadata={"GITHUB_TOKEN": "ghp_test123"})
        result = worker_fn(task)

        # The executor saw the credential during invocation
        assert captured_env["GITHUB_TOKEN"] == "ghp_test123"
        # Credential was cleaned up after execution
        assert "GITHUB_TOKEN" not in os.environ
        # Task completed successfully
        assert result.status.name == "COMPLETED"

    def test_closure_credentials_used_even_when_workflow_registry_empty(self):
        """The closure path works even if _workflow_credentials has no entry for
        this execution_id — proving it avoids the race condition."""
        from conductor.ai.agents.frameworks.langchain import make_langchain_worker
        from conductor.ai.agents.runtime._dispatch import (
            _workflow_credentials,
            _workflow_credentials_lock,
        )

        # Ensure _workflow_credentials has NO entry for this workflow
        with _workflow_credentials_lock:
            _workflow_credentials.pop("wf-123", None)

        captured_env = {}

        def fake_invoke(input_dict, **kwargs):
            captured_env["MY_SECRET"] = os.environ.get("MY_SECRET")
            return {"output": "ok"}

        executor = MagicMock()
        executor.invoke.side_effect = fake_invoke

        worker_fn = make_langchain_worker(
            executor,
            "test_lc",
            "http://s:8080",
            "k",
            "s",
            credential_names=["MY_SECRET"],
        )

        task = _make_fake_task(runtime_metadata={"MY_SECRET": "s3cr3t"})
        result = worker_fn(task)

        # Even with empty _workflow_credentials, the closure names were used
        assert captured_env["MY_SECRET"] == "s3cr3t"
        assert "MY_SECRET" not in os.environ
        assert result.status.name == "COMPLETED"

    def test_no_credentials_means_no_injection(self):
        """When credential_names is None/empty and _workflow_credentials is empty,
        the worker runs without touching credentials."""
        from conductor.ai.agents.frameworks.langchain import make_langchain_worker
        from conductor.ai.agents.runtime._dispatch import (
            _workflow_credentials,
            _workflow_credentials_lock,
        )

        # Ensure _workflow_credentials is also empty
        with _workflow_credentials_lock:
            _workflow_credentials.pop("wf-123", None)

        executor = MagicMock()
        executor.invoke.return_value = {"output": "no creds needed"}

        worker_fn = make_langchain_worker(
            executor,
            "test_lc",
            "http://s:8080",
            "k",
            "s",
            credential_names=None,
        )

        task = _make_fake_task()
        result = worker_fn(task)

        assert result.status.name == "COMPLETED"

    # Full extraction path tests moved to test_credential_injection_integration.py
    # which uses real LangChain tools, real serialize_agent, real Conductor Tasks.
