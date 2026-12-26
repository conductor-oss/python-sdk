"""Strands Agents support: detection, translate and passthrough payloads, and the worker.

Agents are real strands.Agent objects. The passthrough worker runs them against a scripted
Model subclass, so nothing reaches a model provider. The expected payloads are the
StrandsNormalizer fixtures from the conductor server repo (tests/ai/fixtures/strands).
"""

import functools
import json
import os
import pickle
from pathlib import Path
from unittest.mock import MagicMock, patch

from typing import Annotated, List, Literal, Optional

import pytest

pytest.importorskip("strands")

from pydantic import BaseModel
from strands import Agent, ModelRetryStrategy, tool
from strands.agent.agent_result import AgentResult
from strands.agent.conversation_manager import NullConversationManager, SlidingWindowConversationManager
from strands.handlers.callback_handler import null_callback_handler
from strands.hooks import BeforeToolCallEvent, HookProvider, HookRegistry
from strands.middleware import ExecuteToolStage
from strands.models import ModelRouter
from strands.models.anthropic import AnthropicModel
from strands.models.bedrock import BedrockModel
from strands.models.model import Model
from strands.models.openai import OpenAIModel
from strands.multiagent import GraphBuilder, Swarm
from strands.plugins import Plugin
from strands.session.file_session_manager import FileSessionManager
from strands.telemetry.metrics import EventLoopMetrics
from strands.tools.executors import SequentialToolExecutor
from strands.tools.tools import PythonAgentTool

from conductor.ai.agents.frameworks import strands as strands_fw
from conductor.ai.agents.frameworks.serializer import detect_framework, serialize_agent
from conductor.ai.agents.runtime._dispatch import make_tool_worker
from conductor.ai.agents.runtime._worker_entries import (
    FunctionRef,
    PassthroughWorkerEntry,
    probe_spawn_safety,
)
from conductor.ai.agents.runtime.runtime import AgentRuntime
from conductor.client.configuration.configuration import Configuration
from conductor.ai.agents.frameworks.strands import (
    make_strands_worker,
    serialize_strands,
    strands_agent,
    translation_blockers,
)

FIXTURES = Path(__file__).parent.parent.parent / "ai" / "fixtures" / "strands"

LOOKUP_SCHEMA = {
    "type": "object",
    "properties": {"term": {"type": "string"}},
    "required": ["term"],
}


# ── Module-level tools and factories (workers import them by qualified name) ──


@tool(inputSchema=LOOKUP_SCHEMA)
def lookup(term: str) -> str:
    """Look up a term."""
    return f"definition of {term}"


@tool
async def lookup_async(term: str) -> str:
    """Look up a term, asynchronously."""
    return term


@tool(context=True)
def lookup_with_context(term: str, tool_context) -> str:
    """Look up a term with the tool context."""
    return term


@tool
def lookup_with_agent(term: str, agent) -> str:
    """Look up a term with the agent."""
    return term


@tool(context=True)
def ask_approval(tool_context) -> str:
    """Ask a human to approve."""
    return str(tool_context.interrupt("approval", reason="Delete the file?"))


@tool
def lookup_annotated(term: Annotated[str, "The term"], limit: Optional[int] = None, tags: Optional[List[str]] = None) -> str:
    """Look up a term with optional filters."""
    return term


@tool
def answer_with_context(question: str, context: str) -> str:
    """Answer using the given context."""
    return context


@tool
def count_with_ctx(n: int, ctx: dict) -> int:
    """Count with a ctx argument."""
    return n


class Item(BaseModel):
    name: str


@tool
def order_item(item: Item) -> str:
    """Order an item."""
    return item.name


@tool
def search(query: str, limit: int, mode: Literal["fast", "deep"] = "fast") -> str:
    """Search the catalog."""
    return query


@tool
def find_item(name: str) -> Item:
    """Find an item."""
    return Item(name=name)


@tool
def lookup_streaming(term: str):
    """Look up a term, streaming results."""
    yield term


@tool
async def lookup_streaming_async(term: str):
    """Look up a term, streaming results asynchronously."""
    yield term


def _non_decorated_tool():
    """A tool that isn't an @tool function, as MCP and module tools are."""
    spec = {"name": "remote_lookup", "description": "Remote.", "inputSchema": {"json": LOOKUP_SCHEMA}}
    return PythonAgentTool("remote_lookup", spec, lambda tool_use, **kwargs: None)


