"""Strands Agents (``strands-agents``) support, sent as a ``strands/v1`` payload.

- **translate**: a plain :class:`strands.Agent` runs its model loop on the server; each
  ``@tool`` function runs as a Conductor worker.
- **passthrough**: :func:`strands_agent` runs any other agent unchanged in one worker,
  building it from a module-level factory per task (a live agent can't be pickled into a
  spawned worker).

An agent that can't be translated is rejected with the reasons, never run with parts dropped.
"""

from __future__ import annotations

import inspect
import json
import logging
import types
import typing
import weakref
from importlib import metadata
from typing import Any, Callable, Dict, List, Optional, Tuple

from conductor.ai.agents.frameworks.langgraph import _push_event_nonblocking
from conductor.ai.agents.frameworks.serializer import WorkerInfo

logger = logging.getLogger("conductor.ai.agents.frameworks.strands")

SCHEMA = "strands/v1"

# Name every Python Agent gets when none is given. Conductor registers the agent under its
# name, so translated agents must be given their own.
_DEFAULT_AGENT_NAME = "Strands Agents"

# Plugins a default Agent registers by itself (strands-agents 1.69), by name and class. Both
# must match: Strands lets a user replace "strands:agent-delegation" with their own plugin.
_DEFAULT_PLUGINS = {
    "strands:model": "strands.models.model._ModelPlugin",
    "strands:agent-delegation": "strands.agent._agent_delegation.AgentDelegation",
}

# Where each model class keeps (temperature, max tokens) in get_config(). Exact class names,
# as on the server (tests/ai/fixtures/strands/providers.json): LiteLLMModel subclasses OpenAIModel.
_TOP_LEVEL = (("temperature",), ("max_tokens",))
_PARAMS = (("params", "temperature"), ("params", "max_tokens"))
_PROVIDERS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    "BedrockModel": _TOP_LEVEL,
    "OllamaModel": _TOP_LEVEL,
    "MistralModel": _TOP_LEVEL,
    "OpenAIModel": _PARAMS,
    "LiteLLMModel": _PARAMS,
    "AnthropicModel": (("params", "temperature"), ("max_tokens",)),
    "GeminiModel": (("params", "temperature"), ("params", "max_output_tokens")),
}

# Config keys the server doesn't need; any other model setting blocks translation.
_IGNORED_SETTINGS = frozenset(
    {
        "model_id",
        "context_window_limit",
        "cache_config",
        "include_tool_result_status",
        "streaming",
        "stream",
        "use_native_token_count",
    }
)

# client_args keys that point a model at another endpoint, which the server wouldn't call.
# The Bedrock region and Ollama host come from server configuration (conductor#1897).
_ENDPOINT_ARGS = ("base_url", "api_base", "server_url")
_ANTHROPIC_API = "https://api.anthropic.com"

# Parameter names Conductor's tool runner fills in itself (see _dispatch.run_tool_task).
_RESERVED_TOOL_PARAMS = ("context", "ctx")

# Agent stop reasons and Swarm/Graph statuses (``Status.value``) the worker acts on.
_INTERRUPTED = frozenset({"interrupt", "interrupted"})
_FAILED = "failed"

_TRUNCATE_CHARS = 1000


class StrandsAgentFactory:
    """A Strands agent to run unchanged in a Conductor worker (passthrough).

    Created by :func:`strands_agent`. Holds the factory by reference, so it pickles into
    spawned worker processes as long as the factory is a module-level function.
    """

    _framework = "strands"

    def __init__(self, factory: Callable[..., Any], name: Optional[str] = None):
        if not callable(factory):
            raise TypeError(f"strands_agent() needs a function that builds the agent, got {factory!r}")
        if name is None and not hasattr(factory, "__name__"):
            raise TypeError(f"strands_agent() can't name {factory!r}; pass name=...")
        self.factory = factory
        self.name = name or f"strands_{factory.__name__}"


