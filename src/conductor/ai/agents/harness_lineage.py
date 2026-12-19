"""The parent chain of agent harness executions.

A sub-agent runs as a sub-workflow of the agent that called it, so an
execution's parents tell which agent it is and which run it belongs to.
"""

from __future__ import annotations

import logging
from http import HTTPStatus
from typing import Dict, Tuple

from conductor.ai.agents.harness_support import LazyClient, put

logger = logging.getLogger("conductor.ai.agents.harness_lineage")

# Sub-agents nest a few levels at most; a longer chain is a cycle or bad data.
MAX_DEPTH = 32


class _Lineage:
    """Each execution's parent chain, read once from the server and cached.

    A parent never changes. A failed lookup raises, so the tool call fails
    instead of writing to the wrong place.
    """

    def __init__(self):
        self._workflows = LazyClient("get_workflow_client")
        self._chains: Dict[str, Tuple[str, ...]] = {}
        self._unknown: Dict[str, bool] = {}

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
        wf = self._workflows.get().get_workflow(execution, include_tasks=False)
        parent = getattr(wf, "parent_workflow_id", None)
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


def ancestors_if_known(execution: str) -> Tuple[str, ...]:
    """*execution*'s ancestors, or empty when the server does not know the id."""
    return _lineage.ancestors_if_known(execution)