class ScriptedModel(Model):
    """Replies with canned turns: {"text": ...} or {"tool": name, "input": {...}}."""

    def __init__(self, turns, model_id="scripted"):
        self.turns = list(turns)
        self.config = {"model_id": model_id}

    def update_config(self, **model_config):
        self.config.update(model_config)

    def get_config(self):
        return self.config

    async def structured_output(self, output_model, prompt, system_prompt=None, **kwargs):
        raise NotImplementedError
        yield  # pragma: no cover

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
        turn = self.turns.pop(0)
        if "raise" in turn:
            raise RuntimeError(turn["raise"])
        yield {"messageStart": {"role": "assistant"}}
        if "text" in turn:
            yield {"contentBlockDelta": {"delta": {"text": turn["text"]}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "end_turn"}}
        else:
            yield {"contentBlockStart": {"start": {"toolUse": {"name": turn["tool"], "toolUseId": "call-1"}}}}
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(turn["input"])}}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "tool_use"}}
        yield {
            "metadata": {
                "usage": {"inputTokens": 10, "outputTokens": 5, "totalTokens": 15},
                "metrics": {"latencyMs": 1},
            }
        }


BUILDS = []


def build_research_agent(session_id=None):
    BUILDS.append({"session_id": session_id, "token": os.environ.get("RESEARCH_TOKEN")})
    return Agent(
        name="research_assistant",
        model=ScriptedModel([{"tool": "lookup", "input": {"term": "durable"}}, {"text": "done"}]),
        tools=[lookup],
    )


def build_without_session_arg():
    return Agent(name="plain", model=ScriptedModel([{"text": "hi"}]), callback_handler=None)


def build_interrupting_agent():
    return Agent(
        name="approver",
        model=ScriptedModel([{"tool": "ask_approval", "input": {}}]),
        tools=[ask_approval],
        callback_handler=None,
    )


def build_not_an_agent():
    return "not an agent"


def build_swarm():
    return Swarm([Agent(name="solo", model=ScriptedModel([{"text": "swarm done"}]), callback_handler=None)])


def build_failing_swarm():
    return Swarm([Agent(name="solo", model=ScriptedModel([{"raise": "provider exploded"}]), callback_handler=None)])


def build_interrupting_swarm():
    return Swarm([build_interrupting_agent()])


def build_graph_with_a_swarm_inside():
    # No callback_handler: these agents get Strands' console printer.
    builder = GraphBuilder()
    builder.add_node(Swarm([Agent(name="inner", model=ScriptedModel([{"text": "inner done"}]))]), "team")
    builder.add_node(Agent(name="outer", model=ScriptedModel([{"text": "outer done"}])), "last")
    builder.add_edge("team", "last")
    builder.set_max_node_executions(5)
    return builder.build()


class _RemoteAgent:
    """A non-Agent Graph node, such as an A2AAgent (satisfies strands' AgentBase)."""

    name = "remote"

    def __call__(self, prompt=None, **kwargs):
        raise NotImplementedError

    async def invoke_async(self, prompt=None, **kwargs):
        return AgentResult(
            stop_reason="end_turn",
            message={"role": "assistant", "content": [{"text": "remote done"}]},
            metrics=EventLoopMetrics(),
            state={},
        )

    async def stream_async(self, prompt=None, **kwargs):
        yield {"result": await self.invoke_async(prompt, **kwargs)}


def build_graph_with_remote_node():
    builder = GraphBuilder()
    builder.add_node(Agent(name="local", model=ScriptedModel([{"text": "local done"}]), callback_handler=None), "local")
    builder.add_node(_RemoteAgent(), "remote")
    builder.add_edge("local", "remote")
    builder.set_max_node_executions(5)
    return builder.build()


CACHED_AGENT = Agent(name="cached", model=ScriptedModel([{"text": "first"}, {"text": "second"}]), callback_handler=None)


def build_cached_agent():
    return CACHED_AGENT


def build_agent_with_long_tool_input():
    return Agent(
        name="long_input",
        model=ScriptedModel([{"tool": "lookup", "input": {"term": "x" * 5000}}, {"text": "done"}]),
        tools=[lookup],
        callback_handler=None,
    )