def strands_agent(factory: Callable[..., Any], *, name: Optional[str] = None) -> StrandsAgentFactory:
    """Run a Strands agent unchanged inside a Conductor worker.

    Args:
        factory: A module-level function that returns a new ``strands.Agent`` (or a
            ``Swarm`` / ``Graph``) on every call. It is called once per task inside the
            worker, after the run's credentials are injected into the environment. If it
            accepts a ``session_id`` keyword, it receives the run's session id, which it
            can pass to a Strands session manager.
        name: Agent name in Conductor. Defaults to ``strands_<factory name>``, which stays
            the same when the agent's prompt or tools change.
    """
    return StrandsAgentFactory(factory, name)


# ── Serialization ────────────────────────────────────────────────────────


def serialize_strands(agent_obj: Any) -> Tuple[Dict[str, Any], List[WorkerInfo]]:
    """Serialize a Strands agent into a ``strands/v1`` payload and its workers."""
    if isinstance(agent_obj, StrandsAgentFactory):
        return _passthrough_payload(agent_obj.name)

    blockers = translation_blockers(agent_obj)
    if blockers:
        raise ValueError(_untranslatable_message(agent_obj, blockers))
    if agent_obj.name == _DEFAULT_AGENT_NAME:
        raise ValueError(
            'Give this Strands agent a name: Agent(name="...", ...). Conductor registers '
            "the agent under its name, so the name has to be stable and unique. With the "
            f"default name, {_DEFAULT_AGENT_NAME!r}, every unnamed agent would share one "
            "workflow."
        )
    return _translate_payload(agent_obj)


def _untranslatable_message(agent: Any, blockers: List[str]) -> str:
    """Why ``agent`` can't be translated, and the factory to write instead."""
    kind = type(agent).__name__
    name = getattr(agent, "name", None)
    name = name if isinstance(name, str) and name != _DEFAULT_AGENT_NAME else "my_agent"
    return (
        f"This Strands {kind} can't be translated into a Conductor agent. "
        f"Unsupported: {'; '.join(blockers)}.\n"
        "To run it unchanged in a Conductor worker, build it in a module-level function and "
        "pass that function instead:\n\n"
        "    def build_agent():\n"
        f"        return {kind}(...)  # the same arguments as now\n\n"
        f"    runtime.run(strands_agent(build_agent, name={name!r}), prompt)\n"
    )


def _passthrough_payload(name: str) -> Tuple[Dict[str, Any], List[WorkerInfo]]:
    raw_config = {"schema": SCHEMA, "mode": "passthrough", "name": name, "_worker_name": name}
    worker = WorkerInfo(
        name=name,
        description=f"Strands Agents passthrough worker for {name}",
        input_schema={
            "type": "object",
            "properties": {"prompt": {"type": "string"}, "session_id": {"type": "string"}},
        },
        func=None,  # filled in by AgentRuntime._build_passthrough_func
    )
    return raw_config, [worker]


def _translate_payload(agent: Any) -> Tuple[Dict[str, Any], List[WorkerInfo]]:
    model = agent.model
    config = model.get_config()
    temperature_path, max_tokens_path = _PROVIDERS[type(model).__name__]
    model_payload = {"provider": type(model).__name__, "model_id": config["model_id"]}
    for key, path in (("temperature", temperature_path), ("max_tokens", max_tokens_path)):
        value = _lookup(config, path)
        if value is not None:
            model_payload[key] = value

    tools: List[Dict[str, Any]] = []
    workers: List[WorkerInfo] = []
    for tool_name, tool in agent.tool_registry.registry.items():
        schema = _input_schema(tool.tool_spec)
        description = tool.tool_spec.get("description", "")
        tools.append(
            {"name": tool_name, "description": description, "input_schema": schema, "_worker_ref": tool_name}
        )
        func = _private(tool, "_tool_func")
        workers.append(WorkerInfo(name=tool_name, description=description, input_schema=schema, func=func))

    agent_payload: Dict[str, Any] = {"system_prompt": agent.system_prompt, "model": model_payload}
    if tools:
        agent_payload["tools"] = tools
    return {"schema": SCHEMA, "mode": "translate", "name": agent.name, "agent": agent_payload}, workers


