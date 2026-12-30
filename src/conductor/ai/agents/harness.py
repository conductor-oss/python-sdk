"""Agent harness: planning, files and sub-agents on top of a plain ``Agent``.

An agent harness runs for a long time and does many steps. The harness keeps three
things out of the conversation so the model's context stays small:

- the plan, in ``_agent_state`` through :func:`write_todos`, private to the
  agent that wrote it and shown to it on every turn;
- large data, in files of a run-scoped workspace shared with the sub-agents of
  the same run, stored through Conductor's file API (see
  :mod:`conductor.ai.agents.harness_files`);
- delegated work, in sub-agents that return a short result and never see the
  parent's plan or history: the user's own sub-agents, or copies of the agent
  through ``harness_delegate``.

The todo and file tools are ordinary ``@tool`` workers. See
``examples/agents/120_agent_harness_research.py``.

Example::

    from conductor.ai.agents.harness import agent_harness

    agent = agent_harness(
        name="researcher",
        model="openai/gpt-4o-mini",
        instructions="You are a travel assistant.",
        tools=[get_weather],
        subagents=[weather_analyst],
        approval=["harness_write_file"],
    )

The files go through Conductor's file API; the server decides where they are
stored.
"""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import logging
from typing import Any, Iterable, List, Optional, Sequence, Tuple, Union

from conductor.ai.agents.agent import Agent, Strategy
from conductor.ai.agents.harness_checks import (
    check_approval,
    check_handoff,
    check_no_cycle,
    check_one_wiring_per_name,
    nested_agent,
    nested_agents,
    reachable,
    tool_names,
)
from conductor.ai.agents.harness_files import (
    export_run,
    list_run_files,
    read_run_file,
)
from conductor.ai.agents.harness_prompts import (
    COPY_DELEGATION,
    COPY_INSTRUCTIONS,
    DEFAULT_INSTRUCTIONS,
    DELEGATING_INSTRUCTIONS,
    HANDOFF_CHOICE,
    SUBAGENT_DELEGATION,
    SUBAGENT_INSTRUCTIONS,
    TAKEOVER_INSTRUCTIONS,
)
from conductor.ai.agents.harness_tools import (  # noqa: F401 (names the prompts and callers read)
    DELEGATE,
    EDIT_FILE,
    FILE_TOOLS,
    LS,
    READ_FILE,
    TODOS_KEY,
    WRITE_FILE,
    WRITE_TODOS,
    edit_file,
    ls,
    read_file,
    stored_todos,
    write_file,
    write_todos,
)
from conductor.ai.agents.tool import agent_tool, get_tool_def

logger = logging.getLogger("conductor.ai.agents.harness")


# ── Harness entry point ─────────────────────────────────────────────────


def _with_approval(obj: Any, approval: Iterable[str]) -> Any:
    """Return *obj* with approval_required set when its name is in *approval*."""
    names = set(approval)
    if not names:
        return obj
    td = get_tool_def(obj)
    if td.name not in names or td.approval_required:
        return obj
    return dataclasses.replace(td, approval_required=True)


def _describe(sub: Agent) -> str:
    """The description of the tool that calls *sub*.

    The same text as its ``transfer_to`` tool (see _described): the model
    chooses between the two, so each should say as much about the agent.
    """
    desc = _described(sub).get("description")
    if desc:
        return str(desc)
    return f"Delegate a self-contained task to the {sub.name} agent. Give it everything it needs."