def build_agent_with_list_tool_input():
    return Agent(
        name="odd_input",
        model=ScriptedModel([{"tool": "lookup", "input": [1, 2]}, {"text": "done"}]),
        tools=[lookup],
        callback_handler=None,
    )


def _stub_model(class_name, config):
    """A Model whose class has an exact provider name, for providers not installed here."""

    def get_config(self):
        return dict(config)

    cls = type(
        class_name,
        (Model,),
        {
            "update_config": lambda self, **kw: None,
            "get_config": get_config,
            "structured_output": lambda self, *a, **kw: None,
            "stream": lambda self, *a, **kw: None,
        },
    )
    return cls()


def _bedrock_agent(**kwargs):
    defaults = dict(
        name="research_assistant",
        system_prompt="You are a research assistant.",
        model=BedrockModel(
            model_id="global.anthropic.claude-sonnet-4-6", temperature=0.2, max_tokens=4096
        ),
        tools=[lookup],
        callback_handler=None,
    )
    defaults.update(kwargs)
    return Agent(**defaults)


def _task(prompt="Find it", session_id="", runtime_metadata=None):
    task = MagicMock()
    task.task_id = "task-1"
    task.workflow_instance_id = "wf-1"
    task.input_data = {"prompt": prompt, "session_id": session_id}
    task.runtime_metadata = runtime_metadata or {}
    return task


# ── Detection ────────────────────────────────────────────────────────────


class TestDetection:
    def test_agent_is_strands(self):
        assert detect_framework(Agent(callback_handler=None)) == "strands"

    def test_factory_wrapper_is_strands(self):
        assert detect_framework(strands_agent(build_research_agent)) == "strands"

    def test_swarm_is_strands(self):
        swarm = Swarm([Agent(name="a", callback_handler=None), Agent(name="b", callback_handler=None)])
        assert detect_framework(swarm) == "strands"

    def test_agent_subclass_is_strands_and_rejected(self):
        agent = _CustomAgent(name="custom", model=BedrockModel(model_id="m"), callback_handler=None)
        assert detect_framework(agent) == "strands"
        with pytest.raises(ValueError, match="an Agent subclass, _CustomAgent"):
            serialize_agent(agent)

    def test_serialize_agent_dispatches_to_strands(self):
        raw, _ = serialize_agent(_bedrock_agent())
        assert raw["schema"] == "strands/v1"


# ── Translate ────────────────────────────────────────────────────────────


