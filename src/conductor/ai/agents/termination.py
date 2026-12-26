"""Termination conditions — composable rules that decide when an agent should stop.

Conditions can be combined with ``&`` (AND — all must trigger) and ``|``
(OR — any one triggers)::

    from conductor.ai.agents import (
        TextMentionTermination,
        MaxMessageTermination,
        TokenUsageTermination,
    )

    # Stop when the LLM says "DONE" OR after 50 messages
    stop = TextMentionTermination("DONE") | MaxMessageTermination(50)

    # Stop when BOTH conditions are met
    stop = TextMentionTermination("FINAL") & MaxMessageTermination(10)

Each condition is compiled into a Conductor worker task that evaluates inside
the DoWhile loop, contributing to the loop's termination expression.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

# The context key that holds the execution's token usage.
TOKEN_USAGE_KEY = "token_usage"

# The context key that holds the seconds since the execution started.
ELAPSED_SECONDS_KEY = "elapsed_seconds"


@dataclass
class TerminationResult:
    """The result of evaluating a termination condition.

    Attributes:
        should_terminate: ``True`` if the agent should stop.
        reason: Human-readable explanation of why termination was triggered.
    """

    should_terminate: bool
    reason: str = ""


class TerminationCondition(ABC):
    """Base class for all termination conditions.

    Subclasses implement :meth:`should_terminate` which receives a context
    dict and returns a :class:`TerminationResult`.

    Conditions are composable via ``&`` (AND) and ``|`` (OR) operators.
    """

    @abstractmethod
    def should_terminate(self, context: Dict[str, Any]) -> TerminationResult:
        """Evaluate whether the agent should stop.

        Args:
            context: A dict with keys:
                - ``result``: The latest LLM output text.
                - ``messages``: The full conversation history (list of dicts).
                - ``iteration``: The current loop iteration number.
                - ``token_usage``: Token usage dict (if available).

        Returns:
            A :class:`TerminationResult`.
        """
        ...

    def __and__(self, other: "TerminationCondition") -> "TerminationCondition":
        """Combine two conditions with AND — both must trigger to terminate."""
        return _AndTermination(self, other)

    def __or__(self, other: "TerminationCondition") -> "TerminationCondition":
        """Combine two conditions with OR — either one triggers termination."""
        return _OrTermination(self, other)

    def __repr__(self) -> str:
        return f"{type(self).__name__}()"


# ── Concrete conditions ─────────────────────────────────────────────────


class TextMentionTermination(TerminationCondition):
    """Terminate when the LLM output contains a specific text string.

    Args:
        text: The text to look for (case-insensitive by default).
        case_sensitive: Whether the match should be case-sensitive.

    Example::

        stop = TextMentionTermination("TERMINATE")
        agent = Agent(..., termination=stop)
    """

    def __init__(self, text: str, *, case_sensitive: bool = False) -> None:
        self.text = text
        self.case_sensitive = case_sensitive

    def should_terminate(self, context: Dict[str, Any]) -> TerminationResult:
        result = str(context.get("result", ""))
        text = self.text
        if not self.case_sensitive:
            result = result.lower()
            text = text.lower()
        if text in result:
            return TerminationResult(
                should_terminate=True,
                reason=f"Text '{self.text}' found in output",
            )
        return TerminationResult(should_terminate=False)

    def __repr__(self) -> str:
        return f"TextMentionTermination({self.text!r})"


class StopMessageTermination(TerminationCondition):
    """Terminate when the LLM output exactly matches a stop signal.

    Similar to :class:`TextMentionTermination` but uses exact match
    (after stripping whitespace) rather than substring search.

    Args:
        stop_message: The exact message to match (default ``"TERMINATE"``).

    Example::

        stop = StopMessageTermination("DONE")
    """

    def __init__(self, stop_message: str = "TERMINATE") -> None:
        self.stop_message = stop_message

    def should_terminate(self, context: Dict[str, Any]) -> TerminationResult:
        result = str(context.get("result", "")).strip()
        if result == self.stop_message:
            return TerminationResult(
                should_terminate=True,
                reason=f"Stop message '{self.stop_message}' received",
            )
        return TerminationResult(should_terminate=False)

    def __repr__(self) -> str:
        return f"StopMessageTermination({self.stop_message!r})"


class MaxMessageTermination(TerminationCondition):
    """Terminate after a maximum number of messages in the conversation.

    Counts all messages in ``context["messages"]``, including system,
    user, assistant, and tool messages.

    Args:
        max_messages: Maximum number of messages before termination.

    Example::

        stop = MaxMessageTermination(20)
    """

    def __init__(self, max_messages: int) -> None:
        if max_messages < 1:
            raise ValueError("max_messages must be >= 1")
        self.max_messages = max_messages

    def should_terminate(self, context: Dict[str, Any]) -> TerminationResult:
        messages = context.get("messages", [])
        count = len(messages) if isinstance(messages, list) else 0
        # Fall back to iteration count when messages list is not populated
        # (e.g., in Conductor workflow context where iteration tracks LLM turns).
        if count == 0:
            count = context.get("iteration", 0)
        if count >= self.max_messages:
            return TerminationResult(
                should_terminate=True,
                reason=f"Message count ({count}) >= limit ({self.max_messages})",
            )
        return TerminationResult(should_terminate=False)

    def __repr__(self) -> str:
        return f"MaxMessageTermination({self.max_messages})"


class TokenUsageTermination(TerminationCondition):
    """Stop when the token usage of the whole execution reaches a limit.

    The count covers every LLM call the server runs in the execution: the
    root agent, every sub-agent and agent tool at any depth, and other LLM
    tasks such as LLM guardrails.

    Alone or joined with ``|``, on any agent of the execution, the server
    enforces this limit for the whole execution. All agents share
    it; it is not divided between them. When the count reaches the limit,
    every running agent loop ends after its current turn, and the execution
    ends ``COMPLETED`` with ``limitReason`` in its output.

    Joined with ``&``, the server does not enforce it: the termination worker
    evaluates the whole condition, with the count in
    ``context["token_usage"]`` (``prompt_tokens``, ``completion_tokens``,
    ``total_tokens``), and only the loop it is set on stops.

    Limits of this condition:

    - The count can pass the limit by up to one turn of each running loop,
      and one turn of each sub-agent that starts after the limit is reached.
      The LLM calls that are running at the limit finish and count, mostly
      prompt tokens: expect about the number of agents running in parallel
      times the prompt size of one call. Set the limit that much lower than
      the budget.
    - LLM calls made inside workers (for example a ``@tool`` function that
      calls an LLM API, or a framework agent that runs in a worker) are not
      counted.

    Args:
        max_total_tokens: Maximum total tokens (prompt + completion).
        max_prompt_tokens: Maximum prompt tokens (optional).
        max_completion_tokens: Maximum completion tokens (optional).

    Example::

        stop = TokenUsageTermination(max_total_tokens=10000)
    """

    def __init__(
        self,
        max_total_tokens: Optional[int] = None,
        max_prompt_tokens: Optional[int] = None,
        max_completion_tokens: Optional[int] = None,
    ) -> None:
        if max_total_tokens is None and max_prompt_tokens is None and max_completion_tokens is None:
            raise ValueError("At least one token limit must be specified")
        self.max_total_tokens = max_total_tokens
        self.max_prompt_tokens = max_prompt_tokens
        self.max_completion_tokens = max_completion_tokens

    def should_terminate(self, context: Dict[str, Any]) -> TerminationResult:
        usage = context.get(TOKEN_USAGE_KEY, {})
        if not isinstance(usage, dict):
            return TerminationResult(should_terminate=False)

        total = usage.get("total_tokens", 0)
        prompt = usage.get("prompt_tokens", 0)
        completion = usage.get("completion_tokens", 0)

        if self.max_total_tokens is not None and total >= self.max_total_tokens:
            return TerminationResult(
                should_terminate=True,
                reason=f"Total tokens ({total}) >= limit ({self.max_total_tokens})",
            )
        if self.max_prompt_tokens is not None and prompt >= self.max_prompt_tokens:
            return TerminationResult(
                should_terminate=True,
                reason=f"Prompt tokens ({prompt}) >= limit ({self.max_prompt_tokens})",
            )
        if self.max_completion_tokens is not None and completion >= self.max_completion_tokens:
            return TerminationResult(
                should_terminate=True,
                reason=f"Completion tokens ({completion}) >= limit ({self.max_completion_tokens})",
            )
        return TerminationResult(should_terminate=False)

    def __repr__(self) -> str:
        parts = []
        if self.max_total_tokens is not None:
            parts.append(f"max_total={self.max_total_tokens}")
        if self.max_prompt_tokens is not None:
            parts.append(f"max_prompt={self.max_prompt_tokens}")
        if self.max_completion_tokens is not None:
            parts.append(f"max_completion={self.max_completion_tokens}")
        return f"TokenUsageTermination({', '.join(parts)})"


class TimeLimitTermination(TerminationCondition):
    """Stop when the whole execution has run for a number of seconds.

    The time is the wall-clock time since the earliest task that the root
    execution still has, and covers every sub-agent and agent tool in it.
    Parallel sub-agents do not add up. A restart or rerun of the whole
    execution starts the time again; a rerun from a task or a retry keeps
    counting, including the time before the retry.

    Alone or joined with ``|``, on any agent of the execution, the server
    enforces this limit for the whole execution, the same way as
    :class:`TokenUsageTermination`: every running agent loop ends after its
    current turn, and the execution ends ``COMPLETED`` with ``limitReason``
    in its output. The time can pass the limit by up to one turn, so a long
    LLM call, tool call or sub-agent runs to its end first.

    Joined with ``&``, the server does not enforce it: the termination worker
    evaluates the whole condition, with the seconds in
    ``context["elapsed_seconds"]``.

    To end the execution at a fixed time without waiting for the turn, set
    ``timeout_seconds`` on the agent instead: the execution then ends
    ``TIMED_OUT`` with no final answer.

    Args:
        max_seconds: The time limit in seconds.
    """

    def __init__(self, max_seconds: int) -> None:
        if max_seconds <= 0:
            raise ValueError("max_seconds must be greater than 0")
        self.max_seconds = max_seconds

    def should_terminate(self, context: Dict[str, Any]) -> TerminationResult:
        elapsed = context.get(ELAPSED_SECONDS_KEY)
        if not isinstance(elapsed, (int, float)) or elapsed < self.max_seconds:
            return TerminationResult(should_terminate=False)
        return TerminationResult(
            should_terminate=True,
            reason=f"Elapsed seconds ({int(elapsed)}) >= limit ({self.max_seconds})",
        )

    def __repr__(self) -> str:
        return f"TimeLimitTermination(max_seconds={self.max_seconds})"


# ── Composite conditions ────────────────────────────────────────────────


class _AndTermination(TerminationCondition):
    """AND combinator: terminates only when ALL child conditions trigger.

    Created via ``condition_a & condition_b``.
    """

    def __init__(self, *conditions: TerminationCondition) -> None:
        self.conditions: List[TerminationCondition] = []
        for c in conditions:
            if isinstance(c, _AndTermination):
                self.conditions.extend(c.conditions)
            else:
                self.conditions.append(c)

    def should_terminate(self, context: Dict[str, Any]) -> TerminationResult:
        reasons = []
        for cond in self.conditions:
            result = cond.should_terminate(context)
            if not result.should_terminate:
                return TerminationResult(should_terminate=False)
            if result.reason:
                reasons.append(result.reason)
        return TerminationResult(
            should_terminate=True,
            reason=" AND ".join(reasons),
        )

    def __repr__(self) -> str:
        inner = " & ".join(repr(c) for c in self.conditions)
        return f"({inner})"


class _OrTermination(TerminationCondition):
    """OR combinator: terminates when ANY child condition triggers.

    Created via ``condition_a | condition_b``.
    """

    def __init__(self, *conditions: TerminationCondition) -> None:
        self.conditions: List[TerminationCondition] = []
        for c in conditions:
            if isinstance(c, _OrTermination):
                self.conditions.extend(c.conditions)
            else:
                self.conditions.append(c)

    def should_terminate(self, context: Dict[str, Any]) -> TerminationResult:
        for cond in self.conditions:
            result = cond.should_terminate(context)
            if result.should_terminate:
                return result
        return TerminationResult(should_terminate=False)

    def __repr__(self) -> str:
        inner = " | ".join(repr(c) for c in self.conditions)
        return f"({inner})"