def _input_schema(tool_spec: Dict[str, Any]) -> Dict[str, Any]:
    """The tool's JSON Schema.

    Strands wraps a schema it generates from the signature as ``{"json": schema}`` but
    keeps one passed to ``@tool(inputSchema=...)`` exactly as given.
    """
    schema = tool_spec.get("inputSchema") or {}
    if isinstance(schema.get("json"), dict):
        schema = schema["json"]
    return schema or {"type": "object", "properties": {}}


def _lookup(config: Dict[str, Any], path: Tuple[str, ...]) -> Any:
    value: Any = config
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    return value


# ── Strands internals ────────────────────────────────────────────────────


class _UnsupportedStrandsVersion(Exception):
    """The installed strands-agents lacks a private attribute this module reads."""


_MISSING = object()


def _private(obj: Any, path: str) -> Any:
    """Read a private Strands attribute such as ``"_plugin_registry._plugins"``.

    All private reads go through here, so a Strands release that renames one refuses
    translation with a clear message instead of crashing or passing the check by mistake.
    """
    for part in path.split("."):
        obj = getattr(obj, part, _MISSING)
        if obj is _MISSING:
            raise _UnsupportedStrandsVersion(path)
    return obj


def _strands_version() -> str:
    try:
        return metadata.version("strands-agents")
    except metadata.PackageNotFoundError:
        return "unknown"


def _class_path(obj: Any) -> str:
    return f"{type(obj).__module__}.{type(obj).__qualname__}"


# ── Translatability ──────────────────────────────────────────────────────


def translation_blockers(agent: Any) -> List[str]:
    """Return why ``agent`` can't run on the server; empty when it can.

    Interventions, memory managers, background tasks and sandboxes need no check of their
    own: they show up as plugins, hooks or tools.
    """
    from strands import Agent

    if not isinstance(agent, Agent):
        return [f"a {type(agent).__name__} (only a single Agent can be translated)"]
    if type(agent) is not Agent:
        return [f"an Agent subclass, {type(agent).__name__} (its overrides would be lost)"]
    try:
        return _model_blockers(agent) + _tool_blockers(agent) + _attachment_blockers(agent)
    except _UnsupportedStrandsVersion as missing:
        return [
            f"strands-agents {_strands_version()} (it lacks {missing}, which Conductor reads to "
            "check what the agent uses)"
        ]


def _model_blockers(agent: Any) -> List[str]:
    if _private(agent, "_model_router") is not None:
        return ["a model router"]
    model = agent.model
    cls = type(model).__name__
    if cls not in _PROVIDERS:
        return [f"model provider {cls} (no Conductor provider for it)"]
    config = model.get_config()
    if not config.get("model_id"):
        return [f"{cls} without a model_id"]

    translated = set(_PROVIDERS[cls])
    settings = [((key,), value) for key, value in config.items() if key != "params"]
    settings += [(("params", key), value) for key, value in (config.get("params") or {}).items()]
    blockers = [
        f"model setting {'.'.join(path)}"
        for path, value in settings
        if value is not None and path[-1] not in _IGNORED_SETTINGS and path not in translated
    ]
    return blockers + _endpoint_blockers(model)


def _endpoint_blockers(model: Any) -> List[str]:
    """A model pointed at an endpoint other than its provider's own."""
    client_args = getattr(model, "client_args", None) or {}
    blockers = [f"model endpoint client_args.{key}" for key in _ENDPOINT_ARGS if client_args.get(key)]
    cls = type(model).__name__
    if cls == "OpenAIModel" and _private(model, "_custom_client") is not None:
        blockers.append("a custom OpenAI client")
    if cls == "AnthropicModel" and str(getattr(model.client, "base_url", "")).rstrip("/") != _ANTHROPIC_API:
        blockers.append("an Anthropic client that doesn't call the Anthropic API")
    return blockers