class TestTranslate:
    def test_payload_matches_the_server_fixture(self):
        raw, workers = serialize_strands(_bedrock_agent())

        assert raw == json.loads((FIXTURES / "translate-bedrock.json").read_text())
        assert [w.name for w in workers] == ["lookup"]
        assert workers[0].func is lookup._tool_func
        assert workers[0].input_schema == LOOKUP_SCHEMA

    def test_sends_the_schema_strands_generates_for_an_ordinary_tool(self):
        raw, workers = serialize_strands(_bedrock_agent(tools=[search]))
        [sent] = raw["agent"]["tools"]
        schema = sent["input_schema"]

        assert sent["description"] == "Search the catalog."
        assert schema["type"] == "object"
        assert {name: prop["type"] for name, prop in schema["properties"].items()} == {
            "query": "string",
            "limit": "integer",
            "mode": "string",
        }
        assert schema["properties"]["mode"]["enum"] == ["fast", "deep"]
        assert schema["required"] == ["query", "limit"]
        assert workers[0].input_schema == schema

    def test_tool_worker_is_importable_by_qualified_name(self):
        _, workers = serialize_strands(_bedrock_agent())
        ref = FunctionRef.of(workers[0].func)

        assert pickle.loads(pickle.dumps(ref)) == ref

    def test_tool_runs_through_conductors_tool_runner(self):
        _, workers = serialize_strands(_bedrock_agent())
        func = workers[0].func
        func._conductor_agent_framework_callable = True  # as _register_framework_workers does
        task = MagicMock(task_id="t", workflow_instance_id="wf", input_data={"term": "durable"})

        result = make_tool_worker(func, workers[0].name)(task)

        assert result.status.name == "COMPLETED"
        assert result.output_data == {"result": "definition of durable"}

    def test_agent_without_tools_omits_the_tools_key(self):
        raw, workers = serialize_strands(_bedrock_agent(tools=None))

        assert "tools" not in raw["agent"]
        assert workers == []

    @pytest.mark.parametrize(
        ("model", "expected"),
        [
            (
                lambda: AnthropicModel(
                    model_id="claude-sonnet-4-6",
                    max_tokens=1024,
                    params={"temperature": 0.3},
                    client_args={"api_key": "unused"},
                ),
                {"provider": "AnthropicModel", "model_id": "claude-sonnet-4-6", "temperature": 0.3, "max_tokens": 1024},
            ),
            (
                lambda: OpenAIModel(
                    model_id="gpt-5.4",
                    params={"temperature": 0.1, "max_tokens": 500},
                    client_args={"api_key": "unused"},
                ),
                {"provider": "OpenAIModel", "model_id": "gpt-5.4", "temperature": 0.1, "max_tokens": 500},
            ),
            (
                lambda: _stub_model("GeminiModel", {"model_id": "gemini-2.5-flash", "params": {"temperature": 0.5, "max_output_tokens": 256}}),
                {"provider": "GeminiModel", "model_id": "gemini-2.5-flash", "temperature": 0.5, "max_tokens": 256},
            ),
            (
                lambda: _stub_model("LiteLLMModel", {"model_id": "anthropic/claude-sonnet-4-6", "params": {"temperature": 0.0}}),
                {"provider": "LiteLLMModel", "model_id": "anthropic/claude-sonnet-4-6", "temperature": 0.0},
            ),
            (
                lambda: _stub_model("OllamaModel", {"model_id": "llama3.1", "temperature": 0.7, "max_tokens": 100}),
                {"provider": "OllamaModel", "model_id": "llama3.1", "temperature": 0.7, "max_tokens": 100},
            ),
            (
                lambda: _stub_model("MistralModel", {"model_id": "mistral-large", "max_tokens": 64}),
                {"provider": "MistralModel", "model_id": "mistral-large", "max_tokens": 64},
            ),
        ],
    )
    def test_reads_temperature_and_max_tokens_where_each_provider_keeps_them(self, model, expected):
        raw, _ = serialize_strands(_bedrock_agent(model=model()))

        assert raw["agent"]["model"] == expected

    def test_real_ollama_and_mistral_configs(self):
        ollama = pytest.importorskip("strands.models.ollama", exc_type=ImportError)
        mistral = pytest.importorskip("strands.models.mistral", exc_type=ImportError)

        raw_ollama, _ = serialize_strands(
            _bedrock_agent(model=ollama.OllamaModel("http://localhost:11434", model_id="llama3.1", temperature=0.3, max_tokens=64))
        )
        raw_mistral, _ = serialize_strands(
            _bedrock_agent(model=mistral.MistralModel(model_id="mistral-large-latest", api_key="x", temperature=0.2, max_tokens=128))
        )

        assert raw_ollama["agent"]["model"] == {"provider": "OllamaModel", "model_id": "llama3.1", "temperature": 0.3, "max_tokens": 64}
        assert raw_mistral["agent"]["model"] == {
            "provider": "MistralModel", "model_id": "mistral-large-latest", "temperature": 0.2, "max_tokens": 128,
        }

    def test_agent_with_the_default_name_must_be_named(self):
        with pytest.raises(ValueError, match="Give this Strands agent a name"):
            serialize_strands(Agent(callback_handler=None))

    def test_translates_exactly_the_python_providers_the_server_maps(self):
        providers = json.loads((FIXTURES / "providers.json").read_text())

        python_classes = {p["class"] for p in providers if "python" in p["languages"]}
        assert set(strands_fw._PROVIDERS) == python_classes


class _AuditHooks(HookProvider):
    def register_hooks(self, registry: HookRegistry, **kwargs):
        registry.add_callback(BeforeToolCallEvent, self.before_tool)

    def before_tool(self, event):
        pass


class _Answer(BaseModel):
    text: str


class _CustomAgent(Agent):
    pass


class _CustomRetry(ModelRetryStrategy):
    pass


class _SpoofedDelegation(Plugin):
    name = "strands:agent-delegation"

    def init_agent(self, agent):
        pass


class _AuditPlugin(Plugin):
    name = "audit"

    def init_agent(self, agent):
        pass


def _middleware_agent():
    agent = _bedrock_agent()
    agent.add_middleware(ExecuteToolStage, lambda context, next_handler: next_handler(context))
    return agent


