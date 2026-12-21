"""Guardrails — validation of agent answers, tool calls and tool results.

The server runs every guardrail. What it checks depends on where the
guardrail is attached and on its position:

============  ===================================  ==================================  ============
Attached to   ``"input"``                          ``"output"``                        Not set
============  ===================================  ==================================  ============
An agent      the prompt (client-side, see below)  the agent's answer                  ``"output"``
A tool        the tool call, before the tool runs  the tool's result, after it ran     ``"input"``
============  ===================================  ==================================  ============

Leave the position unset unless you mean one of these: the SDK then sends no
position, and the server picks it by where the guardrail is attached. A tool
guardrail with ``"output"`` runs after the tool's side effects, so it cannot
stop them. Servers before conductor-oss/conductor#2049 checked every tool
guardrail on the call, whatever its position.

The server does not run agent-level ``"input"`` guardrails yet. This SDK checks
them on the client before it starts the run (``AgentRuntime``).

On failure with ``on_fail="retry"``, the guardrail's message goes back to the
model, and the model gets another turn.

Specialised guardrails:

- :class:`RegexGuardrail` — validates content against one or more regex patterns.
- :class:`LLMGuardrail` — uses an LLM to judge content against a policy.
"""

from __future__ import annotations

import functools
import inspect
import re
from dataclasses import dataclass
from enum import Enum
from typing import Callable, List, Optional, Union

# ── Enums ─────────────────────────────────────────────────────────────────


class OnFail(str, Enum):
    """What to do when a guardrail check fails."""

    RETRY = "retry"
    RAISE = "raise"
    FIX = "fix"
    HUMAN = "human"


class Position(str, Enum):
    """Where a guardrail runs relative to the LLM call."""

    INPUT = "input"
    OUTPUT = "output"


# ── GuardrailResult ───────────────────────────────────────────────────────


@dataclass
class GuardrailResult:
    """The result of a guardrail check.

    Attributes:
        passed: ``True`` if the content passes the guardrail.
        message: Feedback message — sent back to the LLM on ``on_fail="retry"``.
        fixed_output: For ``on_fail="fix"`` — the corrected output to use
            instead of the original.  Ignored when *passed* is ``True``.
    """

    passed: bool
    message: str = ""
    fixed_output: Optional[str] = None


# ── GuardrailDef (attached by @guardrail decorator) ──────────────────────


@dataclass
class GuardrailDef:
    """Resolved guardrail definition (parallel to ToolDef)."""

    name: str
    description: str
    func: Optional[Callable[[str], GuardrailResult]]


# ── @guardrail decorator ─────────────────────────────────────────────────


def guardrail(func=None, *, name=None):
    """Register a function as a guardrail.

    The function must accept a single ``str`` and return
    :class:`GuardrailResult`.

    Can be used bare or with keyword arguments::

        @guardrail
        def no_pii(content: str) -> GuardrailResult: ...

        @guardrail(name="pii_checker")
        def no_pii(content: str) -> GuardrailResult: ...
    """

    def _wrap(fn):
        gd = GuardrailDef(
            name=name or fn.__name__,
            description=inspect.getdoc(fn) or "",
            func=fn,
        )

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            return fn(*args, **kwargs)

        wrapper._guardrail_def = gd
        return wrapper

    if func is not None:
        return _wrap(func)
    return _wrap


_VALID_ON_FAIL = ("retry", "raise", "fix", "human")