def _as_subagent(
    sub: Agent, approval: Tuple[str, ...], depth: int, max_depth: int, *, takes_over: bool = False
) -> Agent:
    """A copy of *sub* with the file tools and sub-agent file rules added.

    *depth* is the level of *sub* below the top-level agent, 1 for a direct
    sub-agent. The sub-agents in *sub*'s own agent tools are wired the same way,
    one level down; one deeper than *max_depth* raises ``ValueError``. An agent
    *sub* hands off to takes *sub*'s place, on the same level, so a handoff adds
    no level; *sub* can also call it, one level down, when the call fits within
    *max_depth*.

    The caller's object is left unchanged, so the same agent can be used
    elsewhere without the harness tools.
    """
    if depth > max_depth:
        raise ValueError(
            f"sub-agent {sub.name} is nested {depth} levels below the agent; "
            f"max_depth allows {max_depth}"
        )
    check_handoff(sub.name, sub.agents or [], sub.strategy)
    copied = copy.copy(sub)
    existing = tool_names(sub.tools or [])
    missing = [ft for ft in FILE_TOOLS if get_tool_def(ft).name not in existing]
    own = [_as_subagent_tool(t, approval, depth + 1, max_depth) for t in sub.tools or []]
    # It can also call an agent it hands off to, when the call fits; a handoff
    # chain can be long, and only calls add levels.
    own_names = tool_names(own)
    own += [
        _call_tool(a, approval, depth + 1, max_depth)
        for a in sub.agents or []
        if a.name not in own_names and depth + _height(a) <= max_depth
    ]
    copied.tools = [*own, *(_with_approval(t, approval) for t in missing)]
    # An agent *sub* hands off to takes over its place: the same level, the same rules.
    copied.agents = [
        _as_subagent(a, approval, depth, max_depth, takes_over=True) for a in sub.agents or []
    ]
    delegates = any(nested_agent(t) is not None for t in own)
    if isinstance(sub.instructions, str):
        rules = SUBAGENT_INSTRUCTIONS + (f"\n{SUBAGENT_DELEGATION}" if delegates else "")
        if sub.agents:
            rules += f"\n{HANDOFF_CHOICE}"
        if takes_over:
            rules += f"\n{TAKEOVER_INSTRUCTIONS}"
            copied.metadata = _described(sub)
        copied.instructions = f"{sub.instructions.rstrip()}\n\nToday is {_today()}.\n\n{rules}"
    else:
        logger.warning(
            "Sub-agent %s has instructions of type %s; the harness adds its file rules "
            "and the date only to string instructions",
            sub.name,
            type(sub.instructions).__name__,
        )
    return copied


def _call_tool(sub: Agent, approval: Tuple[str, ...], depth: int, max_depth: int) -> Any:
    """*sub* wired as a sub-agent at level *depth*, as an agent tool named after it."""
    return _with_approval(
        agent_tool(
            _as_subagent(sub, approval, depth, max_depth),
            name=sub.name,
            description=_describe(sub),
        ),
        approval,
    )


def _as_subagent_tool(obj: Any, approval: Tuple[str, ...], depth: int, max_depth: int) -> Any:
    """*obj* with approval applied; an agent tool also gets its agent wired as a sub-agent.

    A sub-agent gets sub-agents of its own through ``agent_tool`` entries in its
    tools. *depth* is the level of the agent that tool wraps.
    """
    tool_def = _with_approval(obj, approval)
    nested = nested_agent(obj)
    if nested is None:
        return tool_def
    td = get_tool_def(tool_def)
    config = {**td.config, "agent": _as_subagent(nested, approval, depth, max_depth)}
    return dataclasses.replace(td, config=config)


@dataclasses.dataclass(frozen=True)
class _Setup:
    """What agent_harness() was given, for building the agent's copies."""

    name: str
    model: Any
    instructions: str
    tools: Tuple[Any, ...]
    subagents: Tuple[Agent, ...]
    approval: Tuple[str, ...]
    max_turns: int
    max_depth: int
    delegate: bool
    # The agents the agent hands off to; it can call them too.
    handoffs: Tuple[Agent, ...] = ()


def _own_tools(setup: _Setup) -> List[Any]:
    """The plan tool, the file tools and the user's tools, with approval applied."""
    return [_with_approval(t, setup.approval) for t in (write_todos, *FILE_TOOLS, *setup.tools)]


def _height(agent: Agent) -> int:
    """How many levels *agent* and the agents it can call take.

    It can call the sub-agents in its agent tools and the agents it hands off
    to, each one level down. An agent is wired only where all of them fit, so
    it has the same tools wherever it is wired: the server keeps one workflow
    per agent name, and a copy wired with fewer tools would replace it.
    """
    return 1 + max(map(_height, reachable(agent)), default=0)


def _subagent_tools(setup: _Setup, depth: int, *, skip_too_deep: bool) -> List[Any]:
    """The user's sub-agents as agent tools, at level *depth* below the top-level agent.

    The top-level agent gets every sub-agent, and one nested deeper than
    max_depth raises. A copy deep in the tree gets only the sub-agents that fit
    below it (*skip_too_deep*): the user defined them for the top level.

    The agents the agent hands off to are callable too, as sub-agents, when they
    fit below *depth*; one that does not fit is only handed off to.
    """
    names = {s.name for s in setup.subagents}
    wanted = [
        *((sub, skip_too_deep) for sub in setup.subagents),
        *((h, True) for h in setup.handoffs if h.name not in names),
    ]
    return [
        _call_tool(sub, setup.approval, depth, setup.max_depth)
        for sub, skip in wanted
        if not (skip and depth + _height(sub) - 1 > setup.max_depth)
    ]