def _closure_tool_agent():
    @tool
    def local_lookup(term: str) -> str:
        """Defined inside a function."""
        return term

    return _bedrock_agent(tools=[local_lookup])


class TestTranslationBlockers:
    def test_plain_agent_has_none(self):
        assert translation_blockers(_bedrock_agent()) == []

    def test_tool_with_json_typed_parameters_has_none(self):
        assert translation_blockers(_bedrock_agent(tools=[lookup_annotated, search])) == []

    def test_tool_return_type_does_not_block(self):
        assert translation_blockers(_bedrock_agent(tools=[find_item])) == []

    def test_unset_model_setting_does_not_block(self):
        model = _stub_model("OllamaModel", {"model_id": "llama", "top_p": None})

        assert translation_blockers(_bedrock_agent(model=model)) == []

    def test_default_agent_has_none(self):
        # A default Agent carries Strands' own plugins and hooks; if a Strands release
        # adds more, this fails before users see every agent refused.
        assert translation_blockers(Agent(callback_handler=None)) == []
        assert translation_blockers(Agent()) == []  # with the default console printer

    @pytest.mark.parametrize(
        ("build", "blocker"),
        [
            (lambda: _bedrock_agent(model=_stub_model("WriterModel", {"model_id": "palmyra"})), "model provider WriterModel"),
            (lambda: _bedrock_agent(model=_stub_model("OllamaModel", {})), "OllamaModel without a model_id"),
            (lambda: _bedrock_agent(model=BedrockModel(model_id="m", top_p=0.9)), "model setting top_p"),
            (
                lambda: _bedrock_agent(model=OpenAIModel(model_id="m", params={"top_p": 0.9}, client_args={"api_key": "x"})),
                "model setting params.top_p",
            ),
            (
                lambda: _bedrock_agent(system_prompt=[{"text": "a"}, {"cachePoint": {"type": "default"}}]),
                "a content-block system prompt",
            ),
            (lambda: _bedrock_agent(tools=[lookup_async]), "tool 'lookup_async' is async"),
            (lambda: _bedrock_agent(tools=[lookup_streaming]), "tool 'lookup_streaming' streams results"),
            (lambda: _bedrock_agent(tools=[lookup_streaming_async]), "tool 'lookup_streaming_async' is async"),
            (
                lambda: _bedrock_agent(tools=[_non_decorated_tool()]),
                "tool 'remote_lookup' (PythonAgentTool; only @tool functions translate)",
            ),
            (lambda: _bedrock_agent(tools=[lookup_with_context]), "tool 'lookup_with_context' takes a ToolContext"),
            (lambda: _bedrock_agent(tools=[lookup_with_agent]), "tool 'lookup_with_agent' takes the agent"),
            (_closure_tool_agent, "tool 'local_lookup' is not importable by qualified name"),
            (
                lambda: _bedrock_agent(messages=[{"role": "user", "content": [{"text": "earlier"}]}]),
                "a pre-seeded conversation (messages)",
            ),
            (lambda: _bedrock_agent(hooks=[_AuditHooks()]), "hooks"),
            (
                lambda: _bedrock_agent(conversation_manager=NullConversationManager()),
                "conversation manager NullConversationManager",
            ),
            (lambda: _bedrock_agent(structured_output_model=_Answer), "structured output"),
            (lambda: _bedrock_agent(plugins=[_AuditPlugin()]), "plugin 'audit'"),
            (_middleware_agent, "middleware"),
            (
                lambda: _CustomAgent(name="custom", model=BedrockModel(model_id="m"), callback_handler=None),
                "an Agent subclass, _CustomAgent",
            ),
            (lambda: _bedrock_agent(retry_strategy=_CustomRetry()), "hooks"),
            (lambda: _bedrock_agent(plugins=[_SpoofedDelegation()]), "plugin 'strands:agent-delegation'"),
            (lambda: _bedrock_agent(callback_handler=lambda **kwargs: None), "a callback handler"),
            (
                lambda: _bedrock_agent(conversation_manager=SlidingWindowConversationManager(window_size=2)),
                "sliding window settings other than the defaults",
            ),
            (lambda: _bedrock_agent(tool_executor=SequentialToolExecutor()), "sequential tool execution"),
            (lambda: _bedrock_agent(checkpointing=True), "checkpointing"),
            (
                lambda: _bedrock_agent(
                    model=OpenAIModel(model_id="local", client_args={"api_key": "x", "base_url": "http://localhost:8000/v1"})
                ),
                "model endpoint client_args.base_url",
            ),
            (
                lambda: _bedrock_agent(
                    model=OpenAIModel(model_id="m", client=__import__("openai").AsyncOpenAI(api_key="x"))
                ),
                "a custom OpenAI client",
            ),
            (
                lambda: _bedrock_agent(
                    model=AnthropicModel(
                        model_id="m", max_tokens=8, client_args={"api_key": "x", "base_url": "http://proxy.local"}
                    )
                ),
                "an Anthropic client that doesn't call the Anthropic API",
            ),
            (lambda: _bedrock_agent(tools=[answer_with_context]), "parameter 'context' (a name"),
            (lambda: _bedrock_agent(tools=[count_with_ctx]), "parameter 'ctx' (a name"),
            (lambda: _bedrock_agent(tools=[order_item]), "parameter 'item' of type Item"),
            (
                lambda: _bedrock_agent(model=ModelRouter([BedrockModel(model_id="a"), BedrockModel(model_id="b")])),
                "a model router",
            ),
        ],
    )
    def test_reports_each_untranslatable_feature(self, build, blocker):
        blockers = translation_blockers(build())

        assert any(blocker in b for b in blockers), blockers

    def test_session_manager_blocks(self, tmp_path):
        agent = _bedrock_agent(session_manager=FileSessionManager(session_id="s", storage_dir=str(tmp_path)))

        assert "a session manager" in translation_blockers(agent)

    def test_multi_agent_is_not_translated(self):
        swarm = Swarm([Agent(name="a", callback_handler=None), Agent(name="b", callback_handler=None)])

        assert translation_blockers(swarm) == ["a Swarm (only a single Agent can be translated)"]

    def test_live_agent_that_cannot_translate_is_rejected_with_the_reasons_and_a_factory(self):
        with pytest.raises(ValueError, match="can't be translated") as excinfo:
            serialize_strands(_bedrock_agent(tools=[lookup_async]))

        message = str(excinfo.value)
        assert "tool 'lookup_async' is async" in message
        assert "def build_agent():" in message
        assert "strands_agent(build_agent, name='research_assistant')" in message

    def test_rejected_agent_without_its_own_name_gets_a_placeholder(self):
        with pytest.raises(ValueError, match=r"strands_agent\(build_agent, name='my_agent'\)"):
            serialize_strands(Agent(tools=[lookup_async], callback_handler=None))


