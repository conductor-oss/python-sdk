"""Agent harness: planning, files and sub-agents on top of a plain ``Agent``.

An agent harness runs for a long time and does many steps. The harness keeps three
things out of the conversation so the model's context stays small:

- the plan, in ``_agent_state`` through :func:`write_todos`, private to the
  agent that wrote it and shown to it on every turn;
- large data, in files of a run-scoped workspace shared with the sub-agents of
  the same run, stored through Conductor's file API (see
  :mod:`conductor.ai.agents.harness_files`);
- delegated work, in sub-agents that return a short result and never see the
  parent's plan or history.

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

from conductor.ai.agents.agent import Agent
from conductor.ai.agents.harness_files import (
    export_run,
    list_run_files,
    read_run_file,
)
from conductor.ai.agents.harness_prompts import DEFAULT_INSTRUCTIONS, SUBAGENT_INSTRUCTIONS
from conductor.ai.agents.harness_tools import (  # noqa: F401 (names the prompts and callers read)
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


def _name_of(obj: Any) -> Optional[str]:
    try:
        return get_tool_def(obj).name
    except TypeError:
        return None


def _tool_names(tools: Sequence[Any]) -> set:
    return {n for n in (_name_of(t) for t in tools) if n}


def _check_approval(approval: Tuple[str, ...], tools: Sequence[Any], subagents: Sequence[Agent]) -> None:
    """Refuse an approval name that matches no tool: a typo would leave the tool unguarded."""
    known = _tool_names(tools)
    for sub in subagents:
        known |= _tool_names(sub.tools or [])
    unknown = sorted(set(approval) - known)
    if unknown:
        raise ValueError(
            f"approval names no tool of the agent or its sub-agents: {', '.join(unknown)}"
        )


def _describe(sub: Agent) -> str:
    meta = getattr(sub, "metadata", None) or {}
    desc = meta.get("description")
    if desc:
        return str(desc)
    return f"Delegate a self-contained task to the {sub.name} agent. Give it everything it needs."


def _as_subagent(sub: Agent, approval: Tuple[str, ...]) -> Agent:
    """A copy of *sub* with the file tools and sub-agent file rules added.

    The caller's object is left unchanged, so the same agent can be used
    elsewhere without the harness tools.
    """
    copied = copy.copy(sub)
    existing = _tool_names(sub.tools or [])
    missing = [ft for ft in FILE_TOOLS if get_tool_def(ft).name not in existing]
    copied.tools = [
        *(_with_approval(t, approval) for t in sub.tools or []),
        *(_with_approval(t, approval) for t in missing),
    ]
    if isinstance(sub.instructions, str):
        copied.instructions = f"{sub.instructions.rstrip()}\n\nToday is {_today()}.\n\n{SUBAGENT_INSTRUCTIONS}"
    else:
        logger.warning(
            "Sub-agent %s has instructions of type %s; the harness adds its file rules "
            "and the date only to string instructions",
            sub.name,
            type(sub.instructions).__name__,
        )
    return copied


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
    **agent_kwargs: Any,
) -> Agent:
    """Build an :class:`Agent` with planning, file tools and sub-agents.

    Args:
        name: Agent name.
        model: Model for the agent, as ``provider/model``.
        instructions: Your instructions. They follow the harness's default
            prompt, which explains planning, files and delegation.
        tools: Your own tools, in addition to the harness tools.
        subagents: Agents to expose as tools. Each is copied and the copy gets
            the file tools and a directory of its own in the shared workspace.
            Sub-agents do not get ``harness_write_todos``.
        approval: Names of tools that pause for human approval before they
            run, for example ``["harness_write_file"]``. Applies to sub-agents too.
            A name that matches no tool raises ``ValueError``.
        max_turns: Turn limit for the agent loop; agent harnesses need more than
            the ``Agent`` default.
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
    approval = tuple(approval)
    _check_approval(approval, [write_todos, *FILE_TOOLS, *(tools or ())], subagents or ())
    agent_tools: List[Any] = [_with_approval(write_todos, approval)]
    agent_tools.extend(_with_approval(t, approval) for t in FILE_TOOLS)
    agent_tools.extend(_with_approval(t, approval) for t in tools or ())

    for sub in subagents or ():
        agent_tools.append(
            agent_tool(_as_subagent(sub, approval), name=sub.name, description=_describe(sub))
        )

    # See _today() for why the prompt carries the date.
    full_instructions = f"{DEFAULT_INSTRUCTIONS}\nToday is {_today()}.\n"
    if instructions:
        full_instructions += f"\n## Your task\n{instructions.strip()}\n"

    return Agent(
        name=name,
        model=model,
        instructions=full_instructions,
        tools=agent_tools,
        max_turns=max_turns,
        **agent_kwargs,
    )


# Public API. The tools, prompts and settings are internal: users get them
# through agent_harness() and should not attach them to other agents.
__all__ = [
    "agent_harness",
    "export_run",
    "list_run_files",
    "read_run_file",
]