# Settings of the agent a copy is made from that belong to the top-level agent only: its
# final output, when it stops (the server applies limits to the whole execution), its
# memory and description, and how it orchestrates other agents.
_TOP_LEVEL_ONLY = (
    "output_type", "termination", "stop_when", "memory", "metadata", "introduction",
    "agents", "strategy", "router", "handoffs", "allowed_transitions", "planner", "fallback",
    "planner_context", "plan_source", "fallback_max_turns", "synthesize", "gate",
    "required_tools", "prefill_tools",
)
_DEFAULTS = Agent(name="_defaults", model="")


def _delegate_tool(setup: _Setup, depth: int, parent: Agent) -> Any:
    """``harness_delegate``: hands a part of the task to a copy of *parent* at level *depth*.

    The copy is the harness's own agent, so it starts from *parent* and keeps its
    settings, such as guardrails, temperature and credentials; only the settings in
    _TOP_LEVEL_ONLY go back to their defaults. It has the agent's tools and
    sub-agents and a plan of its own, and writes in its own directory like a sub-agent. It gets its own
    ``harness_delegate``, so the copies form a tree as deep as the
    sub-agents may nest: a copy at a level below max_depth gets one, the copy
    at max_depth does not. Each level is its own workflow,
    ``<agent name>_delegate_<level>``.
    """
    copy_agent = copy.copy(parent)
    for field in _TOP_LEVEL_ONLY:
        setattr(copy_agent, field, copy.copy(getattr(_DEFAULTS, field)))
    copy_agent.name = f"{setup.name}_delegate_{depth}"
    copy_agent.max_turns = setup.max_turns
    tools: List[Any] = [*_own_tools(setup), *_subagent_tools(setup, depth + 1, skip_too_deep=True)]
    makes_copies = depth < setup.max_depth
    if makes_copies:
        tools.append(_delegate_tool(setup, depth + 1, copy_agent))
    prompt = COPY_INSTRUCTIONS
    if len(tools) > len(_own_tools(setup)):
        prompt += "\n" + SUBAGENT_DELEGATION
    if makes_copies:
        prompt += "\n" + COPY_DELEGATION
    # See _today() for why the prompt carries the date.
    prompt += f"\nToday is {_today()}.\n"
    if setup.instructions:
        prompt += f"\n## Background: the main agent's task\n{setup.instructions.strip()}\n"
    copy_agent.instructions = prompt
    copy_agent.tools = tools
    return _with_approval(
        agent_tool(
            copy_agent,
            name=DELEGATE,
            description=(
                "Hand one part of your task to a delegate: a new agent set up like you, with a "
                "fresh context and a plan of its own. Say what the part covers, what it does not "
                "cover, and what to return."
            ),
        ),
        setup.approval,
    )


def _today() -> str:
    """Today's date for the prompts of the agent and its sub-agents.

    A model does not know the date; it guesses one from its training data and
    then distrusts tool results dated later. Without it, gpt-6-luna took "this
    weekend" in example 120 to be a June weekend and refused a December
    forecast as the wrong dates. How much this matters depends on the model.
    The date is fixed when the agent is built.
    """
    return dt.date.today().strftime("%A, %B %d, %Y")