class TestStrandsVersionDrift:
    """A Strands release that renames a private attribute must refuse translation clearly."""

    def test_missing_internal_becomes_a_single_blocker_naming_the_version(self):
        agent = _bedrock_agent()
        del agent._session_manager  # what a release that renamed it would look like

        blockers = translation_blockers(agent)

        assert len(blockers) == 1
        assert blockers[0].startswith("strands-agents ")
        assert "lacks _session_manager" in blockers[0]

    def test_serializing_such_an_agent_points_to_passthrough(self):
        agent = _bedrock_agent()
        del agent._session_manager

        with pytest.raises(ValueError, match="lacks _session_manager") as excinfo:
            serialize_strands(agent)

        assert "strands_agent(build_agent" in str(excinfo.value)


# ── Passthrough ──────────────────────────────────────────────────────────


class TestPassthroughPayload:
    def test_payload_has_the_server_fixture_shape(self):
        raw, workers = serialize_strands(strands_agent(build_research_agent, name="research_assistant"))
        fixture = json.loads((FIXTURES / "passthrough.json").read_text())

        assert set(raw) == set(fixture)
        assert raw == {
            "schema": "strands/v1",
            "mode": "passthrough",
            "name": "research_assistant",
            "_worker_name": "research_assistant",
        }
        assert [w.name for w in workers] == ["research_assistant"]
        assert workers[0].func is None

    def test_default_name_comes_from_the_factory(self):
        assert strands_agent(build_research_agent).name == "strands_build_research_agent"

    def test_factory_without_a_name_needs_one(self):
        partial = functools.partial(build_research_agent)

        with pytest.raises(TypeError, match="pass name="):
            strands_agent(partial)
        assert strands_agent(partial, name="research").name == "research"

    def test_rejects_a_non_callable(self):
        with pytest.raises(TypeError):
            strands_agent("not callable")

    def test_runtime_builds_a_spawn_safe_entry_carrying_the_factory(self):
        runtime = AgentRuntime.__new__(AgentRuntime)
        runtime._conductor_config = Configuration(server_api_url="http://testserver:8080/api")
        runtime._auth_key = "k"
        runtime._auth_secret = "s"

        entry = runtime._build_passthrough_func(
            strands_agent(build_research_agent), "strands", "research_assistant", credentials=["RESEARCH_TOKEN"]
        )

        assert isinstance(entry, PassthroughWorkerEntry)
        assert entry.payload is build_research_agent
        assert entry.kwargs == {"credential_names": ["RESEARCH_TOKEN"]}
        probe_spawn_safety(entry, "research_assistant", group="framework")
        assert pickle.loads(pickle.dumps(entry)).payload is build_research_agent