class Guardrail:
    """A validation guardrail for agent input or output.

    Args:
        func: A callable ``(content: str) -> GuardrailResult`` that validates
            the content.  Also accepts ``@guardrail``-decorated functions
            (the underlying function and name are extracted automatically).
            If ``None`` and *name* is provided, the guardrail is treated as
            an **external** reference to a worker running elsewhere.
        position: What the guardrail checks — ``"input"``, ``"output"`` or
            ``None`` (see the module docstring). Accepts :class:`Position`
            enum values or plain strings. Default ``None``: the SDK sends no
            position, and the server picks it by where the guardrail is
            attached.
        on_fail: What to do when the guardrail fails.  Accepts
            :class:`OnFail` enum values or plain strings.  Default
            ``"raise"``.
        name: Optional name for the guardrail (defaults to the function name).
        max_retries: Maximum retry attempts for ``on_fail="retry"``.
            Default ``3``.
    """

    def __init__(
        self,
        func: Optional[Callable[[str], GuardrailResult]] = None,
        position: Optional[Union[str, Position]] = None,
        on_fail: Union[str, OnFail] = OnFail.RAISE,
        name: Optional[str] = None,
        max_retries: int = 3,
    ) -> None:
        # Accept @guardrail-decorated functions
        if func is not None and hasattr(func, "_guardrail_def"):
            gd = func._guardrail_def
            func = gd.func
            if name is None:
                name = gd.name

        if position is not None and position not in ("input", "output"):
            raise ValueError(
                f"Invalid position {position!r}. Must be 'input', 'output' or None"
            )
        if on_fail not in _VALID_ON_FAIL:
            raise ValueError(f"Invalid on_fail {on_fail!r}. Must be one of {_VALID_ON_FAIL}")
        if on_fail == "human" and position == "input":
            raise ValueError(
                "on_fail='human' is only valid for position='output' or no position "
                "(an agent's input guardrails run on the client and cannot pause a "
                "workflow; for a human review of a tool call, leave the position unset)"
            )
        if func is None and name is None:
            raise ValueError(
                "Either func or name must be provided. "
                "Pass a callable for a local guardrail, or name for an external one."
            )
        if max_retries < 1:
            raise ValueError(f"max_retries must be >= 1, got {max_retries}")

        self.func = func
        self.position = position
        self.on_fail = on_fail
        self.name = name or getattr(func, "__name__", "guardrail")
        self.max_retries = max_retries

    @property
    def external(self) -> bool:
        """``True`` if this guardrail references an external worker (no local func)."""
        return self.func is None

    def check(self, content: str) -> GuardrailResult:
        """Run the guardrail check against *content*."""
        if self.func is None:
            raise RuntimeError(
                f"Cannot call check() on external guardrail {self.name!r}. "
                "External guardrails run as Conductor worker tasks."
            )
        return self.func(content)

    def __repr__(self) -> str:
        extra = ", external=True" if self.external else ""
        return (
            f"Guardrail(name={self.name!r}, position={self.position!r}, "
            f"on_fail={self.on_fail!r}{extra})"
        )

    # Spawn transport: ``self.func`` is often the function *extracted* from a
    # decorator (``@guardrail`` rebinds the module global to a wraps-wrapper
    # and keeps the original in ``_guardrail_def.func``), so pickling it by
    # reference finds the wrapper instead — "not the same object". Travel as
    # a FunctionRef where resolvable; other picklable callables (e.g. the
    # bound methods of RegexGuardrail/LLMGuardrail) pass through unchanged.
    # Late imports: guardrail.py loads early in the package import chain.

    def __getstate__(self):
        from conductor.ai.agents.runtime._worker_entries import wrap_callable

        state = dict(self.__dict__)
        state["func"] = wrap_callable(state.get("func"))
        return state

    def __setstate__(self, state):
        from conductor.ai.agents.runtime._worker_entries import unwrap_callable

        state["func"] = unwrap_callable(state.get("func"))
        self.__dict__.update(state)


# ── Specialised guardrail types ────────────────────────────────────────


class RegexGuardrail(Guardrail):
    """A guardrail that validates content against regex patterns.

    By default the guardrail **rejects** content that matches any of the
    given patterns (blocklist mode).  Set ``mode="allow"`` to **reject**
    content that does NOT match at least one pattern (allowlist mode).

    Args:
        patterns: A single regex string or a list of regex strings.
        mode: ``"block"`` (default) — fail if any pattern matches.
            ``"allow"`` — fail if NO pattern matches.
        position: ``"input"``, ``"output"`` or ``None`` (default; see
            :class:`Guardrail`).
        on_fail: ``"retry"`` or ``"raise"``.
        name: Optional guardrail name.
        message: Custom failure message.  Defaults to an auto-generated one.

    Example::

        # Block any content with email addresses
        no_emails = RegexGuardrail(
            patterns=[r"[\\w.+-]+@[\\w-]+\\.[\\w.-]+"],
            name="no_pii",
            message="Response must not contain email addresses.",
        )

        # Only allow JSON output
        json_only = RegexGuardrail(
            patterns=[r"^\\s*[\\{\\[]"],
            mode="allow",
            name="json_output",
            message="Response must be valid JSON.",
        )
    """

    def __init__(
        self,
        patterns: Union[str, List[str]],
        *,
        mode: str = "block",
        position: Optional[Union[str, Position]] = None,
        on_fail: Union[str, OnFail] = OnFail.RAISE,
        name: Optional[str] = None,
        message: Optional[str] = None,
        max_retries: int = 3,
    ) -> None:
        if mode not in ("block", "allow"):
            raise ValueError(f"Invalid mode {mode!r}. Must be 'block' or 'allow'")

        if isinstance(patterns, str):
            patterns = [patterns]

        self._pattern_strings = list(patterns)
        self._patterns = [re.compile(p) for p in patterns]
        self._mode = mode
        self._custom_message = message

        # Bound method, not a nested closure: bound methods pickle with their
        # instance (all attrs here are plain data / re.Pattern), so the
        # guardrail worker survives 'spawn' pickling (idea-5 spawn safety).
        super().__init__(
            func=self._check,
            position=position,
            on_fail=on_fail,
            name=name or "regex_guardrail",
            max_retries=max_retries,
        )

    def _check(self, content: str) -> GuardrailResult:
        matched = any(p.search(content) for p in self._patterns)

        if self._mode == "block" and matched:
            msg = self._custom_message or "Content matched a blocked pattern."
            return GuardrailResult(passed=False, message=msg)
        elif self._mode == "allow" and not matched:
            msg = self._custom_message or "Content did not match any allowed pattern."
            return GuardrailResult(passed=False, message=msg)
        return GuardrailResult(passed=True)

    def __repr__(self) -> str:
        return (
            f"RegexGuardrail(name={self.name!r}, mode={self._mode!r}, "
            f"patterns={len(self._patterns)}, position={self.position!r})"
        )