def agent_harness(
    name: str,
    *,
    model: Union[str, Any] = "",
    instructions: str = "",
    tools: Optional[Sequence[Any]] = None,
    subagents: Optional[Sequence[Agent]] = None,
    approval: Iterable[str] = (),
    max_turns: int = 50,
    max_depth: int = 3,
    agents: Optional[Sequence[Agent]] = None,
    delegate: bool = True,
    **agent_kwargs: Any,
) -> Agent:
    """Build an :class:`Agent` with planning, file tools and sub-agents.

    Args:
        name: Agent name.
        model: Model for the agent, as ``provider/model``.
        instructions: Your instructions. They follow the harness's default
            prompt, which explains planning, files and delegation.
        tools: Your own tools, in addition to the harness tools.
        subagents: Agents the agent can only call, as tools. Each is copied and
            the copy gets the file tools and a directory of its own in the
            shared workspace. To let the agent also hand the conversation to an
            agent, list it in ``agents`` instead.
            Sub-agents do not get ``harness_write_todos``. A sub-agent gets
            sub-agents of its own by listing ``agent_tool(other_agent)`` in its
            tools; the harness wires those the same way. A sub-agent's own
            ``agents`` work as they do for the agent (see ``agents``); one with
            another strategy, such as a sequential pipeline, raises
            ``ValueError``.

            The agent can also hand parts of the task to copies of itself
            (see ``delegate``).
        approval: Names of tools that pause for human approval before they
            run, for example ``["harness_write_file"]``. Applies to sub-agents too.
            A sub-agent's name, or ``harness_delegate``, makes starting that
            sub-agent or a copy wait for approval. A name that matches no tool
            or sub-agent raises ``ValueError``; so does the name of an agent in
            ``agents``, at any level, because a handoff to it would not wait.
            Name the tools that agent uses instead: their approval holds
            whether it is called or handed the conversation.
        max_turns: Turn limit for the agent loop; agent harnesses need more than
            the ``Agent`` default.
        max_depth: How many levels of sub-agents and copies may nest below the
            agent. ``1`` allows sub-agents and copies but none of their own. A
            deeper sub-agent definition raises ``ValueError`` when the agent is
            built; a copy deep in the tree gets only the sub-agents that fit
            below it.
        agents: Agents the agent can work with in either of two ways, and the
            model picks one each time. It can call an agent, like a sub-agent:
            the agent works in a directory of its own and returns its result.
            Or it can hand the conversation to it, with a
            ``<name>_transfer_to_<agent>`` tool: the chosen agent answers instead
            of it, and does not return. Use ``agents`` when you are not sure
            which you need; use ``subagents`` for an agent that must only be
            called. A handoff adds no level, so a handoff chain can be as long
            as you define it; a call adds one. An agent here, or in a
            sub-agent's own ``agents``, that does not fit within ``max_depth``
            when called is only handed off to. Agents cannot form a cycle: a
            handoff or a call that returns to an agent above it raises
            ``ValueError``.

            An agent handed the conversation takes over the agent's place: it
            is built as an agent harness too, works in the same directory and
            gets the same approval, ``max_turns``, ``max_depth`` and
            ``delegate``. Its other settings, such as ``guardrails`` and
            ``temperature``, are its own; ``agent_kwargs`` apply only to the
            top-level agent. A sub-agent's own ``agents`` work the same way and
            take over that sub-agent's place. Only handoff is supported as the
            strategy: an agent here, or a sub-agent, whose own ``agents`` use
            another strategy raises ``ValueError``.
        delegate: Give the agent ``harness_delegate``, which hands a part of
            the task to a copy of the agent: the same tools and sub-agents, a
            plan of its own and your instructions as background. Copies make
            copies of their own down to ``max_depth``. A copy keeps the
            agent's settings, such as ``guardrails``, ``temperature`` and
            ``credentials``; only those for the top-level agent alone, such as
            ``output_type``, ``termination`` and ``memory``, are left out.

            On by default. The agent decides when to use it, guided by the
            harness prompt: for parts that stand on their own and each need
            much reading, such as several companies or modules that each take
            many pages or files, when only each part's outcome is needed; not
            for parts of one or two quick calls. Copies keep that material out
            of the agent's context; they do not save tokens, and often use
            more. Pass ``delegate=False`` to leave copies out: each level of
            copies adds a copy of the agent's definition, and the tool's
            description is in every prompt.
        **agent_kwargs: Passed through to :class:`Agent`.

    The files are stored through Conductor's file API, which needs
    ``conductor.file-storage.enabled=true`` on the server. The server decides
    where they are stored.

    Limits: a redelivered or retried tool task does not write twice when the
    attempt before it stored its file; the check reaches one attempt back. Two
    edits of one file that run at the same time, on several worker threads or
    hosts, can lose one of them.

    Run the agent harness as a top-level execution, for example with
    ``runtime.run()``. Its sub-agents are found by their parent workflow, so an
    agent harness started as a sub-workflow, such as an ``agent_tool`` of another
    agent, is treated as a sub-agent: it writes only in its own directory.
    """
    if max_depth < 1:
        raise ValueError(f"max_depth must be at least 1, got {max_depth}")
    check_no_cycle([*(subagents or ()), *(agents or ()), *nested_agents(tools)])
    check_handoff(name, agents or (), agent_kwargs.get("strategy", Strategy.HANDOFF))
    approval = tuple(approval)
    check_approval(
        approval,
        [write_todos, *FILE_TOOLS, *(tools or ())],
        subagents or (),
        agents or (),
        delegate,
    )
    setup = _Setup(
        name=name,
        model=model,
        instructions=instructions,
        tools=tuple(tools or ()),
        subagents=tuple(subagents or ()),
        approval=approval,
        max_turns=max_turns,
        max_depth=max_depth,
        delegate=delegate,
        handoffs=tuple(agents or ()),
    )
    agent = _harness_agent(setup, agent_kwargs)
    check_one_wiring_per_name(agent)
    return agent