class TestPassthroughWorker:
    def setup_method(self):
        BUILDS.clear()

    @pytest.fixture(autouse=True)
    def _no_event_posts(self):
        # Workers post progress events from a background pool; tests that check them
        # patch the function themselves, and the rest must not reach the network.
        with patch.object(strands_fw, "_push_event_nonblocking"):
            yield

    def test_runs_the_agent_and_reports_result_and_events(self):
        worker = make_strands_worker(build_research_agent, "research_assistant", "http://s/api", "k", "s")

        with patch.object(strands_fw, "_push_event_nonblocking") as push:
            result = worker(_task(session_id="session-7"))

        assert result.status.name == "COMPLETED", result.reason_for_incompletion
        assert result.output_data == {"result": "done", "stop_reason": "end_turn"}
        events = [call.args[1] for call in push.call_args_list]
        assert {"type": "tool_call", "toolName": "lookup", "args": {"term": "durable"}} in events
        assert {"type": "tool_result", "toolName": "lookup", "result": "definition of durable"} in events
        assert {"type": "thinking", "content": "research_assistant"} in events

    def test_passes_the_session_id_to_a_factory_that_accepts_it(self):
        worker = make_strands_worker(build_research_agent, "research_assistant", "http://s/api", "k", "s")

        with patch.object(strands_fw, "_push_event_nonblocking"):
            worker(_task(session_id="session-7"))

        assert BUILDS[-1]["session_id"] == "session-7"

    def test_factory_without_a_session_argument_still_runs(self):
        worker = make_strands_worker(build_without_session_arg, "plain", "http://s/api", "k", "s")

        with patch.object(strands_fw, "_push_event_nonblocking"):
            result = worker(_task(session_id="session-7"))

        assert result.status.name == "COMPLETED"
        assert result.output_data["result"] == "hi"

    def test_builds_the_agent_after_credentials_are_injected(self):
        worker = make_strands_worker(
            build_research_agent, "research_assistant", "http://s/api", "k", "s",
            credential_names=["RESEARCH_TOKEN"],
        )

        with patch.object(strands_fw, "_push_event_nonblocking"):
            result = worker(_task(runtime_metadata={"RESEARCH_TOKEN": "secret-1"}))

        assert result.status.name == "COMPLETED"
        assert BUILDS[-1]["token"] == "secret-1"
        assert "RESEARCH_TOKEN" not in os.environ

    def test_missing_credential_fails_the_task_without_retrying(self):
        worker = make_strands_worker(
            build_research_agent, "research_assistant", "http://s/api", "k", "s",
            credential_names=["RESEARCH_TOKEN"],
        )

        result = worker(_task(runtime_metadata={}))

        assert result.status.name == "FAILED_WITH_TERMINAL_ERROR"
        assert "RESEARCH_TOKEN" in result.reason_for_incompletion
        assert BUILDS == []

    def test_silences_the_default_console_printer(self):
        agent = build_research_agent()
        strands_fw._silence(agent)

        assert agent.callback_handler is null_callback_handler

    def test_keeps_a_callback_handler_the_user_set(self):
        def handler(**kwargs):
            pass

        agent = Agent(callback_handler=handler)
        strands_fw._silence(agent)

        assert agent.callback_handler is handler

    def test_swarm_inside_a_graph_reports_every_agent_and_prints_nothing(self, capsys):
        worker = make_strands_worker(build_graph_with_a_swarm_inside, "graph", "http://s/api", "k", "s")

        with patch.object(strands_fw, "_push_event_nonblocking") as push:
            result = worker(_task())

        assert result.status.name == "COMPLETED", result.reason_for_incompletion
        assert "inner done" in result.output_data["result"]
        assert "outer done" in result.output_data["result"]
        assert [call.args[1] for call in push.call_args_list] == [
            {"type": "thinking", "content": "inner"},
            {"type": "thinking", "content": "outer"},
        ]
        assert capsys.readouterr().out == ""

    def test_long_progress_text_is_shortened(self):
        limit = strands_fw._TRUNCATE_CHARS

        assert strands_fw._truncate("x" * limit) == "x" * limit
        assert strands_fw._truncate("x" * (limit + 1)) == "x" * limit + "..."
        assert strands_fw._truncate([1, 2]) == [1, 2]

    def test_interrupt_stops_without_retrying(self):
        worker = make_strands_worker(build_interrupting_agent, "approver", "http://s/api", "k", "s")

        with patch.object(strands_fw, "_push_event_nonblocking"):
            result = worker(_task())

        assert result.status.name == "FAILED_WITH_TERMINAL_ERROR"
        assert result.output_data["stop_reason"] == "interrupt"
        assert result.output_data["interrupts"][0]["name"] == "approval"
        assert result.output_data["interrupts"][0]["reason"] == "Delete the file?"

    def test_swarm_runs_and_returns_strands_text(self):
        result = make_strands_worker(build_swarm, "swarm", "http://s/api", "k", "s")(_task())

        assert result.status.name == "COMPLETED"
        assert result.output_data == {"result": "solo: swarm done", "stop_reason": "completed"}

    def test_failed_swarm_fails_the_task(self):
        result = make_strands_worker(build_failing_swarm, "swarm", "http://s/api", "k", "s")(_task())

        assert result.status.name == "FAILED"
        assert "provider exploded" in result.reason_for_incompletion

    def test_interrupted_swarm_stops_without_retrying(self):
        with patch.object(strands_fw, "_push_event_nonblocking"):
            result = make_strands_worker(build_interrupting_swarm, "swarm", "http://s/api", "k", "s")(_task())

        assert result.status.name == "FAILED_WITH_TERMINAL_ERROR"
        assert result.output_data["stop_reason"] == "interrupted"

    def test_graph_with_a_non_agent_node_runs(self):
        with patch.object(strands_fw, "_push_event_nonblocking"):
            result = make_strands_worker(build_graph_with_remote_node, "graph", "http://s/api", "k", "s")(_task())

        assert result.status.name == "COMPLETED", result.reason_for_incompletion
        assert "remote done" in result.output_data["result"]

    def test_factory_returning_the_same_agent_twice_fails_the_second_task(self):
        worker = make_strands_worker(build_cached_agent, "cached", "http://s/api", "k", "s")

        with patch.object(strands_fw, "_push_event_nonblocking"):
            first = worker(_task())
            second = worker(_task())

        assert first.status.name == "COMPLETED"
        assert second.status.name == "FAILED"
        assert "already returned" in second.reason_for_incompletion

    def test_progress_hook_never_fails_the_run(self):
        worker = make_strands_worker(build_agent_with_list_tool_input, "odd_input", "http://s/api", "k", "s")

        with patch.object(strands_fw, "_push_event_nonblocking") as push:
            result = worker(_task())

        assert result.status.name == "COMPLETED", result.reason_for_incompletion
        events = [call.args[1] for call in push.call_args_list]
        assert {"type": "tool_call", "toolName": "lookup", "args": [1, 2]} in events

    def test_long_tool_input_is_shortened_in_progress_events(self):
        worker = make_strands_worker(build_agent_with_long_tool_input, "long_input", "http://s/api", "k", "s")

        with patch.object(strands_fw, "_push_event_nonblocking") as push:
            worker(_task())

        [event] = [call.args[1] for call in push.call_args_list if call.args[1]["type"] == "tool_call"]
        assert event["args"] == {"term": "x" * strands_fw._TRUNCATE_CHARS + "..."}

    def test_factory_returning_something_else_fails_the_task(self):
        worker = make_strands_worker(build_not_an_agent, "bad", "http://s/api", "k", "s")

        result = worker(_task())

        assert result.status.name == "FAILED"
        assert "not a Strands Agent" in result.reason_for_incompletion