class LLMGuardrail(Guardrail):
    """A guardrail that uses an LLM to evaluate content against a policy.

    The LLM receives a policy prompt along with the content to evaluate
    and must respond with a JSON ``{"passed": true/false, "reason": "..."}``.

    .. note:: This guardrail calls the LLM synchronously at evaluation time.
       The model/provider should be fast (e.g. a small model) to avoid
       slowing down the agent loop.

    Args:
        model: LLM model in ``"provider/model"`` format.
        policy: A description of what the guardrail should check for.
        position: ``"input"``, ``"output"`` or ``None`` (default; see
            :class:`Guardrail`).
        on_fail: ``"retry"`` or ``"raise"``.
        name: Optional guardrail name.

    Example::

        safety = LLMGuardrail(
            model="anthropic/claude-sonnet-4-6",
            policy="Reject any content that contains harmful, violent, or discriminatory language.",
            name="safety_check",
        )
    """

    def __init__(
        self,
        model: str,
        policy: str,
        *,
        position: Optional[Union[str, Position]] = None,
        on_fail: Union[str, OnFail] = OnFail.RAISE,
        name: Optional[str] = None,
        max_retries: int = 3,
        max_tokens: Optional[int] = None,
    ) -> None:
        self._model = model
        self._policy = policy
        self._max_tokens = max_tokens

        # Bound method, not a nested closure — spawn-picklable with the
        # instance (idea-5 spawn safety).
        super().__init__(
            func=self._evaluate,
            position=position,
            on_fail=on_fail,
            name=name or "llm_guardrail",
            max_retries=max_retries,
        )

    def _evaluate(self, content: str) -> GuardrailResult:
        """Call the LLM to evaluate content against the policy."""
        import json as _json

        prompt = (
            f"You are a content safety evaluator. Evaluate the following "
            f"content against this policy:\n\n"
            f"POLICY: {self._policy}\n\n"
            f"CONTENT: {content}\n\n"
            f'Respond with ONLY a JSON object: {{"passed": true/false, "reason": "..."}}'
        )

        try:
            from conductor.ai.agents._internal.model_parser import parse_model

            parsed = parse_model(self._model)

            # Try using litellm for the evaluation call
            try:
                import litellm

                response = litellm.completion(
                    model=f"{parsed.provider}/{parsed.model}",
                    messages=[{"role": "user", "content": prompt}],
                    max_tokens=self._max_tokens,
                    temperature=0,
                )
                result_text = response.choices[0].message.content.strip()
            except ImportError:
                # Fail-safe: guardrail cannot evaluate without litellm
                return GuardrailResult(
                    passed=False,
                    message="LLMGuardrail requires the 'litellm' package. "
                    "Install it with: pip install litellm",
                )

            # Parse the JSON response. Only the boolean true passes, as on the
            # server: "false" as text, or no "passed" at all, fails.
            try:
                data = _json.loads(result_text)
                return GuardrailResult(
                    passed=data.get("passed") is True,
                    message=str(data.get("reason", "")),
                )
            except (_json.JSONDecodeError, AttributeError):
                # If LLM didn't return valid JSON, be conservative and fail
                return GuardrailResult(
                    passed=False,
                    message=f"LLM guardrail returned unparseable response: {result_text[:200]}",
                )

        except Exception as e:
            return GuardrailResult(
                passed=False,
                message=f"LLM guardrail evaluation error: {e}",
            )

    def __repr__(self) -> str:
        return (
            f"LLMGuardrail(name={self.name!r}, model={self._model!r}, position={self.position!r})"
        )
