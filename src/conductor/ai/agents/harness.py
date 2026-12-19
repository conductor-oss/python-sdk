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
from enum import Enum
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from conductor.ai.agents import harness_files
from conductor.ai.agents.agent import Agent
from conductor.ai.agents.harness_files import (
    export_run,
    list_run_files,
    read_run_file,
)
from conductor.ai.agents.tool import ToolContext, agent_tool, get_tool_def, tool

logger = logging.getLogger("conductor.ai.agents.harness")

TODOS_KEY = "todos"
"""Key under which the plan lives in ``ToolContext.state`` (``_agent_state``).

The value is ``{"items": [...]}`` rather than a bare list: the server merges a
list-valued update by appending its new items to the stored list, which would
keep every superseded step; an object-valued update replaces the stored one.
"""


class TodoStatus(str, Enum):
    """The status of one step in the plan."""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"


TODO_STATUSES = tuple(s.value for s in TodoStatus)

# Tool names, which are also the Conductor task names. Prompts and callers read these.
WRITE_TODOS = "harness_write_todos"
LS = "harness_ls"
READ_FILE = "harness_read_file"
WRITE_FILE = "harness_write_file"
EDIT_FILE = "harness_edit_file"

# Lines harness_read_file returns when the model does not ask for a limit.
READ_LIMIT = 2000

DEFAULT_INSTRUCTIONS = f"""\
You are a capable agent that works through long tasks step by step. You have a
plan, a file workspace, and possibly sub-agents. Use them like this.

## Plan first with {WRITE_TODOS}
If the task needs more than one step, your first action is {WRITE_TODOS} with the
full list of steps, each with status "{TodoStatus.PENDING.value}". Do this before any other tool
call. Then, as you work: set a step to "{TodoStatus.IN_PROGRESS.value}" when you start it, and
call {WRITE_TODOS} again to mark it "{TodoStatus.COMPLETED.value}" the moment it is done. Send the
whole list every time; it replaces the previous one. Call {WRITE_TODOS} only when
a status changes, never twice in a row, and never skip the plan on a multi-step
task. Your current plan is shown to you under "Context" on every turn.

## Files
You see every file in this run. A sub-agent sees your files and its own, but
not those of other sub-agents or of its earlier calls. Paths that start with "/"
are absolute; a relative path is resolved from your own directory, which for you
is the root, so "/report.md" and "report.md" are the same file. Write anything
long or anything worth keeping to a file instead of repeating it in the
conversation: research notes, drafts, the final report. Read a file only when
you need its content. Use {EDIT_FILE} for small changes; use {WRITE_FILE} to create
or replace a whole file. Use the file names your instructions ask for. Sub-agents
write in their own directories under /subagents/; read their results from the
paths they return. A sub-agent's directory belongs to it: you can read it but
not change it. If two agents write the same path, the last write wins.

## Sub-agents
Each sub-agent is a tool. Delegate a self-contained piece of work with a clear
request and everything it needs to know; it does not see your plan or this
conversation. It writes long results to a file in its own directory and returns
a short summary plus the file path. Delegate when a step would otherwise fill
your context with material you only need a summary of. Every call starts a fresh
sub-agent in a new directory: it does not remember earlier calls and cannot read
their files. To send work back, say what to fix and include what it needs from
the earlier result.

## Facts
Every fact you state must come from a source read in this run: a tool result,
a file, a page, or a sub-agent's result that names its source. Never invent or
guess a name, number, date, identifier or quote. Give the source of each claim
(a URL, an issue, a commit, a file) so that a reader can check it. Answer what
the sources support; do not hold back an answer because some data is missing.
Say what it rests on and what is missing, mark what you could not confirm as
unverified, and call an estimate or a sample what it is.

## Calling several tools at once
You can call several tools or sub-agents in one response; they run at the same
time and you get all the results together. Do this whenever the calls do not
depend on each other.

## Long tool results
A tool may keep a long result in a file and return its path and the first part
of the content. Read the file when you need the rest.

## Finishing
When every step is completed, give the user the result they asked for in your
final message, in the same turn or the next one. Marking the last todo
completed is not an answer, and the plan does not need further edits once it
is complete. If something cannot be done, say so and finish; do not rewrite
the plan to work around it.
"""

SUBAGENT_INSTRUCTIONS = f"""\
## Files
You are a sub-agent. You share a file workspace with the agent that called you,
and you have your own directory in it. A relative path such as "notes.md" is
inside your directory, and you can only write there. Read other files with
absolute paths such as "/report.md". Put long results in a file in your
directory. The calling agent sees only your final message, so finish with a
short summary and the full path of every file you wrote, as {WRITE_FILE} returned
it.

## Facts
Every fact you state must come from a source you read in this run: a tool
result, a file or a page. Never invent or guess a name, number, date,
identifier or quote. Give the source of each claim (a URL, an issue, a commit,
a file) so that the calling agent can check it. Mark what you could not
confirm as unverified, and call an estimate or a sample what it is.

## Calling several tools at once
You can call several tools in one response; they run at the same time and you
get all the results together. Do this whenever the calls do not depend on each
other.
"""


