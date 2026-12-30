"""The conversation an agent takes over in a handoff.

An agent a handoff starts takes over the place of the agent it came from (see
:mod:`conductor.ai.agents.harness_lineage`), and should know what was said and
done there. The server starts it with only the first message, so the harness
rebuilds the conversation from the server's records: each agent's last model
call holds that agent's whole conversation as its input, and the handoff as
its output.

The agent reads it as the file ``handoff.md`` in its own directory. The file is
not stored: :func:`handoff_text` builds it when it is read, for the agent that
reads it, from every agent before it in the same place, oldest first. It cannot
be written.

Two limits follow from the source. If the server condensed an agent's history
before its last model call, the file holds the condensed conversation, with old
tool results cut short. And reading an agent's model calls downloads all of its
tasks with their messages, which for a long agent can be megabytes; that is
done once per agent and process.
"""

from __future__ import annotations

import json
import re
import threading
from collections import OrderedDict
from typing import Any, Dict, List, Optional

from conductor.ai.agents import harness_lineage
from conductor.ai.agents.harness_support import workflow_client
from conductor.client.http.models.task_result_status import TaskResultStatus
from conductor.client.workflow.task.task_type import TaskType

HANDOFF_FILE = "handoff.md"
"""The file name, in the agent's own directory, of the conversation it took over."""

_TITLE = "# Handoff: the conversation before you took over"
# An earlier agent in the chain that read its own handoff file has that text in its
# conversation. The file already shows the earlier agents, so the copy is left out.
_EARLIER = "(the handoff file of this agent: the conversations above)"

# The server puts the agent's state, its plan among it, before the user's message on
# every turn (JavaScriptBuilder's context injection). That was for the agent before;
# the agent that takes over sees its own state.
_STATE_BLOCK = re.compile(r"\AContext:\n```json\n.*?\n```\n\n", re.S)

# Internal inputs the server adds to a tool call; they say nothing about the call.
_INTERNAL_ARGS = {"method", "_agent_tool_name", "_agent_state", "_allowed_commands"}

# Conversations are whole model inputs, up to megabytes each: keep a few chains' worth.
CONVERSATION_CACHE_LIMIT = 32

_conversations: "OrderedDict[str, str]" = OrderedDict()
_conversations_lock = threading.Lock()


def handoff_text(execution: str) -> Optional[str]:
    """The conversations of the agents *execution* took over from, or None if it took over from none."""
    chain = harness_lineage.predecessors(execution)
    if not chain:
        return None
    intro = (
        "You took over from the agents below, in this order. Their conversations are "
        "shown as they happened, without their instructions."
    )
    return "\n".join([_TITLE, "", intro, "", *map(_conversation, chain)])


def _conversation(execution: str) -> str:
    """One agent's conversation, from its last model call. It ended with the handoff, so it is cached."""
    with _conversations_lock:
        cached = _conversations.get(execution)
    if cached is not None:
        return cached
    wf = workflow_client().get_workflow(execution, include_tasks=True)
    calls = [
        t
        for t in wf.tasks or []
        if t.task_type == TaskType.LLM_CHAT_COMPLETE and t.status == TaskResultStatus.COMPLETED
    ]
    lines = [f"## {harness_lineage.name_of(execution)} ({execution})", ""]
    if not calls:
        lines.append("(no model call recorded)")
    else:
        last = calls[-1]
        for message in (last.input_data or {}).get("messages") or []:
            lines.extend(_message(message))
        lines.extend(_output(last.output_data or {}))
    text = "\n".join(lines) + "\n"
    with _conversations_lock:
        _conversations[execution] = text
        while len(_conversations) > CONVERSATION_CACHE_LIMIT:
            _conversations.popitem(last=False)
    return text


def _message(message: Dict[str, Any]) -> List[str]:
    role = message.get("role")
    if role == "system":
        return []
    if role == "tool_call":
        return [f"**called** {_call(c)}" for c in message.get("toolCalls") or []]
    text = message.get("message")
    if role == "tool":
        names = ", ".join(c.get("name", "") for c in message.get("toolCalls") or [])
        if isinstance(text, str) and _TITLE in text:
            text = _EARLIER
        return [f"**result of {names}**: {text}", ""]
    if role == "user" and isinstance(text, str):
        text = _STATE_BLOCK.sub("", text)
    return [f"**{role}**: {text}", ""]


def _output(output: Dict[str, Any]) -> List[str]:
    lines = []
    result = output.get("result")
    if result and isinstance(result, str):
        lines += [f"**assistant**: {result}", ""]
    lines += [f"**called** {_call(c)}" for c in output.get("toolCalls") or []]
    return lines


def _call(call: Dict[str, Any]) -> str:
    args = {k: v for k, v in (call.get("inputParameters") or {}).items() if k not in _INTERNAL_ARGS}
    return f"{call.get('name')}({json.dumps(args, ensure_ascii=False)})"