def _tool_blockers(agent: Any) -> List[str]:
    from strands.tools.decorator import DecoratedFunctionTool

    from conductor.ai.agents.runtime._worker_entries import FunctionRef, SpawnSafetyError

    blockers = []
    for name, tool in agent.tool_registry.registry.items():
        if not isinstance(tool, DecoratedFunctionTool):
            blockers.append(f"tool '{name}' ({type(tool).__name__}; only @tool functions translate)")
            continue
        func = _private(tool, "_tool_func")
        if inspect.iscoroutinefunction(func) or inspect.isasyncgenfunction(func):
            blockers.append(f"tool '{name}' is async")
        elif inspect.isgeneratorfunction(func):
            blockers.append(f"tool '{name}' streams results")
        if _private(tool, "_metadata._context_param"):
            blockers.append(f"tool '{name}' takes a ToolContext")
        parameters = inspect.signature(func).parameters
        if "agent" in parameters:
            blockers.append(f"tool '{name}' takes the agent")
        blockers += [
            f"tool '{name}' parameter '{param}' (a name Conductor's tool runner reserves)"
            for param in _RESERVED_TOOL_PARAMS
            if param in parameters
        ]
        hints = _private(tool, "_metadata.type_hints")
        blockers += [
            f"tool '{name}' parameter '{param}' of type {getattr(hint, '__name__', hint)} "
            "(Conductor passes tool arguments as plain JSON)"
            for param, hint in hints.items()
            if param != "return" and param in parameters and not _json_native(hint)
        ]
        try:
            FunctionRef.of(func)
        except SpawnSafetyError:
            blockers.append(f"tool '{name}' is not importable by qualified name")
    return blockers


def _json_native(hint: Any) -> bool:
    """True for types Conductor's tool runner can hand over as decoded JSON."""
    if hint in (Any, str, int, float, bool, list, dict, type(None)):
        return True
    origin = typing.get_origin(hint)
    if origin is typing.Literal:
        return True
    if origin is typing.Annotated:
        return _json_native(typing.get_args(hint)[0])
    if origin in (list, dict, typing.Union, types.UnionType):
        return all(_json_native(arg) for arg in typing.get_args(hint))
    return False


def _attachment_blockers(agent: Any) -> List[str]:
    """State and code attached to the agent outside the model loop."""
    from strands import ModelRetryStrategy
    from strands.agent.conversation_manager import SlidingWindowConversationManager
    from strands.handlers.callback_handler import PrintingCallbackHandler, null_callback_handler
    from strands.tools.executors import SequentialToolExecutor

    blockers = []
    if len(_private(agent, "_system_prompt_content") or []) > 1:
        blockers.append("a content-block system prompt")
    if agent.messages:
        blockers.append("a pre-seeded conversation (messages)")
    manager = agent.conversation_manager
    if type(manager) is not SlidingWindowConversationManager:
        blockers.append(f"conversation manager {type(manager).__name__}")
    elif _sliding_window_settings(manager) != _sliding_window_settings(SlidingWindowConversationManager()):
        # Conductor's context handling replaces the default window; custom settings are the
        # user's intent, which the server can't reproduce.
        blockers.append("sliding window settings other than the defaults")
    if _private(agent, "_session_manager") is not None:
        blockers.append("a session manager")
    if _private(agent, "_default_structured_output_model") is not None:
        blockers.append("structured output")
    if isinstance(agent.tool_executor, SequentialToolExecutor):
        blockers.append("sequential tool execution")
    if _private(agent, "_checkpointing"):
        blockers.append("checkpointing")
    handler = agent.callback_handler
    if handler is not null_callback_handler and type(handler) is not PrintingCallbackHandler:
        blockers.append("a callback handler")

    plugins = _private(agent, "_plugin_registry._plugins")
    defaults = [p for n, p in plugins.items() if _DEFAULT_PLUGINS.get(n) == _class_path(p)]
    blockers += [f"plugin '{n}'" for n, p in plugins.items() if not any(p is d for d in defaults)]

    # Hooks bound to these objects come with every Agent. The agent and the conversation
    # manager are exact Strands types by now; a retry strategy only if it is Strands' own.
    retry_strategy = _private(agent, "_retry_strategy")
    default_owners = [agent, manager, *defaults]
    if type(retry_strategy) is ModelRetryStrategy:
        default_owners.append(retry_strategy)
    if _has_user_callbacks(_private(agent, "hooks._registered_callbacks"), default_owners, "callback"):
        blockers.append("hooks")
    if _has_user_callbacks(_private(agent, "_middleware_registry._handlers"), default_owners, "handler"):
        blockers.append("middleware")
    return blockers