# ── Plan ────────────────────────────────────────────────────────────────


def _validate_todos(todos: Any) -> List[Dict[str, str]]:
    if not isinstance(todos, list):
        raise ValueError("todos must be a list of {content, status} items")
    cleaned: List[Dict[str, str]] = []
    for i, item in enumerate(todos):
        if not isinstance(item, dict):
            raise ValueError(f"todos[{i}] must be an object with content and status")
        content = str(item.get("content", "")).strip()
        status = str(item.get("status", TodoStatus.PENDING.value)).strip().lower()
        if not content:
            raise ValueError(f"todos[{i}].content is empty")
        if status not in TODO_STATUSES:
            raise ValueError(
                f"todos[{i}].status is {status!r}; expected one of {', '.join(TODO_STATUSES)}"
            )
        cleaned.append({"content": content, "status": status})
    return cleaned


@tool(name=WRITE_TODOS)
def write_todos(todos: List[Dict[str, Any]], context: ToolContext = None) -> dict:
    """Replace the plan for this run with a new list of steps.

    Each item is {"content": "<what to do>", "status": "pending" | "in_progress" | "completed"}.
    Send the complete list every time; it replaces the previous plan. Keep one
    item in_progress at a time and mark a step completed as soon as it is done.

    Args:
        todos: The full list of steps with their current status.

    Returns:
        The stored plan and a one-line progress summary.
    """
    cleaned = _validate_todos(todos)
    previous = stored_todos(context.state) if context is not None else None
    if context is not None:
        context.state[TODOS_KEY] = {"items": cleaned}
    done = sum(1 for t in cleaned if t["status"] == TodoStatus.COMPLETED.value)
    out: Dict[str, Any] = {"todos": cleaned, "summary": f"{done}/{len(cleaned)} completed"}
    # A clear stop signal: models otherwise keep polishing a finished plan
    # instead of answering, until the turn limit ends the run.
    if done == len(cleaned):
        out["next"] = (
            "All steps are completed. Reply to the user with the result now; "
            f"do not call {WRITE_TODOS} again."
        )
    elif previous == cleaned:
        out["next"] = "The plan is unchanged. Continue with the in-progress step."
    return out


def stored_todos(state: Optional[Dict[str, Any]]) -> Optional[List[Dict[str, str]]]:
    """The plan held in an agent state dict, or None when none was written."""
    if not state:
        return None
    value = state.get(TODOS_KEY)
    if isinstance(value, dict):
        items = value.get("items")
        return list(items) if isinstance(items, list) else None
    return None


# The reflected schema for List[Dict[str, Any]] has no item properties, which
# leaves weaker models guessing the field names. Spell the item out.
write_todos._tool_def.input_schema = {  # type: ignore[attr-defined]
    "type": "object",
    "properties": {
        "todos": {
            "type": "array",
            "description": "The full list of steps with their current status.",
            "items": {
                "type": "object",
                "properties": {
                    "content": {"type": "string", "description": "What this step does."},
                    "status": {"type": "string", "enum": list(TODO_STATUSES)},
                },
                "required": ["content", "status"],
            },
        }
    },
    "required": ["todos"],
}


# ── Workspace ───────────────────────────────────────────────────────────

# ── File tools ──────────────────────────────────────────────────────────


def _display(path: str) -> str:
    return "/" + path


def _writer(entry: harness_files.FileEntry, context: Optional[ToolContext]) -> str:
    if not entry.owner:
        return ""
    if context is not None and entry.owner == context.execution_id:
        return "you"
    return f"another agent ({entry.owner[:8]})"


@tool(name=LS)
def ls(path: str = "", context: ToolContext = None) -> dict:
    """List the files and directories at a path in the workspace.

    Args:
        path: Directory to list. Relative paths start at your own directory;
            "/" is the root of the workspace. Default is your own directory.

    Returns:
        The entries with their type, size in bytes, and who wrote each file.
    """
    target = harness_files.resolve(context, path)
    files = harness_files.backend().list(context)
    if target in files:
        return {"path": _display(target), "entries": [], "error": "not a directory"}
    prefix = target + "/" if target else ""
    entries: Dict[str, dict] = {}
    for p, entry in files.items():
        if not p.startswith(prefix):
            continue
        name, _, rest = p[len(prefix) :].partition("/")
        if rest:
            entries.setdefault(name, {"name": name, "type": "dir", "size": 0})
        else:
            entries[name] = {
                "name": name,
                "type": "file",
                "size": entry.size,
                "written_by": _writer(entry, context),
            }
    if not entries and target:
        return {"path": _display(target), "entries": [], "error": "no such directory"}
    return {"path": _display(target), "entries": [entries[k] for k in sorted(entries)]}


