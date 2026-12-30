"""The agent harness's tools: the plan (``harness_write_todos``) and the file tools.

They are ordinary ``@tool`` workers. :func:`conductor.ai.agents.harness.agent_harness`
attaches them to an agent; they are not meant to be attached by hand.
"""

from __future__ import annotations

import logging
import posixpath
from enum import Enum
from typing import Any, Dict, List, Optional, Union

from conductor.ai.agents import harness_files, harness_lineage
from conductor.ai.agents.harness_handoff import HANDOFF_FILE, handoff_text
from conductor.ai.agents.tool import ToolContext, tool

logger = logging.getLogger("conductor.ai.agents.harness_tools")

TODOS_KEY = "todos"
"""Key under which the plan lives in ``ToolContext.state`` (``_agent_state``).

The value is ``{"items": [...]}`` rather than a bare list: the server merges a
list-valued update by appending its new items to the stored list, which would
keep every superseded step; an object-valued update replaces the stored one.
"""


TODO_ITEMS_KEY = "items"
"""Key of the list of steps inside the ``TODOS_KEY`` object."""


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
# The agent tool that hands part of a task to a copy of the agent. It runs as a
# sub-workflow, so it names no Conductor task.
DELEGATE = "harness_delegate"

# Lines harness_read_file returns when the model does not ask for a limit.
READ_LIMIT = 2000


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
    try:
        cleaned = _validate_todos(todos)
    except ValueError as e:
        return _refused(WRITE_TODOS, e, context)
    previous = stored_todos(context.state) if context is not None else None
    if context is not None:
        context.state[TODOS_KEY] = {TODO_ITEMS_KEY: cleaned}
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
        items = value.get(TODO_ITEMS_KEY)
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


def _refused(
    tool_name: str, error: Union[str, Exception], context: Optional[ToolContext], **out: Any
) -> dict:
    """A mistake the model can fix, returned as the tool's result.

    Raising would fail the task: the server retries it with the same arguments,
    and each failure counts toward the tool's circuit breaker, which then stays
    open for every run on the worker. Logged, because a returned error leaves no
    failed task behind: an agent that repeats the mistake is visible only here.
    """
    logger.warning(
        "Refused %s in execution %s, task %s: %s",
        tool_name,
        context.execution_id if context else "",
        context.task_id if context else "",
        error,
    )
    return {**out, "error": str(error)}


# ── File tools ──────────────────────────────────────────────────────────


def _display(path: str) -> str:
    return "/" + path


def _writer(entry: harness_files.FileEntry, context: Optional[ToolContext]) -> str:
    if not entry.owner:
        return ""
    if context is not None and entry.owner == context.execution_id:
        return "you"
    return f"another agent ({entry.owner[:harness_files.SHORT_ID]})"


@tool(name=LS)
def ls(path: str = "", context: ToolContext = None) -> dict:
    """List the files and directories at a path in the workspace.

    Args:
        path: Directory to list. Relative paths start at your own directory;
            "/" is the root of the workspace. Default is your own directory.

    Returns:
        The entries with their type, size in bytes, and who wrote each file.
    """
    try:
        target = harness_files.resolve(context, path)
    except harness_files.PathError as e:
        return _refused(LS, e, context, path=path, entries=[])
    files = harness_files.list_files(context)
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
    # Listed without a size: the size would mean building every earlier conversation.
    if _is_handoff_file(context, posixpath.join(target, HANDOFF_FILE)):
        entries[HANDOFF_FILE] = {
            "name": HANDOFF_FILE,
            "type": "file",
            "written_by": "the agents before you (read-only)",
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
    if offset < 0:
        return _refused(READ_FILE, f"offset must be 0 or more, not {offset}", context, path=path)
    if limit < 1:
        return _refused(READ_FILE, f"limit must be 1 or more, not {limit}", context, path=path)
    try:
        target = harness_files.resolve(context, path)
    except harness_files.PathError as e:
        return _refused(READ_FILE, e, context, path=path)
    text = _handoff(context, target)
    if text is None:
        entry, _ = harness_files.lookup(context, target)
        if entry is None:
            return {"path": _display(target), "error": "no such file"}
        # The file API has no ranged read, so the whole file is downloaded. Agent
        # files are notes and reports, kilobytes in size.
        text = harness_files.text_of(harness_files.read(context, entry))
        if text is None:
            return {"path": _display(target), "size": entry.size, "error": "not a text file"}
    lines = text.splitlines()
    chunk = lines[offset : offset + limit]
    return {
        "path": _display(target),
        "content": "\n".join(chunk),
        "total_lines": len(lines),
        "offset": offset,
        "returned_lines": len(chunk),
    }


def _handoff(context: Optional[ToolContext], target: str) -> Optional[str]:
    """The conversation the caller took over, when it reads ``handoff.md`` in its own directory."""
    if not _is_handoff_file(context, target):
        return None
    return handoff_text(context.execution_id)


def _is_handoff_file(context: Optional[ToolContext], target: str) -> bool:
    """Whether *target* is the caller's ``handoff.md``, which is built when read and cannot be written."""
    if context is None or target != posixpath.join(harness_files.home_of(context), HANDOFF_FILE):
        return False
    return bool(harness_lineage.predecessors(context.execution_id))


_HANDOFF_READ_ONLY = (
    f"{HANDOFF_FILE} is the conversation you took over and cannot be changed. "
    "Write your notes to another file."
)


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
    entry = harness_files.write(context, target, text.encode("utf-8"), written)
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
    try:
        target = harness_files.resolve(context, path)
        harness_files.check_writable(context, target)
        harness_files.check_path(context, target)
    except harness_files.PathError as e:
        return _refused(WRITE_FILE, e, context, path=path)
    if _is_handoff_file(context, target):
        return _refused(WRITE_FILE, _HANDOFF_READ_ONLY, context, path=_display(target))
    if content is None:
        return {"path": _display(target), "error": f"content {_CUT_OFF}"}
    _, written = harness_files.lookup(context, target)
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
    try:
        target = harness_files.resolve(context, path)
        harness_files.check_writable(context, target)
        harness_files.check_path(context, target)
    except harness_files.PathError as e:
        return _refused(EDIT_FILE, e, context, path=path, replacements=0)
    if _is_handoff_file(context, target):
        return _refused(EDIT_FILE, _HANDOFF_READ_ONLY, context, path=_display(target), replacements=0)
    if not old_string:
        return _refused(EDIT_FILE, "old_string is empty", context, path=_display(target), replacements=0)
    if new_string is None:
        return {"path": _display(target), "error": f"new_string {_CUT_OFF}", "replacements": 0}
    entry, done = harness_files.lookup(context, target)
    if done is not None:
        # This task, or the attempt it retries, already applied its edit.
        return {"path": _display(target), "replacements": None, "note": "already applied"}
    if entry is None:
        return {"path": _display(target), "error": "no such file"}
    text = harness_files.text_of(harness_files.read(context, entry))
    if text is None:
        return {"path": _display(target), "error": "not a text file", "replacements": 0}
    parts = text.split(old_string)
    count = len(parts) - 1
    if count == 0:
        return {"path": _display(target), "error": "old_string not found", "replacements": 0}
    if count > 1 and not replace_all:
        return {
            "path": _display(target),
            "error": f"old_string occurs {count} times; include more context or set replace_all",
            "replacements": 0,
        }
    out = _store(context, target, new_string.join(parts), None)
    out["replacements"] = count if replace_all else 1
    return out


FILE_TOOLS = (ls, read_file, write_file, edit_file)