def _harness_agent(
    setup: _Setup,
    agent_kwargs: dict,
    *,
    takes_over: bool = False,
    base: Optional[Agent] = None,
) -> Agent:
    """The top-level agent of *setup*, with the agents it can hand off to.

    With *base*, the agent is a copy of that user-defined agent and keeps its
    other settings; without, it is a new Agent with *agent_kwargs*.
    """
    agent_tools: List[Any] = [*_own_tools(setup), *_subagent_tools(setup, 1, skip_too_deep=False)]
    prompt = DELEGATING_INSTRUCTIONS if setup.delegate else DEFAULT_INSTRUCTIONS
    # See _today() for why the prompt carries the date.
    full_instructions = f"{prompt}\nToday is {_today()}.\n"
    if setup.handoffs:
        full_instructions += f"\n{HANDOFF_CHOICE}"
    if takes_over:
        full_instructions += f"\n{TAKEOVER_INSTRUCTIONS}"
    if setup.instructions:
        full_instructions += f"\n## Your task\n{setup.instructions.strip()}\n"
    kwargs = dict(agent_kwargs)
    if setup.handoffs:
        kwargs["agents"] = [_handoff_agent(h, setup) for h in setup.handoffs]
    if base is None:
        agent = Agent(
            name=setup.name,
            model=setup.model,
            instructions=full_instructions,
            tools=agent_tools,
            max_turns=setup.max_turns,
            **kwargs,
        )
    else:
        # A copy of the user's agent keeps the settings the harness does not set.
        agent = copy.copy(base)
        agent.model = setup.model
        agent.instructions = full_instructions
        agent.tools = agent_tools
        agent.max_turns = setup.max_turns
        agent.agents = kwargs.get("agents", [])
        agent.metadata = kwargs.get("metadata", agent.metadata)
    if setup.delegate:
        # Copies are made from the finished agent, so they carry its settings.
        agent.tools = [*agent.tools, _delegate_tool(setup, 1, agent)]
    return agent


def _described(agent: Agent) -> dict:
    """*agent*'s metadata with a description for the agent that hands off to it.

    The server shows the description in the ``transfer_to_<name>`` tool; without
    one it shows the agent's whole instructions, which here include the
    harness's prompt. The user's own instructions describe the agent instead.
    """
    meta = dict(getattr(agent, "metadata", None) or {})
    if not meta.get("description") and isinstance(agent.instructions, str):
        meta["description"] = agent.instructions.strip()
    return meta


def _handoff_agent(spec: Agent, seat: _Setup) -> Agent:
    """*spec* as an agent harness that takes over from the top-level agent of *seat*.

    It works where the top-level agent worked (see harness_lineage.seat_of), so it
    gets what that agent has: a plan, the file tools, copies if the agent has
    them, and its agent tools wired as sub-agents. Approval, max_turns, max_depth
    and delegate carry over. Its other settings, such as guardrails, stay its own.
    """
    if not isinstance(spec.instructions, str):
        raise ValueError(f"handoff agent {spec.name} needs string instructions")
    check_handoff(spec.name, spec.agents or [], spec.strategy)
    tools = [t for t in spec.tools or [] if nested_agent(t) is None]
    subagents = nested_agents(spec.tools)
    setup = dataclasses.replace(
        seat,
        name=spec.name,
        model=spec.model or seat.model,
        instructions=spec.instructions,
        tools=tuple(tools),
        subagents=tuple(subagents),
        handoffs=tuple(spec.agents or ()),
    )
    return _harness_agent(setup, {"metadata": _described(spec)}, takes_over=True, base=spec)


# Public API. The tools, prompts and settings are internal: users get them
# through agent_harness() and should not attach them to other agents.
__all__ = [
    "agent_harness",
    "export_run",
    "list_run_files",
    "read_run_file",
]