def _sliding_window_settings(manager: Any) -> Tuple[Any, ...]:
    return tuple(_private(manager, attr) for attr in ("window_size", "should_truncate_results", "per_turn", "pin_first"))


def _has_user_callbacks(registry: Dict[Any, List[Any]], default_owners: List[Any], attr: str) -> bool:
    """True when ``registry`` holds a callback the user added.

    A callback is the SDK's own when it is bound to one of ``default_owners``, or when it
    is a plain function defined inside the ``strands`` package.
    """
    for entries in registry.values():
        for entry in entries:
            callback = _private(entry, attr)
            owner = getattr(callback, "__self__", None)
            if owner is not None:
                if not any(owner is default for default in default_owners):
                    return True
            elif not (callback.__module__ or "").startswith("strands."):
                return True
    return False


# ── Passthrough worker ───────────────────────────────────────────────────


# Agents this process has already run. A factory that returns one of them again would make
# tasks share a conversation and the previous tasks' progress hooks.
_BUILT_AGENTS: "weakref.WeakSet[Any]" = weakref.WeakSet()


# Human answers that mean yes when they arrive as text, for example from a form.
_YES = frozenset({"true", "yes", "y"})


def make_strands_worker(
    factory: Callable[..., Any],
    name: str,
    server_url: str,
    auth_key: str,
    auth_secret: str,
    credential_names: Optional[List[str]] = None,
) -> Callable[[Any], Any]:
    """Build the ``tool_worker(task) -> TaskResult`` that runs a Strands agent per task."""
    from conductor.ai.agents.runtime._dispatch import _resolve_secrets_from_task
    from conductor.ai.agents.runtime.secret_injection import inject_via_env
    from conductor.client.http.models.task_result import TaskResult
    from conductor.client.http.models.task_result_status import TaskResultStatus

    def tool_worker(task: Any) -> Any:
        execution_id = task.workflow_instance_id
        prompt = task.input_data.get("prompt", "")
        session_id = (task.input_data.get("session_id") or "").strip() or None
        paused = _paused_run(task.input_data)
        answers = _interrupt_answers(paused["interrupts"], task.input_data.get("human_response")) if paused else []

        def _invoke() -> Dict[str, Any]:
            if paused and not answers:
                return _paused_output(**paused)  # nothing was answered, so ask again
            agent = _build_agent(factory, session_id)
            for node in _agents_in(agent):
                _silence(node)
                _attach_event_hooks(node, execution_id, server_url, auth_key, auth_secret)
            if paused:
                _restore(agent, paused["snapshot"])
            result = agent(answers if paused else prompt)
            output = _task_output(result)
            if output["stop_reason"] in _INTERRUPTED and task.input_data.get("supports_interrupts"):
                return _paused_output(output["interrupts"], _snapshot(agent))
            return output

        status = TaskResultStatus.COMPLETED
        output: Dict[str, Any] = {}
        reason = None
        try:
            secrets = _resolve_secrets_from_task(task, credential_names) if credential_names else {}
        except Exception as exc:
            # A missing credential is a configuration error, so retrying can't help;
            # tool workers treat it the same way (_dispatch.run_tool_task).
            logger.error("Credential resolution failed for Strands worker '%s': %s", name, exc)
            return TaskResult(
                task_id=task.task_id,
                workflow_instance_id=execution_id,
                status=TaskResultStatus.FAILED_WITH_TERMINAL_ERROR,
                reason_for_incompletion=str(exc),
            )
        try:
            output = inject_via_env(secrets, _invoke)
        except _UnsavableAgent as exc:
            # A retry would run the agent's earlier tools again and stop at the same place.
            logger.error("Strands worker '%s' can't wait for a person: %s", name, exc)
            status, reason = TaskResultStatus.FAILED_WITH_TERMINAL_ERROR, str(exc)
        except Exception as exc:
            logger.error("Strands worker '%s' failed (execution_id=%s): %s", name, execution_id, exc)
            status, reason = TaskResultStatus.FAILED, str(exc)
        stop_reason = output.get("stop_reason")
        if stop_reason in _INTERRUPTED:
            # This server compiles no HUMAN task for the interrupt. Fail instead of completing
            # with half an answer, and don't retry: that would replay up to the same interrupt.
            status = TaskResultStatus.FAILED_WITH_TERMINAL_ERROR
            reason = (
                "The Strands agent stopped on an interrupt to wait for a person, which this Conductor "
                "server doesn't support. Upgrade the server; if it is new enough, deploy the agent again."
            )
        elif stop_reason == _FAILED:
            # A Swarm or Graph reports a failed node or an exceeded limit as a status
            # instead of raising.
            status = TaskResultStatus.FAILED
            reason = f"The Strands multi-agent run failed: {output.get('result')}"
        return TaskResult(
            task_id=task.task_id,
            workflow_instance_id=execution_id,
            status=status,
            reason_for_incompletion=reason,
            output_data=output,
        )

    return tool_worker