@tool(name=READ_FILE)
def read_file(
    path: str, offset: int = 0, limit: int = READ_LIMIT, context: ToolContext = None
) -> dict:
    """Read a text file from the workspace.

    Args:
        path: File path. Relative paths start at your own directory.
        offset: First line to return, counting from 0.
        limit: Maximum number of lines to return.

    Returns:
        The requested lines and the file's total line count.
    """
    target = harness_files.resolve(context, path)
    entry, _ = harness_files.backend().lookup(context, target)
    if entry is None:
        return {"path": _display(target), "error": "no such file"}
    text = _text(harness_files.backend().read(context, entry))
    if text is None:
        return {"path": _display(target), "size": entry.size, "error": "not a text file"}
    if offset < 0:
        raise ValueError(f"offset must be 0 or more, not {offset}")
    if limit < 1:
        raise ValueError(f"limit must be 1 or more, not {limit}")
    lines = text.splitlines()
    chunk = lines[offset : offset + limit]
    return {
        "path": _display(target),
        "content": "\n".join(chunk),
        "total_lines": len(lines),
        "offset": offset,
        "returned_lines": len(chunk),
    }


def _text(data: bytes) -> Optional[str]:
    """*data* as text, or None when it is not UTF-8, such as a file another worker uploaded."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


# A tool call cut off at the model's output token limit arrives without its long argument.
_CUT_OFF = (
    "is missing. Your response was probably cut off at the output token limit. "
    "Write the file in smaller parts: write the first part, then add the rest with edit_file."
)


def _store(
    context: Optional[ToolContext],
    target: str,
    text: str,
    written: Optional[harness_files.FileEntry],
) -> dict:
    entry = harness_files.backend().write(context, target, text.encode("utf-8"), written)
    return {"path": _display(target), "bytes": entry.size}


@tool(name=WRITE_FILE)
def write_file(path: str, content: str, context: ToolContext = None) -> dict:
    """Create or replace a text file in the workspace.

    Args:
        path: File path. Relative paths start at your own directory.
        content: The full file content.

    Returns:
        The absolute path written and its size in bytes.
    """
    if content is None:
        return {"path": path, "error": f"content {_CUT_OFF}"}
    target = harness_files.resolve(context, path)
    harness_files.check_writable(context, target)
    harness_files.backend().check_path(context, target)
    _, written = harness_files.backend().lookup(context, target)
    return _store(context, target, content, written)


@tool(name=EDIT_FILE)
def edit_file(
    path: str,
    old_string: str,
    new_string: str,
    replace_all: bool = False,
    context: ToolContext = None,
) -> dict:
    """Replace text in a workspace file.

    Args:
        path: File path. Relative paths start at your own directory.
        old_string: The exact text to find. It must occur once unless replace_all is set.
        new_string: The replacement text.
        replace_all: Replace every occurrence instead of requiring a unique match.

    Returns:
        The path edited and how many replacements were made.
    """
    target = harness_files.resolve(context, path)
    harness_files.check_writable(context, target)
    harness_files.backend().check_path(context, target)
    if not old_string:
        raise ValueError("old_string is empty")
    if new_string is None:
        return {"path": _display(target), "error": f"new_string {_CUT_OFF}", "replacements": 0}
    store = harness_files.backend()
    entry, done = store.lookup(context, target)
    if done is not None:
        # A retried delivery of a call that already applied its edit.
        return {"path": _display(target), "replacements": None, "note": "already applied"}
    if entry is None:
        return {"path": _display(target), "error": "no such file"}
    text = _text(store.read(context, entry))
    if text is None:
        return {"path": _display(target), "error": "not a text file", "replacements": 0}
    count = text.count(old_string)
    if count == 0:
        return {"path": _display(target), "error": "old_string not found", "replacements": 0}
    if count > 1 and not replace_all:
        return {
            "path": _display(target),
            "error": f"old_string occurs {count} times; include more context or set replace_all",
            "replacements": 0,
        }
    updated = (
        text.replace(old_string, new_string)
        if replace_all
        else text.replace(old_string, new_string, 1)
    )
    out = _store(context, target, updated, None)
    out["replacements"] = count if replace_all else 1
    return out


FILE_TOOLS = (ls, read_file, write_file, edit_file)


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
        max_turns: Turn limit for the agent loop; agent harnesses need more than
            the ``Agent`` default.
        **agent_kwargs: Passed through to :class:`Agent`.

    The files are stored through Conductor's file API, which needs
    ``conductor.file-storage.enabled=true`` on the server. The server decides
    where they are stored.

    Run the agent harness as a top-level execution, for example with
    ``runtime.run()``. Its sub-agents are found by their parent workflow, so an
    agent harness started as a sub-workflow, such as an ``agent_tool`` of another
    agent, is treated as a sub-agent: it writes only in its own directory.
    """
    approval = tuple(approval)
    agent_tools: List[Any] = [write_todos]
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
