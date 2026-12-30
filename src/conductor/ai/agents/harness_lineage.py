"""The parent chain of agent harness executions, and who took over from whom.

A sub-agent runs as a sub-workflow of the agent that called it, so an
execution's parents tell which agent it is and which run it belongs to.

A handoff also runs as a sub-workflow: when an agent that has its own tools
transfers the conversation to one of its ``agents``, the server starts that
agent as a sub-workflow of it. That is not a parent and a child: the new agent
takes over the old one's place, its *seat*. :func:`previous` tells a handoff
apart from a sub-agent, and :func:`seat_of` follows handoffs back to the
execution whose place an agent holds, so that it works where that one worked.
"""

from __future__ import annotations

import logging
import re
from http import HTTPStatus
from typing import Dict, NamedTuple, Optional, Tuple

from conductor.ai.agents.harness_support import put, task_client, workflow_client

logger = logging.getLogger("conductor.ai.agents.harness_lineage")

# Sub-agents nest a few levels at most; a longer chain is a cycle or bad data.
MAX_DEPTH = 32

# The server names the task that starts a handoff <from>_transfer_<to>
# (AgentCompiler.compileHybrid).
_TRANSFER = "_transfer_"


class _Record(NamedTuple):
    """What the harness needs of one execution; none of it changes once it started."""

    name: str
    parent: Optional[str]
    parent_task: Optional[str]  # the parent's task that started this execution


def _task_ref(name: str) -> str:
    """The server's form of an agent name in a task reference (AgentCompiler.toRef)."""
    return re.sub(r"[^a-zA-Z0-9_]", "_", name or "")


class _Lineage:
    """Each execution's parent chain and handoffs, read once from the server and cached.

    A parent never changes. A failed lookup raises, so the tool call fails
    instead of writing to the wrong place.
    """

    def __init__(self):
        self._records: Dict[str, _Record] = {}
        self._chains: Dict[str, Tuple[str, ...]] = {}
        self._previous: Dict[str, Optional[str]] = {}
        self._unknown: Dict[str, bool] = {}

    def record(self, execution: str) -> _Record:
        cached = self._records.get(execution)
        if cached is not None:
            return cached
        wf = workflow_client().get_workflow(execution, include_tasks=False)
        found = _Record(
            name=getattr(wf, "workflow_name", None) or "",
            parent=getattr(wf, "parent_workflow_id", None),
            parent_task=getattr(wf, "parent_workflow_task_id", None),
        )
        put(self._records, execution, found)
        return found

    def previous(self, execution: str) -> Optional[str]:
        """The execution *execution* took over from in a handoff, or None.

        The server starts the agent a handoff goes to with the task
        ``<from>_transfer_<to>`` in the agent it takes over from (see
        AgentCompiler.compileHybrid); a sub-agent's task is named after the
        model's tool call instead.
        """
        if execution in self._previous:
            return self._previous[execution]
        rec = self.record(execution)
        found = None
        if rec.parent and rec.parent_task:
            ref = getattr(task_client().get_task(rec.parent_task), "reference_task_name", "") or ""
            expected = f"{_task_ref(self.record(rec.parent).name)}{_TRANSFER}{_task_ref(rec.name)}"
            found = rec.parent if ref == expected else None
            if found is None and _TRANSFER in ref:
                # Likely a handoff whose task the server now names differently.
                logger.warning(
                    "Execution %s was started by task %s, which looks like a handoff but is not "
                    "named %s; the harness treats it as a sub-agent",
                    execution,
                    ref,
                    expected,
                )
        put(self._previous, execution, found)
        return found

    def ancestors(self, execution: str, seen: Tuple[str, ...] = ()) -> Tuple[str, ...]:
        """*execution*'s parent, its parent's parent and so on, nearest first.

        *seen* holds the executions below this one in the walk, to stop a cycle.
        """
        cached = self._chains.get(execution)
        if cached is not None:
            return cached
        if execution in seen:
            raise ValueError(f"execution {seen[0]} has a cycle in its parent chain")
        if len(seen) >= MAX_DEPTH:
            raise ValueError(f"execution {seen[0]} is nested more than {MAX_DEPTH} levels")
        parent = self.record(execution).parent
        chain = (parent, *self.ancestors(parent, (*seen, execution))) if parent else ()
        put(self._chains, execution, chain)
        return chain

    def ancestors_if_known(self, execution: str) -> Tuple[str, ...]:
        """Like :meth:`ancestors`, but empty for an id the server does not know.

        The id comes from a file name, which any client can choose, so it may
        not name an execution at all. Other errors still raise.
        """
        if execution in self._unknown:
            return ()
        from conductor.client.http.rest import ApiException

        try:
            return self.ancestors(execution)
        except ApiException as e:
            if e.status != HTTPStatus.NOT_FOUND:
                raise
            logger.warning(
                "File writer %s is not an execution on the server; its files are hidden: %s",
                execution,
                e.reason,
                exc_info=True,
            )
            put(self._unknown, execution, True)
            return ()


_lineage = _Lineage()


def ancestors(execution: str) -> Tuple[str, ...]:
    """*execution*'s ancestors, nearest first; empty for a top-level execution."""
    return _lineage.ancestors(execution)


def root_of(execution: str) -> str:
    """The run's root execution: the top of *execution*'s parent chain."""
    chain = ancestors(execution)
    return chain[-1] if chain else execution


def previous(execution: str) -> Optional[str]:
    """The execution *execution* took over from in a handoff, or None."""
    return _lineage.previous(execution)


def seat_of(execution: str) -> str:
    """The execution whose place *execution* holds: itself, unless it came in a handoff."""
    chain = predecessors(execution)
    return chain[0] if chain else execution


def predecessors(execution: str) -> Tuple[str, ...]:
    """The executions *execution* took over from through handoffs, oldest first.

    The walk follows previous back to the agent that first held the place; it
    never goes on to that agent's parent, which called it but did not hand off.
    """
    chain = []
    current = previous(execution)
    while current is not None:
        if len(chain) >= MAX_DEPTH:
            raise ValueError(f"execution {execution} took over through more than {MAX_DEPTH} handoffs")
        chain.append(current)
        current = previous(current)
    return tuple(reversed(chain))


def name_of(execution: str) -> str:
    """The agent name of *execution*: its workflow name."""
    return _lineage.record(execution).name


def ancestors_if_known(execution: str) -> Tuple[str, ...]:
    """*execution*'s ancestors, or empty when the server does not know the id."""
    return _lineage.ancestors_if_known(execution)