def _build_agent(factory: Callable[..., Any], session_id: Optional[str]) -> Any:
    from strands import Agent
    from strands.multiagent.base import MultiAgentBase

    if "session_id" in inspect.signature(factory).parameters:
        agent = factory(session_id=session_id)
    else:
        agent = factory()
    if not isinstance(agent, (Agent, MultiAgentBase)):
        raise TypeError(
            f"strands_agent factory {factory.__qualname__!r} returned {type(agent).__name__}, "
            "not a Strands Agent, Swarm or Graph"
        )
    built = [agent, *_agents_in(agent)]  # a Swarm or Graph, and the Agents inside it
    if any(each in _BUILT_AGENTS for each in built):
        raise TypeError(
            f"strands_agent factory {factory.__qualname__!r} returned an agent it already returned "
            "for an earlier task. Build new agents on every call; otherwise tasks share one "
            "conversation."
        )
    for each in built:
        _BUILT_AGENTS.add(each)
    return agent


def _agents_in(agent: Any) -> List[Any]:
    """The local Agents in ``agent``; remote Graph nodes (such as A2AAgent) are skipped."""
    from strands import Agent
    from strands.multiagent.base import MultiAgentBase

    if isinstance(agent, Agent):
        return [agent]
    if isinstance(agent, MultiAgentBase):
        return [inner for node in agent.nodes.values() for inner in _agents_in(node.executor)]
    return []


def _silence(agent: Any) -> None:
    from strands.handlers.callback_handler import PrintingCallbackHandler, null_callback_handler

    if isinstance(agent.callback_handler, PrintingCallbackHandler):
        agent.callback_handler = null_callback_handler


def _attach_event_hooks(agent: Any, execution_id: str, server_url: str, auth_key: str, auth_secret: str) -> None:
    """Report progress like the LangGraph passthrough; a failing hook drops its event."""
    from strands.hooks import AfterToolCallEvent, BeforeModelCallEvent, BeforeToolCallEvent

    def report(build: Callable[[Any], Dict[str, Any]]) -> Callable[[Any], None]:
        def hook(event: Any) -> None:
            try:
                _push_event_nonblocking(execution_id, build(event), server_url, auth_key, auth_secret)
            except Exception as exc:
                logger.debug("Dropped a Strands progress event: %s", exc)

        return hook

    def tool_call(event: Any) -> Dict[str, Any]:
        tool_input = event.tool_use.get("input")
        args = {k: _truncate(v) for k, v in tool_input.items()} if isinstance(tool_input, dict) else _truncate(tool_input)
        return {"type": "tool_call", "toolName": event.tool_use["name"], "args": args}

    def tool_result(event: Any) -> Dict[str, Any]:
        text = "\n".join(str(block.get("text", block.get("json", ""))) for block in event.result.get("content", []))
        return {"type": "tool_result", "toolName": event.tool_use["name"], "result": _truncate(text)}

    agent.hooks.add_callback(BeforeModelCallEvent, report(lambda event: {"type": "thinking", "content": agent.name}))
    agent.hooks.add_callback(BeforeToolCallEvent, report(tool_call))
    agent.hooks.add_callback(AfterToolCallEvent, report(tool_result))


def _truncate(value: Any) -> Any:
    if isinstance(value, str) and len(value) > _TRUNCATE_CHARS:
        return value[:_TRUNCATE_CHARS] + "..."
    return value


def _task_output(result: Any) -> Dict[str, Any]:
    """Task output for an AgentResult or a Swarm/Graph MultiAgentResult."""
    from strands.multiagent.base import MultiAgentResult

    stop_reason = result.status.value if isinstance(result, MultiAgentResult) else result.stop_reason
    output: Dict[str, Any] = {"result": str(result).strip(), "stop_reason": stop_reason}
    if result.interrupts:
        output["interrupts"] = [interrupt.to_dict() for interrupt in result.interrupts]
    return output


# ── Interrupts ───────────────────────────────────────────────────────────


class _UnsavableAgent(Exception):
    """An interrupted agent holds state that can't be stored in the execution."""


def _paused_run(input_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The interrupted run this task resumes; ``None`` when it starts a new one."""
    snapshot, interrupts = input_data.get("snapshot"), input_data.get("interrupts")
    return {"interrupts": interrupts, "snapshot": snapshot} if snapshot and interrupts else None


def _paused_output(interrupts: List[Dict[str, Any]], snapshot: Dict[str, Any]) -> Dict[str, Any]:
    """Task output that makes the server wait in a HUMAN task and then run the worker again."""
    calls = [{"name": i["name"], "input": {"reason": i.get("reason")}} for i in interrupts]
    return {
        "interrupted": True,
        "interrupts": interrupts,
        "snapshot": snapshot,
        # What the UI and AgentHandle show the person: one call, or all of them.
        "pending_tool": {"name": calls[0]["name"], "parameters": calls[0]["input"]},
        "tool_calls": calls,
    }


def _interrupt_answers(interrupts: List[Dict[str, Any]], human: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Strands ``interruptResponse`` blocks for what the person sent.

    ``{"responses": {id or name: answer}}`` answers interrupts one by one; those left out are
    asked again. ``{"response": answer}`` answers all of them with any value. Otherwise
    ``{"approved": bool}``, sent by ``AgentHandle.approve()`` and ``reject()``, becomes ``"y"``
    or ``"n"``, the answers Strands' own HumanInTheLoop accepts.
    """
    human = human or {}
    each = human.get("responses")
    if isinstance(each, dict):
        answers = {i["id"]: each.get(i["id"], each.get(i["name"])) for i in interrupts}
    else:
        answer = human.get("response")
        if answer in (None, "") and human.get("approved") is not None:
            answer = "y" if str(human["approved"]).strip().lower() in _YES else "n"
        answers = {i["id"]: answer for i in interrupts}
    return [
        {"interruptResponse": {"interruptId": interrupt_id, "response": answer}}
        for interrupt_id, answer in answers.items()
        if answer not in (None, "")
    ]


def _snapshot(agent: Any) -> Dict[str, Any]:
    """The paused agent as JSON, for any worker to restore into a new agent."""
    from strands import Agent

    state = agent.take_snapshot(preset="session").to_dict() if isinstance(agent, Agent) else agent.serialize_state()
    try:
        return json.loads(json.dumps(state))
    except (TypeError, ValueError) as exc:
        raise _UnsavableAgent(f"Can't save the interrupted Strands agent, because its state isn't plain JSON: {exc}") from exc


def _restore(agent: Any, snapshot: Dict[str, Any]) -> None:
    from strands import Agent, Snapshot

    if isinstance(agent, Agent):
        agent.load_snapshot(Snapshot.from_dict(snapshot))
    else:
        agent.deserialize_state(snapshot)
